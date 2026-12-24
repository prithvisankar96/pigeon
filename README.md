# Pigeon Price Watch

Tracks Pigeon products on Amazon, Flipkart, Blinkit and Zepto, and works out which platform cut a price first.

Every listing is checked on a schedule and every check is logged. A drop counts once a recheck minutes later agrees.
Drops on the same product within 72 hours form a **price war**, with a first mover, followers, how long each took, and a
confidence level. Alerts go to Slack, and each price war has an evidence pack PDF.

## Where V0 stands

| Part | State |
| --- | --- |
| Detection, episodes, alerts, dashboard, reports, simulator | Working and tested |
| Flipkart, Zepto | Reading live prices |
| Amazon | Parser tested on a real page. Scheduled checks need a scraping API; the Scrape.do trial is ready in `docs/trials.md` |
| Blinkit | Not verified: the adapter has never seen a real page. Trial steps in `docs/trials.md` |
| `config/skus.csv` | **Placeholder products**, not the client's list. No Blinkit links yet |

## Set up

You need Python 3.11+, Postgres 14+, and on Linux servers `xvfb` and Pango (`apt install xvfb libpango-1.0-0 libpangoft2-1.0-0`).

```bash
make install
cp .env.example .env
```

Set `DATABASE_URL` and `DASHBOARD_PASSWORD` in `.env`, then:

```bash
make seed
make simulate SCENARIO=all DAYS=3
make dashboard
```

Open http://localhost:8501 and pick **Simulated** in the sidebar. For live checks run `make worker` in a second terminal.

Or with Docker, which starts Postgres, the worker and the dashboard: `docker compose up --build`.

## Commands

| Command | What it does |
| --- | --- |
| `make seed` | Create tables and load `config/`. Safe to re-run |
| `make worker` | Run the scheduler. `PLATFORMS="flipkart zepto"` limits it |
| `make dashboard` | Start the dashboard |
| `make check` | One live check per platform, stored nowhere. Screenshots go to `out/` |
| `make simulate SCENARIO=flipkart_leads DAYS=3` | Run a scenario, or `all`. `FAST=0` plays it slowly for a demo, `SLACK=1` sends its alerts, tagged `[SIMULATED]` |
| `make clear-sim` | Delete simulated data. Live data is never touched |
| `make report` | Last week's report. `WEEK_OF=2026-12-14` for another week, `SIM=1` for simulated data |
| `make evidence EPISODE=3` | Evidence pack PDF for one price war |
| `make accept OBS=123` | Confirm that a price marked `suspect` is real |
| `make trial PLATFORM=amazon` | Measure a vendor before paying for it. Needs no database. See `docs/trials.md` |
| `make suggest NAME="pigeon mini chopper"` | Search for candidate listings to map by hand |
| `make test` | Run the tests. Needs a Postgres database named `pigeon_test` |

Simulated products are flagged in the database. They never mix with live data in a page, alert or report.

## Configure

- `config/settings.yaml`: cadence, thresholds, providers and report schedule.
- `.env`: all secrets. With no Slack webhook, alerts go to the log. With no email provider, reports are saved to `out/`.
  With no Supabase, evidence is saved to `evidence_store/`.

**Add a SKU.** Add a row to `config/skus.csv`, leaving a platform's columns empty if it isn't sold there. Run `make seed`,
then `make check SKU=<code>` and compare the title and price with the real page. Restart the worker. Removing a row stops the
checks and keeps the history.

**Add a pincode.** Add it to `config/locations.yaml` and run `make seed`. Missing coordinates are looked up once. Restart the worker.

**Add a platform.**
1. Write `app/adapters/<name>.py` with a `parse` function and, if prices depend on place, `set_location`.
2. Add it to `ADAPTERS` in `app/adapters/factory.py`, and to `platforms` in `settings.yaml`.
3. Give it a column in `skus.csv`, read in `load_skus` (`app/config.py`), and a colour in `dashboard/charts.py`.
4. Save a real page in `tests/fixtures/` and test the parser against it.

**Change how pages are fetched.** Set `provider` per platform to `playwright`, `scraper_api` or `apify`. `scraper_api` works with
any vendor that takes a URL and returns HTML: set `SCRAPER_API_URL_TEMPLATE` and `SCRAPER_API_KEY`. It can't take screenshots.
`proxy: true` sends a platform's browser traffic through `PROXY_URL`. Only Blinkit has it, because proxies bill by the gigabyte.

## How the rules were read

Where the PRD left room, the choice that claims less was made, because the output is used as evidence.

- **Clear needs a 15-minute lead.** If windows don't overlap but the first two platforms are under 15 minutes apart, both
  "clear" and "inconclusive" fit. It's called inconclusive.
- **A leader with a widened window is at most "likely"**, even when nobody else's window overlaps.
- **A follower drop sends one message, not two**: the follower alert replaces the drop alert.
- **Quick commerce alerts wait 30 minutes** after the first confirmed drop, so all cities fit in one message.
- **Price rises are rechecked too.** Otherwise one wrong high reading would make the return to normal look like a drop.
- **Success rate counts sold-out and not-delivered pages as good checks**, since the page was read. "No `ok` check for an hour" is literal.
- **A platform's entry in a price war is its first drop.** One that dips a little first and matches the leader later stays "independent".

Beyond the PRD's ten tables there is `drop_candidates`, which keeps pending rechecks across restarts and glitches on record.
`skus` and `scrape_runs` have `is_simulated`, and `observations` has `screenshot_ref` for the daily "before" picture.

## Deploy

One small VM, or Railway or Render, with Supabase for Postgres and a **private** `evidence` bucket. Set `DATABASE_URL`,
`SUPABASE_URL`, `SUPABASE_SERVICE_KEY` and `DASHBOARD_BASE_URL`. Run `make seed` once, then the `worker` and `dashboard`
processes. Run only one worker: two would double every check. Put HTTPS in front of the dashboard, since it has a single shared password.

Before production, have the client's legal team review the platforms' terms.
