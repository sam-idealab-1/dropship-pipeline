# Development notes

What we learned building this, beyond what the README covers. Findings date from December 2026. Alibaba's
API is unofficial and can change.

## Alibaba API: what works and what doesn't

Base URL: `https://myconnections.alibaba.com/ajax/ecology`. Every POST needs an `X-XSRF-TOKEN` header,
taken from `GET /csrf/token` (anonymous, sets a cookie too).

**Product search** is `POST /distribution/product/search`.

Base body: `{index, size, sortBy: "relevance", useNewSearchEngine: true, cur, language, disableCorrection: false}`.
- `index` is the page number, starting at 1.
- `size` can be up to 100.

Parameters confirmed to work:

| Parameter | Effect |
|---|---|
| `keyword` | Search words. |
| `categoryId` | Top-level or subcategory id. |
| `shipFrom` | Country code, e.g. `US`. |
| `priceFrom`, `priceTo` | Unit cost range. |
| `marginFrom`, `marginTo` | Margin range, percent. |
| `isHot: "Y"` | Trending only. |
| `isTikTokUs: "Y"` | TikTok Shop US Ready only. |
| `scene` | One of Alibaba's curated lists: `high_profit`, `market_trending`, `top_deals`, `fulfillment_ready`. |

About the `scene` lists:
- `high_profit` returns roughly highest margin first, and every product in it has a margin estimate.
- `market_trending` is the same set of products as `isHot=Y` (37,784 at the time).
- `high_profit` combined with `isHot=Y` gave 5,559 products.

Parameters that look valid but did nothing when not signed in (same results as without them):
- `sortBy: "h2LSales"`. The page's "By Sales, High to Low" option.
- `atomId`. The page's free-shipping and 48h filters, `8000003869026` and `8000003853068`.
- `country`. Supplier country.
- `tag`, `countryTag`, `dispatchLocations`, `shipFromCountry`, `isFreeShipping`, `is48hShipping`, and snake_case versions of these.

**Other endpoints:**
- **`POST /distribution/product/searchFilter`:** product counts for every filter value. Used by the `filters` command.
- **`POST /category/getChildren`** with `{categoryId, language}`: category names. `0` gives the top level.
- **`POST /distribution/product/venuePreview`** with `{scene, countryCode, language, currency}`: 4 preview products per scene. Not used.
- **`GET https://www.alibaba.com/dropshipping/embed/products`:** its `window._PAGE_DATA_` holds the scene list (`featuredBannerList`), sort options (`sortList`) and filter tags (`tagList`). That's where the `scene` names came from.

## Things that look like bugs but aren't

- **`totalProductCount` is unreliable.** The unfiltered total varied between 7.5M and 12.6M across calls, and `7,513,170` comes back when a parameter is ignored.
- **Pages overlap a little.** For example, page 5 of `high_profit` repeated 49 products from page 4. The scraper skips duplicates.
- **`profitMargin` disagrees with `suggestedRetailPrice`.** For example, $2.10 cost and $30 retail shows 454.5%. Alibaba doesn't publish the formula. The program shows both numbers and treats them as estimates.
- **The general catalog often has no margin estimate,** most US-warehouse products in particular. So `--ship-from US --margin-min ...` can return nothing outside `high_profit`.

## Being polite / blocking

- About 50 browser scrolls on the dropshipping page in a short time brought up a slider CAPTCHA in the browser, served from `insights.alibaba.com`. The JSON API kept working throughout.
- The program waits 1 second between requests and stops with status `blocked` if it gets a verification page. It never tries to solve or get around one.

## Choices made for step 2 (easy to change in config.toml)

- **Picks per run:** 3.
- **Score:** 35% margin percentile, 35% $/unit percentile, 15% ships in 48h, 15% rating (unrated = neutral 2.5/5).
- **Requirements:** trending, free shipping, cost ≤ $50, $/unit ≥ $10, and Alibaba's suggested retail above cost.
- **Variety:** one product per supplier, and titles sharing ≥35% of their words count as duplicates.
- **Repeats:** a product isn't recommended again within 30 days.
- **Brand filter:** the built-in list in `dropship/steps/select_products.py` came from real bad picks. A reproduction N64 game cartridge ("Mortal Kombat Trilogy") and a paddle named after pickleball pro Ben Johns topped the first live run.

## Store pages (`dropship/storefront/`)

Added 2 December 2026. The user chose:
- a local, ready-to-host page over a Shopify product or an automatic deploy,
- a checkout link they create themselves (Stripe Payment Link, PayPal...) over having the program make
  Stripe links,
- Claude-written text, with the template as the fallback.

How it's built and why:
- **Claude uses the official `anthropic` SDK, imported only when needed.** The base program keeps its
  standard-library-only promise, and the SDK resolves credentials (`ANTHROPIC_API_KEY` or an `ant auth login`
  profile) and retries. Structured output (`output_config.format` with a JSON schema) returns the six text
  fields. `fallbacks: "default"` (beta `server-side-fallback-2026-07-01`) retries a declined request on a
  fallback model. Any failure falls back to the template and prints the reason.
- **Not tested against the live API yet.** When this was built, the machine had no `anthropic` package, no
  API key and no `ant` CLI. Tests use a fake client.
- **The unit cost is never sent to Claude** and never appears on the page. Neither do Alibaba links. Those
  live only in `site.json`, outside the `public/` folder that gets uploaded.
- **Rebuilds reuse `site.json`.** Adding a Buy link or changing the price doesn't make Claude rewrite the
  text. `--rewrite` does.
- **The template's product name** drops wholesale and audience words ("1pc", "USA Local Stock",
  "Women", "Luxury"). When the name is still over 60 characters, it keeps the last two words, which
  usually say what the product is ("... Stud Earrings").

Quirks that look like bugs but aren't:
- **Photo type comes from the file's bytes.** Alibaba's CDN served the heart earrings photo as
  `image/png` when it's a JPEG. Something that isn't an image (say, a verification page) is refused,
  and the page links to Alibaba's photo instead.
- **JSON-LD escapes every `<` as `<`.** Text inside `<script type="application/ld+json">` could
  otherwise close the script tag early.

## Temu (explored, not part of this program)

Earlier in the same chat we also pulled Temu products. The scripts are in the parent folder (`temu_feed.py`).

- **Endpoint:** `POST https://www.temu.com/api/jade/swiss/kp/ds`.
- **Body:** `ds_id: "g064"`, `offset`/`limit` (50), and a random 10-letter `list_id` that keeps pages consistent.
- **Anti-bot headers:** in the browser it sends `Anti-Content` and `x-phan-data`. Plain requests worked without them at the time, but Temu could start requiring them. Don't try to forge them.
- **Landing pages:** the first 40 products are built into the page HTML (`window.rawData`).

## Not done yet

- No price comparison against Temu or other marketplaces.
- No sales or demand data beyond Alibaba's Trending flag. The sales sort may need a signed-in account.
- No scheduling: the program is run by hand.
- Store pages aren't published anywhere: the user uploads `public/` themselves. Each page has one photo,
  the main one from search results. More photos would mean fetching Alibaba's product pages, which may
  bring up the CAPTCHA.
- No variety rule by product type: two of the 3 picks on 1 December 2026 were earrings. The user
  declined a fix for now.
