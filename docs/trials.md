# Vendor trials: Scrape.do for Amazon, DataImpulse for Blinkit

Run these on your own computer. You need Python 3.11+ and this repo; no database. Total cost: $5.

```bash
make install
cp .env.example .env
```

Put keys only in `.env`, which git ignores. Never in chat, a commit or an issue.

## 1. Blinkit without a proxy (free)

A home or office connection in India may not be blocked at all. Find a Pigeon product on blinkit.com and copy its link,
which ends in `/prid/<number>`.

```bash
make trial PLATFORM=blinkit DIRECT=1 URL="https://blinkit.com/prn/.../prid/123"
```

The adapter was written without ever seeing Blinkit's real page, so expect the first run to fail even if the page opens.
It saves what Blinkit sent to `out/trial_blinkit.zip`. The adapter can be corrected from that file.
**Do this before buying a proxy:** a proxy can't be judged with an adapter that doesn't work.

## 2. Amazon with Scrape.do (free, 1,000 credits, no card)

Sign up at scrape.do, copy the token, and set in `.env`:

```
SCRAPER_API_KEY=<token>
SCRAPER_API_URL_TEMPLATE=https://api.scrape.do/plugin/amazon/?token={key}&geocode=in&zipcode={pincode}&url={url}
```

```bash
make trial PLATFORM=amazon ROUNDS=3
```

This makes 27 requests: 9 products, 3 times. A page for the wrong pincode counts as a failure.

## 3. Blinkit with DataImpulse ($5 for 5 GB, doesn't expire)

Once step 1 reads real prices, buy the $5 residential plan and set in `.env`:

```
PROXY_URL=http://LOGIN__cr.in;sessid.{session}:PASSWORD@gw.dataimpulse.com:823
```

Keep `{session}` as it is: the app fills it in. `__cr.in` means India. If the password has `@`, `:`, `/`, `#` or `%`, URL-encode
those characters. Don't add a city: it doubles the price, and the pincode is set on Blinkit's page anyway.

```bash
make trial PLATFORM=blinkit URL="https://blinkit.com/prn/.../prid/123"
```

## Reading the result

| Line | What to look for |
| --- | --- |
| Result | PASS means at least 85% on Amazon or 70% on Blinkit, on the first try |
| Prices | Compare a few with the platform's own app, same product and pincode |
| Monthly | Under 250,000 credits for Amazon; about $80–120 for Blinkit |

A short trial shows whether a vendor works at all. Run it again at another time of day before paying monthly.

## If they pass

- Amazon: in `config/settings.yaml` set `provider: scraper_api` for `amazon`, then restart the worker. The API returns pages, not
  pictures, so Amazon drops will have no screenshot. That falls short of the PRD, which asks for one on every drop.
- Blinkit: it already uses `PROXY_URL`. Add the product links to `config/skus.csv`, run `make seed`, then restart the worker.

If Blinkit blocks the proxy too, the next option is an Apify actor that takes product links and coordinates, from $2.40 per 1,000
products. It costs about three times as much and also gives no screenshots.
