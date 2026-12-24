# Platform notes

What each site does, as seen on 24 Dec 2026 from a datacenter address with Playwright's Chromium 159.
Selectors and JSON paths live in `app/adapters/<platform>.py`, one file per platform.

| Platform | Live from here? | Price comes from | Location |
| --- | --- | --- | --- |
| Flipkart | Yes | JSON embedded in the page | None set; the page shows price, stock and seller without one |
| Zepto | Yes, headed browser only | JSON embedded in the page | Pincode search, stored in cookies |
| Amazon | Parser yes, scheduled checks no | Buy box in the HTML | Delivery popover; never completed from here |
| Blinkit | No, blocked | Product JSON the page loads (assumed) | Address search (assumed) |

## Flipkart

- `window.__INITIAL_STATE__` holds everything. Under `multiWidgetState.pageDataResponse.pageContext.fdpEventTracking.events.psi`,
  `ppd` has `finalPrice`, `mrp` and `nepPrice`; `pls` has `availabilityStatus` and `isAvailable`.
- `finalPrice` is the selling price. `nepPrice` is the price after bank offers, so it's stored as offer text only.
- The `Buy for Rs.` figure in the page's description text is the MRP, not the price. Don't use it.
- The seller's name appears only as display text, "Sold By X" or "Seller: X", in the delivery widget.
- A wrong or removed FSN answers HTTP 200 with a generic page and no price: `not_found`.
- CSS class names are generated and change. Don't select on them.

## Zepto

- `zeptonow.com` now redirects to `www.zepto.com`. Product links look like `/pn/<slug>/pvid/<uuid>`.
- The first answer is HTTP 202 with a browser check, which a normal browser passes in a few seconds.
- Headless Chromium got HTTP 429 instead, so the browser runs headed (`fetch.headless: false`), under `xvfb-run` on servers.
- To set a location: open the home page, click "Select Location", type the pincode, pick the first match. The site then
  sets the cookies `latitude`, `longitude`, `user_position` and `serviceability`, which last for the browser context.
- The product JSON is in the Next.js stream (`self.__next_f.push`), in an object holding `product`, `productVariant` and
  `storeProduct`. Prices are in **paise**. The page also embeds similar products, so the adapter matches the variant ID.
- Prices really do differ by pincode. The 3 L aluminium cooker was ₹749 in Bengaluru 560034 and ₹710 in Mumbai 400050 five minutes later.

## Amazon

- Product page selectors: `#productTitle`, `#corePriceDisplay_desktop_feature_div .priceToPay`, `.basisPrice` for the MRP,
  `#availability`, `#sellerProfileTriggerId`. Only the buy box is read, never a price from elsewhere on the page.
- Search and product pages loaded at first. After about 20 page loads Amazon began answering every request with a
  "Click the button below to continue shopping" robot check, which is logged as `blocked`. We don't click through it.
- The pincode popover opens (`#nav-global-location-popover-link`, `#GLUXZipUpdateInput`), but the robot check started before
  the pincode step could be tested to the end. **Verify it on the first run through a proxy.**
- For scheduled checks use the `scraper_api` provider, as the PRD suggests. Steps in `docs/trials.md`.
- A page that names another delivery pincode is logged as `parse_error`, never as a price.
- The robot-check page points automated users to Amazon's Product Advertising API. Worth raising in the legal review.

## Blinkit

- Every request from here got HTTP 403 from Cloudflare ("sorry, you have been blocked"), headless or headed.
- The adapter is therefore **a guess**: it assumes a `/v1/layout/product/<id>` response with a cart item holding
  `product_id`, `price`, `mrp` and `inventory`. The test payload is hand-written.
- It can't report a wrong price while unverified: with no matching product ID it returns `not_serviceable`, `parse_error` or `blocked`.
- To finish it: run `make trial PLATFORM=blinkit` as described in `docs/trials.md`, save the real JSON from its zip file into
  `tests/fixtures/`, and correct the names in `app/adapters/blinkit.py`.

## Data use

Page HTML before compression: Amazon 2.7 MB, Flipkart 1.6 MB, Zepto 0.6 MB. Price checks skip images, fonts and video.
Residential proxies bill by the gigabyte, so measure real traffic for a day before choosing a plan.
