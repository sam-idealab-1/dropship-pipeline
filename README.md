# Dropship pipeline

Each run picks **3 products that look best to start selling today**, from
[Alibaba's dropshipping catalog](https://www.alibaba.com/dropshipping/products):

1. **`scrape_alibaba`**: pulls 200 fresh candidates from Alibaba's *High-Profit Selections* list,
   keeping only products Alibaba flags as *Trending*.
2. **`select_products`**: scores them and picks 3: profitable, trending, fast to ship, from different
   suppliers, and not recommended in the last 30 days.

Then you choose one of the 3, and it **sets up a store page** for that product: a ready-to-host website
with the product photo, name, price, description and a Buy button (see "Store pages" below).

Python 3.11+ and nothing to install: it uses only the standard library. The one exception is optional:
to have Claude write the store page text, `pip install anthropic` and set an API key.

## Run it

```bash
python3 -m dropship run
```

Sample output:

```
  Top 3 to start selling today:

  1. 1pc Christmas Rattan New Year Holiday Party Decorative Item Balcony Railing Door Wreath ...
     Cost $13.42 -> suggested retail $45.18 | score 76.3
     Trending · 236.7% margin · ~$31.76/unit gross · ships in 48h · free shipping · rated 5
     https://www.alibaba.com/product-detail/...
```

The picks are also saved to `data/exports/picks_<timestamp>.csv` / `.json` and the `selections` table
in `data/pipeline.db`. Before listing a product, check what similar products actually sell for, and
that it isn't a branded knock-off (see "Treat the numbers as estimates" below).

After the picks, it asks which one should get a store page:

```
Set up a store page for one of these? Enter 1-3, or press Enter to skip: 2
```

Other commands:

```bash
python3 -m dropship run --keyword lamp          # today's 3 picks among lamps
python3 -m dropship select --top 5 --max-cost 30   # re-pick from the latest download, no new fetch
python3 -m dropship run --allow-repeats         # allow products recommended in earlier runs
python3 -m dropship site 2                      # store page for pick 2 of the latest run
python3 -m dropship filters                     # how many products each filter value matches
python3 -m dropship categories                  # category ids; add --parent ID for subcategories
```

| Command | What it does |
|---|---|
| `run` | Both steps, then asks which pick gets a store page. Takes the step 1 filters below plus `--max-products`, `--top`, `--rank-by`, `--max-cost`, `--allow-repeats`, and `--site N` to build pick N's page without asking. |
| `scrape-alibaba` | Only step 1. |
| `select` | Only step 2, on the latest download. Also asks about a store page, or takes `--site N`. |
| `site [N]` | Store page for pick N of the latest run (asks if N is left out). See "Store pages". |
| `filters` | Product counts per ship-from country, supplier country, category and flag, for the current filters. |
| `categories [--parent ID]` | Category ids and names. |

Flags override `config.toml` for that run. `--config path/to/other.toml` goes before the command.

## How the 3 are picked (step 2)

**Requirements.** A product must:
- be Trending,
- have Alibaba's margin estimate,
- have free shipping,
- cost **at most $50** a unit,
- leave **at least $10** between cost and Alibaba's suggested retail,
- not name a licensed brand in its title.

**Score (0-100).** 35% margin and 35% dollars per unit, both ranked against the other candidates.
Then 15% for shipping within 48 hours, and 15% for rating (an unrated product counts as a neutral 2.5/5).

**Variety.** No two picks from the same supplier, and no near-duplicate titles.

**Fresh each run.** Products recommended in the last 30 days are skipped. If fewer than 3 new products
qualify, the best recent ones fill the gap and are marked "also picked recently".

Settings live under `[select_products]` in `config.toml` (flag in brackets):

| Key | Default | Meaning |
|---|---|---|
| `top_n` (`--top`) | 3 | How many products to pick. |
| `rank_by` (`--rank-by`) | `starter` | `starter`: the score above.<br>`margin`: Alibaba's margin only.<br>`profit_per_unit`: dollars per unit only.<br>`balanced`: margin and dollars equally. |
| `max_cost` (`--max-cost`) | 50 | Highest unit cost. `0` = no cap. |
| `min_profit_per_unit` (`--min-profit`) | 10 | Fewest dollars between cost and suggested retail. `0` = no minimum. |
| `avoid_repeats_days` (`--allow-repeats` sets 0) | 30 | Skip products recommended this many days back. |
| `require_trending` (`--include-non-trending`) | true | Require Alibaba's Trending flag. |
| `require_free_shipping` | true | Require free shipping. |
| `one_per_supplier` | true | Picks come from different suppliers. |
| `min_margin_pct` (`--min-margin`), `min_rating` (`--min-rating`) | off | Extra thresholds. Few products are rated, so `min_rating` cuts hard. |
| `extra_exclude_keywords` | | Your own words to skip, e.g. `["hello kitty"]`. They're added to the built-in brand list (Nintendo, Disney, Nike, Rolex, ...) in `dropship/steps/select_products.py`. |

### Treat the numbers as estimates

- **Margin:** `profit_margin_pct` is Alibaba's estimate, and it often disagrees with its own suggested
  retail price. For example, hair bundles at $16 with a $157.79 suggested retail show only 172%.
- **Dollars per unit:** `profit_per_unit` is simply suggested retail minus cost. That's gross, before
  shipping, fees and ads, and the suggested retail can be optimistic.
- **Cost:** `cost_from` is the lowest price tier, which can need a minimum quantity.
- **Brands:** the brand check is a word match on the title, not a legal review.

These numbers are good for comparing products, not for predicting earnings.

## Store pages

Pick a product after `run`, or run `python3 -m dropship site N`, and the program:

1. **Writes the page text.** Claude writes a product name, tagline, two-paragraph description and 3-6
   feature bullets from the product's facts. It's told not to invent specs, name brands, or make
   urgency or health claims. If Claude isn't set up, the text is built from Alibaba's title instead.
   It's plainer and worth editing.
2. **Sets the price.** Alibaba's suggested retail, rounded down to .99 ($118.19 becomes $117.99).
   Change it with `--price`.
3. **Downloads the product photo** next to the page, so the page doesn't load anything from Alibaba.
4. **Writes the page and opens it in your browser.** It's one HTML file with no outside scripts or
   fonts. It works on phones (with a Buy bar along the bottom) and includes the product data search
   engines read.

```
data/sites/<product id>-<name>/
  public/          the website: upload this folder's contents to any static host (Netlify, GitHub Pages, ...)
    index.html
    product.jpg
  site.json        private notes: cost, supplier link, price, Buy link, the text. Don't upload it.
```

**The Buy button.** It goes to a checkout link you create, such as a
[Stripe Payment Link](https://stripe.com/payments/payment-links) or a PayPal link. Until you add one,
it says "Coming soon":

```bash
python3 -m dropship site 2 --buy-url https://buy.stripe.com/...
```

Building again keeps the text, price, photo and Buy link from last time, so adding a link or changing the
price doesn't rewrite the page. `--rewrite` asks for new text and downloads the photo again.

| Flag | Meaning |
|---|---|
| `--price` | Selling price. Kept for later rebuilds. |
| `--buy-url` | Checkout link (must start with `https://`). `--buy-url ""` removes it. |
| `--product-id` | Any product in the database, instead of a pick number. |
| `--rewrite` | New text and photo. |
| `--template` | Text from Alibaba's title, without Claude. |
| `--no-open` | Don't open the browser. |

Settings live under `[site]` in `config.toml`: `store_name` (defaults to the product's name),
`contact_email`, `returns_policy`, `accent_color`, `copywriter` (`claude` or `template`), `claude_model`
and `open_in_browser`. Add a contact email and a returns policy before you take real orders.

**Setting up Claude** (optional): `pip install anthropic`, then either set `ANTHROPIC_API_KEY` or run
`ant auth login`. Each page costs one Claude request (model `claude-opus-5-5`). The request carries the product
title, your price and the shipping facts, never your unit cost. If a safety check declines the request,
the API retries it on a fallback model. If Claude still can't write the text, the page is built from
the template and the program says why.

**Before you sell:** the photo is the supplier's, so ask them whether you may use it. Also check every
claim on the page, such as "sterling silver" or "VVS moissanite", against the product itself.

## Step 1: what to fetch

Under `[alibaba]` in `config.toml`, or as flags. Alibaba applies these on its side:

| Flag | Config key | Notes |
|---|---|---|
| `--section` | `section` | `high_profit` (default; "30%+ profit margin, data-verified"), `market_trending`, `top_deals`, `fulfillment_ready`. Remove from the config to search the whole catalog. |
| `--trending` / `--include-non-trending` | `trending_only` | Alibaba's Trending flag (default on). With `run`, `--include-non-trending` also lifts step 2's trending rule. |
| `--keyword` | `keyword` | Search words. |
| `--category` | `category_id` | Top-level or subcategory id, e.g. `15` = Home & Garden. |
| `--ship-from` | `ship_from` | Country code, e.g. `US`. |
| `--price-min`, `--price-max` | `price_min`, `price_max` | Unit cost. |
| `--margin-min`, `--margin-max` | `margin_min`, `margin_max` | Alibaba's margin estimate, percent. |
| `--tiktok` | `tiktok_us_ready_only` | "TikTok Shop US Ready" products. |

The program applies these itself after download: `--free-shipping`, `--ship-48h`, `--min-rating`.
`max_products` (default 200) sets how many candidates to fetch. `max_pages` caps the requests.

**What Alibaba's API ignores.** The page defines a "By Sales" sort and free-shipping/48h filters, but
without signing in the API ignores them. So there's no sales data, and "trending" means Alibaba's flag.

## What gets saved

`data/pipeline.db` (SQLite):

- **`alibaba_products`**: every product ever seen, with its latest data plus `first_seen_at` / `last_seen_at`.
- **`alibaba_snapshots`**: price, cost and margin of each product in each download, for price history.
- **`selections`**: every run's picks, with rank, score, `profit_per_unit` and the `why` line. Used to avoid repeats.
- **`runs`**: one row per step run, with its settings, item count and status (`ok`, `failed`, `blocked`).
  Store page builds are logged here too, as `build_site`.

Store pages are in `data/sites/` (see "Store pages"). To start fresh (forget past picks), delete the
`data/` folder. That deletes the store pages too.

## Adding a step

1. Create `dropship/steps/<your_step>.py` with `NAME = "<your_step>"` and a `run(ctx) -> dict` function.
2. Register it in `dropship/steps/__init__.py`.
3. Add it to `steps` in `config.toml`.

The picks are `ctx.db.selection_for_run(ctx.results["select_products"]["run_id"])`: full product rows,
best first. A `[your_step]` section in `config.toml` shows up as `ctx.config["your_step"]`.

## How it talks to Alibaba

It calls the same JSON endpoints the dropshipping page uses in the browser
(`myconnections.alibaba.com/ajax/ecology/...`), with an anonymous token and no login. This is not an
official API, so it can change without notice. If Alibaba answers with a verification page, the run
stops with status `blocked` and keeps what it already fetched. It doesn't try to get around
verification. Wait a while or raise `delay_seconds`.

## Tests

```bash
python3 -m unittest discover -s tests
```

The tests run offline, against a saved API response and made-up products. Claude and the photo
download are replaced by fakes, so the tests need neither the `anthropic` package nor a network.
