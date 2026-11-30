"""worker.apartments: apartments.com through a Bright Data Scraper Studio collector. Network is mocked."""
import json
from pathlib import Path

import httpx
import pytest

from worker import apartments

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "contracts" / "fixtures" / "sources" / "apartments_com"
PERSONAL = ("leasing_agent_name", "leasing_agent_phone", "contact_email", "owner_name")


def fixture_rows() -> list[dict]:
    return [json.loads(p.read_text()) for p in sorted(FIXTURES.glob("rec*.json"))]


def test_search_urls_use_each_zips_city():
    urls = [i["url"] for i in apartments.search_inputs(["92104", "91910"])]
    assert urls == ["https://www.apartments.com/san-diego-ca-92104/",
                    "https://www.apartments.com/chula-vista-ca-91910/"]


def test_estimate_counts_page_loads():
    assert apartments.estimate(2, 26) == (52, 0.08)


def mock_client(responses: list[httpx.Response], seen: list[httpx.Request]) -> httpx.Client:
    it = iter(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return next(it)
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_trigger_sends_an_array_and_reads_collection_id():
    seen: list[httpx.Request] = []
    c = mock_client([httpx.Response(200, json={"collection_id": "j_abc", "start_eta": "x"})], seen)
    cid = apartments.trigger("c_123", [{"url": "https://www.apartments.com/san-diego-ca-92104/"}], client=c)
    assert cid == "j_abc"
    req = seen[0]
    assert req.url.path == "/dca/trigger" and req.url.params["collector"] == "c_123"
    assert json.loads(req.content) == [{"url": "https://www.apartments.com/san-diego-ca-92104/"}]


def test_wait_rows_polls_through_202_until_the_list_arrives():
    seen: list[httpx.Request] = []
    rows = [{"id": "p1"}]
    c = mock_client([httpx.Response(202, json={"status": "building"}),
                     httpx.Response(202, json={"status": "building"}),
                     httpx.Response(200, json=rows)], seen)
    slept: list[int] = []
    assert apartments.wait_rows("j_abc", client=c, sleep=slept.append) == rows
    assert len(seen) == 3 and slept == [5, 10]
    assert seen[0].url.params["id"] == "j_abc"


def test_wait_rows_gives_up():
    c = mock_client([httpx.Response(202, json={"status": "building"})] * 10, [])
    with pytest.raises(TimeoutError):
        apartments.wait_rows("j_abc", client=c, max_wait=12, sleep=lambda s: None)


def test_wait_rows_raises_on_unknown_collection():
    c = mock_client([httpx.Response(404, json={"error": "not found"})], [])
    with pytest.raises(httpx.HTTPStatusError):
        apartments.wait_rows("j_gone", client=c, sleep=lambda s: None)


def test_fixture_rows_map_to_one_listing_per_floor_plan_without_personal_fields():
    rows = fixture_rows()
    payloads, listings = apartments.map_rows(rows)
    plans = sum(len(r.get("floor_plans") or []) for r in rows)
    assert 0 < len(listings) <= plans
    for p in payloads:
        assert not any(k in p for k in PERSONAL)
    for l in listings:
        assert l.source_key == "apartments_com" and l.listing_type == "rent" and l.price_usd > 0
        dump = l.model_dump_json()
        assert not any(k in dump for k in PERSONAL)


def test_error_rows_are_skipped():
    payloads, listings = apartments.map_rows([{"error": "blocked", "input": {"url": "x"}}])
    assert payloads == [] and listings == []


def test_dry_run_needs_no_network_or_database(capsys):
    assert apartments.main(["--zips", "92104", "--dry-run"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["inputs"][0]["url"].endswith("san-diego-ca-92104/")
    assert out["est_page_loads"] == apartments.PAGES_PER_INPUT


def test_from_file_dry_run(tmp_path, capsys):
    f = tmp_path / "run.json"
    f.write_text(json.dumps(fixture_rows()))
    assert apartments.main(["--from-file", str(f), "--dry-run"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["rows"] == 3 and out["listings"] >= 1


def test_live_run_refuses_without_a_collector(monkeypatch, capsys):
    monkeypatch.delenv("BRIGHTDATA_APARTMENTS_COLLECTOR", raising=False)
    monkeypatch.setenv("BRIGHTDATA_BUDGET_USD", "10")
    assert apartments.main(["--zips", "92104"]) == 2
    assert "BRIGHTDATA_APARTMENTS_COLLECTOR" in capsys.readouterr().err


def test_too_many_zips_refused():
    with pytest.raises(SystemExit):
        apartments.main(["--zips", ",".join(str(92101 + i) for i in range(apartments.MAX_ZIPS + 1)), "--dry-run"])
