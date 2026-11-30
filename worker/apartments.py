"""Apartments.com listings through a Bright Data Scraper Studio collector (read-only, staging only).

Apartments.com has no public listings API, and its Terms of Service forbid automated access, so this never
requests apartments.com itself. A collector you build once in Bright Data's Scraper Studio
(docs/APARTMENTS_COM.md) does the collection on Bright Data's side; this script starts it, downloads the
result and maps it with sources/apartments_com.yaml. Set BRIGHTDATA_APARTMENTS_COLLECTOR to the collector's
c_... id.

  uv run python -m worker.apartments --zips 92104 --dry-run         inputs and page-load estimate, no network
  uv run python -m worker.apartments --collectors                   your Scraper Studio collectors (id, schema)
  uv run python -m worker.apartments --zips 92104,92105             run, store raw_records, map into staging
  uv run python -m worker.apartments --from-file run.json --dry-run map a downloaded result without the database

Results land in raw_records and staging_listings only. The live site doesn't read them; moving them into the
shared tables is a separate, deliberate `worker.replay --source apartments_com --target shared` later.
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

API = "https://api.brightdata.com/dca"
SOURCE = "apartments_com"
USD_PER_1K_PAGES = 1.50          # Scraper Studio pay-as-you-go; the first 5,000 page loads a month are free credits
PAGES_PER_INPUT = 26             # 1 search page + up to 25 property pages, if the collector follows each result
MAX_ZIPS = 6                     # one run never fans out past this
POLL = (5, 10, 20, 30, 60)       # seconds between result polls; the last value repeats


def template() -> dict:
    from worker.mapping import load_template
    return load_template(SOURCE)


def search_inputs(zips: list[str]) -> list[dict]:
    """One apartments.com search URL per ZIP, using the ZIP's city slug (san-diego, chula-vista, ...)."""
    from worker.bd import area_slugs
    url = template()["fetch"]["input_url"]
    slugs = area_slugs()
    return [{"url": url.format(zip=z, city=slugs.get(z, "san-diego"))} for z in zips]


def estimate(n_inputs: int, pages_per_input: int = PAGES_PER_INPUT) -> tuple[int, float]:
    pages = n_inputs * pages_per_input
    return pages, round(pages * USD_PER_1K_PAGES / 1000, 2)


# ---------- Bright Data Scraper Studio (dca) API ----------
def _client(client: httpx.Client | None = None) -> httpx.Client:
    if client is not None:
        return client
    token = os.environ.get("BRIGHTDATA_API_TOKEN")
    if not token:
        raise SystemExit("BRIGHTDATA_API_TOKEN is not set")
    return httpx.Client(headers={"Authorization": f"Bearer {token}"}, timeout=120)


def list_collectors(client: httpx.Client | None = None, search: str = "apartments") -> list[dict]:
    r = _client(client).get(f"{API}/collectors_list", params={"search": search})
    r.raise_for_status()
    return r.json()


def trigger(collector: str, inputs: list[dict], client: httpx.Client | None = None) -> str:
    """Batch run: POST /dca/trigger with a JSON array of inputs; returns the collection id (j_...)."""
    r = _client(client).post(f"{API}/trigger", params={"collector": collector, "queue_next": 1}, json=inputs)
    r.raise_for_status()
    return r.json()["collection_id"]


def wait_rows(collection_id: str, client: httpx.Client | None = None, max_wait: int = 3600,
              sleep=time.sleep) -> list[dict]:
    """GET /dca/dataset?id=...: 202 while building, 200 with a JSON array when done ([] = no rows)."""
    c = _client(client)
    waited, i = 0, 0
    while waited <= max_wait:
        r = c.get(f"{API}/dataset", params={"id": collection_id})
        if r.status_code == 200:
            body = r.json()
            if isinstance(body, list):
                return body
        elif r.status_code != 202:
            r.raise_for_status()
        pause = POLL[min(i, len(POLL) - 1)]
        sleep(pause)
        waited, i = waited + pause, i + 1
    raise TimeoutError(f"collection {collection_id} not ready after {max_wait}s")


# ---------- mapping ----------
def map_rows(rows: list[dict]) -> tuple[list[dict], list]:
    """Raw collector rows -> (cleaned payloads, canonical listings). Personal fields are dropped here."""
    from worker.adapters import get_adapter
    from worker.llm_extract import LlmBudget
    from worker.run import process_listing_payloads
    t = template()
    adapter = get_adapter(t)
    payloads = [adapter.clean_payload(r) for r in rows if not r.get("error")]
    listings, _stats = process_listing_payloads(t, payloads, datetime.now(timezone.utc), LlmBudget(0))
    return payloads, listings


