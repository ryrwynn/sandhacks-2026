# Apartments.com listings

## Why it goes through Bright Data

- **No public API.** Apartments.com (CoStar Group) offers no public API or developer program for reading listings; the feeds it has are for property managers sending listings in.
- **Its Terms of Service forbid automated access.** They bar "any robot, spider, scraper, tool, agent… or other automatic device." Its `robots.txt` allows general crawlers on search and listing pages, but the Terms are the stricter rule, and CoStar enforces its data rights in court.
- **It blocks plain HTTP clients.** Requests from scripts get 403, even for `robots.txt`.

So RentOrKnot never requests apartments.com itself. A collector built in Bright Data's Scraper Studio does the collection on Bright Data's side, the same arrangement the project uses for Zillow. Whether to collect at all is the team's call: check with your mentors or judges if you're unsure.

## Build the collector (once, in the Bright Data dashboard)

1. Open **Scraper Studio** (Web Scrapers → Scraper Studio) and create a new scraper for `apartments.com`.
2. **Input:** one field, `url`, an apartments.com search page such as `https://www.apartments.com/san-diego-ca-92104/`.
3. **Crawl:** from the search page, follow each property result (first page only, up to 25) and read the property page.
4. **Output:** one record per property, with these exact field names, which `sources/apartments_com.yaml` maps:

   | Field | Content |
   | --- | --- |
   | `id` | the listing's apartments.com id (from its URL) |
   | `address` | street address |
   | `zip` | 5-digit ZIP |
   | `year_built` | if shown |
   | `property_type` | apartment, condo, house or townhome |
   | `description` | the listing description (it gets redacted) |
   | `pet_policy` | text |
   | `amenities` | list of strings |
   | `floor_plans` | list of `{id, name, beds, baths, rent_min, rent_max, sqft_min}` |

   Don't collect leasing agents' names, phone numbers or emails. The template drops them anyway.
5. Save, run it once on a single URL in the Studio to check the output, then copy the collector id (`c_...`).
6. Add `BRIGHTDATA_APARTMENTS_COLLECTOR=c_...` to `.env`, and copy `.env` to the server if you want it there.

## Run it

Load your keys in the shell first (`set -a; source .env; set +a`), then:

```bash
uv run python -m worker.apartments --collectors
```

That lists your collectors and their output fields, so you can check the id and the field names.

```bash
uv run python -m worker.apartments --zips 92104 --dry-run
```

That shows the search URL and the page-load estimate, without any network calls.

```bash
uv run python -m worker.apartments --zips 92104
```

That runs the collector, waits for the results, stores them in `raw_records`, logs the run in `scrape_runs`, and maps it into `staging_listings`.

A downloaded result can be checked without the database:

```bash
uv run python -m worker.apartments --from-file result.json --dry-run
```

## Cost

Scraper Studio bills per page load, not per record. The first 5,000 page loads each month come out of the free credits shared with the other Bright Data products; after that it's about $1.50 per 1,000. One ZIP is about 26 page loads (the search page plus up to 25 properties), so all 12 core ZIPs are about 312 page loads. Each run is limited to 6 ZIPs and refused if its estimate exceeds `BRIGHTDATA_BUDGET_USD`.

## Where the data goes

Only `raw_records`, `scrape_runs` and `staging_listings`. The live site doesn't read them. To publish apartments.com listings later, test them locally first (`RENTORKNOT_READ_STAGING=1`), then run `uv run python -m worker.replay --source apartments_com --target shared --confirm-shared` deliberately. The template's `zip_filter` currently keeps only the 12 core ZIPs.