def read_rows(path: Path) -> list[dict]:
    text = path.read_text()
    try:
        data = json.loads(text)
        return data if isinstance(data, list) else [data]
    except json.JSONDecodeError:
        return [json.loads(line) for line in text.splitlines() if line.strip()]


def summarize(listings: list) -> dict:
    by_zip: dict[str, int] = {}
    for l in listings:
        by_zip[l.zip or "?"] = by_zip.get(l.zip or "?", 0) + 1
    sample = [{"zip": l.zip, "beds": l.beds, "price_usd": l.price_usd, "unit": l.unit_label,
               "address": l.address_norm} for l in listings[:5]]
    return {"listings": len(listings), "by_zip": by_zip, "sample": sample}


def store(rows: list[dict], collection_id: str, n_inputs: int, est_usd: float) -> dict:
    """raw_records + a scrape_runs row, then map every apartments_com raw record into staging."""
    from worker import bd, load
    from worker.replay import replay_listings
    t = template()
    conn = load.connect()
    payloads, _ = map_rows(rows)
    new = bd.store_rows(conn, t, collection_id, payloads)
    conn.execute("INSERT INTO scrape_runs (source_key, finished_at, snapshot_id, inputs, n_inputs, records, est_usd, "
                 "status, note) VALUES (%s, now(), %s, '[]', %s, %s, %s, 'ready', %s)",
                 (SOURCE, collection_id, n_inputs, len(rows), est_usd, "Scraper Studio; est_usd from page loads"))
    conn.commit()
    staged = replay_listings(conn, t, "staging", float(t.get("trust_weight", 0.9)), 0, None)
    return {"rows": len(rows), "new_raw_records": new, **staged}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--zips", help="comma-separated ZIPs to search")
    ap.add_argument("--dry-run", action="store_true", help="show inputs and cost, or map --from-file, without writing")
    ap.add_argument("--from-file", type=Path, help="a downloaded collector result (JSON array or NDJSON)")
    ap.add_argument("--collectors", action="store_true", help="list your Scraper Studio collectors")
    ap.add_argument("--pages-per-input", type=int, default=PAGES_PER_INPUT, help="for the cost estimate")
    a = ap.parse_args(argv)

    if a.collectors:
        for c in list_collectors():
            fields = sorted((c.get("output_schema") or {}).keys()) if isinstance(c.get("output_schema"), dict) else c.get("output_schema")
            print(json.dumps({"id": c.get("id"), "name": c.get("name"), "active": c.get("active"), "fields": fields}))
        return 0

    if a.from_file:
        rows = read_rows(a.from_file)
        if a.dry_run:
            _, listings = map_rows(rows)
            print(json.dumps({"rows": len(rows), **summarize(listings)}, indent=1, default=str))
        else:
            print(store(rows, f"file:{a.from_file.name}", 0, 0.0))
        return 0

    if not a.zips:
        ap.error("--zips, --from-file or --collectors is required")
    zips = [z.strip() for z in a.zips.split(",") if z.strip()]
    if len(zips) > MAX_ZIPS:
        ap.error(f"at most {MAX_ZIPS} ZIPs per run")
    inputs = search_inputs(zips)
    pages, usd = estimate(len(inputs), a.pages_per_input)
    print(json.dumps({"inputs": inputs, "est_page_loads": pages, "est_usd_after_free_credits": usd}, indent=1))
    if a.dry_run:
        return 0
    budget = float(os.environ.get("BRIGHTDATA_BUDGET_USD") or 10)
    if usd > budget:
        print(f"refused: estimate ${usd} is over BRIGHTDATA_BUDGET_USD ${budget}", file=sys.stderr)
        return 2
    collector = os.environ.get("BRIGHTDATA_APARTMENTS_COLLECTOR")
    if not collector:
        print("BRIGHTDATA_APARTMENTS_COLLECTOR is not set: build the collector first (docs/APARTMENTS_COM.md)",
              file=sys.stderr)
        return 2
    cid = trigger(collector, inputs)
    print(f"collection {cid} started; waiting for results")
    rows = wait_rows(cid)
    print(json.dumps(store(rows, cid, len(inputs), usd), default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
