"""Render a one-product store page as a single self-contained HTML file (no external scripts or fonts)."""
from __future__ import annotations

import json
import re
from datetime import date
from html import escape

DEFAULT_ACCENT = "#1f6f5c"
_SYMBOLS = {"USD": "$", "CAD": "$", "AUD": "$", "EUR": "€", "GBP": "£"}


def money(amount: float, currency: str = "USD") -> str:
    symbol = _SYMBOLS.get((currency or "USD").upper())
    return f"{symbol}{amount:,.2f}" if symbol else f"{amount:,.2f} {currency}"


def safe_url(url: str | None) -> str | None:
    """Only http(s) links are allowed on the Buy button."""
    url = (url or "").strip()
    return url if re.match(r"^https?://[^\s\"'<>]+$", url, flags=re.IGNORECASE) else None


def _accent(color: str | None) -> str:
    return color if color and re.fullmatch(r"#[0-9a-fA-F]{6}", color) else DEFAULT_ACCENT


def _json_ld(copy: dict, price: float, currency: str, image: str, buy_url: str | None) -> str:
    offer = {"@type": "Offer", "price": f"{price:.2f}", "priceCurrency": currency,
             "availability": "https://schema.org/InStock"}
    if buy_url:
        offer["url"] = buy_url
    data = {"@context": "https://schema.org", "@type": "Product", "name": copy["product_name"],
            "description": copy["meta_description"], "image": [image], "offers": offer}
    # No raw "<" inside a <script> block ("</script>" or "<!--" could break out of it); < is still valid JSON.
    return json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")


_CHECK = ('<svg viewBox="0 0 20 20" aria-hidden="true"><path d="M7.7 13.6 4.4 10.3l-1.2 1.2 4.5 4.5 9.1-9.1'
          '-1.2-1.2z"/></svg>')
_TRUCK = ('<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 6h11v9H3zM14 9h4l3 3v3h-7z" fill="none" '
          'stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/><circle cx="7" cy="17" r="1.8"/>'
          '<circle cx="17.5" cy="17" r="1.8"/></svg>')
_CLOCK = ('<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="8.5" fill="none" '
          'stroke="currentColor" stroke-width="1.6"/><path d="M12 7.5V12l3 2" fill="none" stroke="currentColor" '
          'stroke-width="1.6" stroke-linecap="round"/></svg>')


def render(copy: dict, *, price: float, currency: str = "USD", image: str, buy_url: str | None = None,
           store_name: str | None = None, contact_email: str | None = None, returns_policy: str | None = None,
           accent: str | None = None, free_shipping: bool = False, ships_in_48h: bool = False) -> str:
    """The full HTML page. Every piece of text is escaped; buy_url must already be checked with safe_url()."""
    e = escape
    name = copy["product_name"]
    store = (store_name or "").strip() or name
    price_text = money(price, currency)
    buy_url = safe_url(buy_url)
    if buy_url:
        buy = f'<a class="buy" href="{e(buy_url)}" rel="noopener">Buy now · {e(price_text)}</a>'
        buy_small = f'<a class="buy" href="{e(buy_url)}" rel="noopener">Buy now</a>'
    else:
        buy = '<span class="buy is-off" aria-disabled="true">Coming soon</span>'
        buy_small = '<span class="buy is-off" aria-disabled="true">Coming soon</span>'

    perks = []
    if free_shipping:
        perks.append(f"<li>{_TRUCK}<span>Free shipping</span></li>")
    if ships_in_48h:
        perks.append(f"<li>{_CLOCK}<span>Dispatched within 48 hours</span></li>")
    perks_html = f'<ul class="perks">{"".join(perks)}</ul>' if perks else ""

    features = "".join(f"<li>{_CHECK}<span>{e(f)}</span></li>" for f in copy.get("features") or [])
    features_html = (f'<section class="block"><h2>Highlights</h2><ul class="features">{features}</ul></section>'
                     if features else "")
    description = "".join(f"<p>{e(p)}</p>" for p in copy.get("description") or [])

    shipping_lines = []
    if free_shipping:
        shipping_lines.append("Shipping is free on every order.")
    if ships_in_48h:
        shipping_lines.append("Orders are dispatched within 48 hours.")
    if returns_policy:
        shipping_lines.append(returns_policy.strip())
    if contact_email:
        shipping_lines.append(f'Questions? Email <a href="mailto:{e(contact_email)}">{e(contact_email)}</a>.')
    shipping_html = "".join(f"<p>{line if line.startswith('Questions?') else e(line)}</p>" for line in shipping_lines)
    shipping_block = (f'<section class="block"><h2>Shipping{" &amp; returns" if returns_policy else ""}</h2>'
                      f"{shipping_html}</section>" if shipping_lines else "")
    contact_html = f' · <a href="mailto:{e(contact_email)}">{e(contact_email)}</a>' if contact_email else ""

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(copy["seo_title"])}</title>
<meta name="description" content="{e(copy["meta_description"])}">
<meta property="og:type" content="product">
<meta property="og:title" content="{e(copy["seo_title"])}">
<meta property="og:description" content="{e(copy["meta_description"])}">
<script type="application/ld+json">{_json_ld(copy, price, currency, image, buy_url)}</script>
<style>
:root {{
  --ink: #18181b; --muted: #5b5b63; --line: #e7e5e0; --soft: #f6f4ef; --bg: #ffffff;
  --accent: {_accent(accent)}; --accent-ink: #ffffff; --radius: 14px;
}}
* {{ box-sizing: border-box; }}
html {{ -webkit-text-size-adjust: 100%; }}
body {{
  margin: 0; background: var(--bg); color: var(--ink);
  font: 16px/1.6 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
}}
a {{ color: inherit; }}
.wrap {{ max-width: 1120px; margin: 0 auto; padding: 0 20px; }}
header {{ border-bottom: 1px solid var(--line); }}
header .wrap {{ height: 64px; display: flex; align-items: center; }}
.store {{ font-weight: 700; letter-spacing: -0.01em; font-size: 18px; text-decoration: none; }}
.hero {{ display: grid; grid-template-columns: minmax(0, 1.1fr) minmax(0, 1fr); gap: 56px; padding: 48px 0 24px;
  align-items: start; }}
.photo {{ background: var(--soft); border-radius: var(--radius); aspect-ratio: 1 / 1; overflow: hidden;
  display: flex; align-items: center; justify-content: center; }}
.photo img {{ width: 100%; height: 100%; max-width: 100%; object-fit: contain; display: block; }}
h1 {{ font-size: clamp(28px, 3.4vw, 40px); line-height: 1.15; letter-spacing: -0.02em; margin: 8px 0 12px; }}
.tagline {{ color: var(--muted); font-size: 18px; margin: 0 0 24px; }}
.price {{ font-size: 30px; font-weight: 700; letter-spacing: -0.01em; margin: 0 0 20px; }}
.buy {{ display: flex; align-items: center; justify-content: center; min-height: 54px; padding: 0 24px;
  border-radius: 12px; background: var(--accent); color: var(--accent-ink); font-weight: 650; font-size: 17px;
  text-decoration: none; transition: filter .15s ease, transform .15s ease; }}
.buy:hover {{ filter: brightness(1.08); }}
.buy:active {{ transform: translateY(1px); }}
.buy:focus-visible {{ outline: 3px solid var(--ink); outline-offset: 3px; }}
.buy.is-off {{ background: #d9d7d2; color: #55555c; cursor: not-allowed; }}
.perks {{ list-style: none; padding: 0; margin: 20px 0 0; display: flex; flex-wrap: wrap; gap: 10px 22px;
  color: var(--muted); font-size: 14px; }}
.perks li {{ display: flex; align-items: center; gap: 8px; }}
.perks svg {{ width: 20px; height: 20px; fill: currentColor; flex: none; }}
.details {{ display: grid; grid-template-columns: minmax(0, 1.1fr) minmax(0, 1fr); gap: 56px; padding: 24px 0 72px; }}
h1, p, li {{ overflow-wrap: anywhere; }}
.block {{ border-top: 1px solid var(--line); padding-top: 24px; margin-bottom: 32px; }}
.block h2 {{ font-size: 13px; text-transform: uppercase; letter-spacing: .08em; color: var(--muted);
  margin: 0 0 14px; }}
.block p {{ margin: 0 0 12px; }}
.features {{ list-style: none; padding: 0; margin: 0; display: grid; gap: 12px; }}
.features li {{ display: flex; gap: 12px; align-items: flex-start; }}
.features svg {{ width: 20px; height: 20px; fill: var(--accent); flex: none; margin-top: 3px; }}
footer {{ border-top: 1px solid var(--line); color: var(--muted); font-size: 14px; }}
footer .wrap {{ padding-top: 24px; padding-bottom: 32px; }}
.bar {{ display: none; }}
@media (max-width: 820px) {{
  .hero, .details {{ grid-template-columns: minmax(0, 1fr); gap: 24px; }}
  .hero {{ padding-top: 20px; }}
  .details {{ gap: 0; padding-bottom: 32px; }}
  body {{ padding-bottom: 84px; }}
  .bar {{ display: flex; position: fixed; left: 0; right: 0; bottom: 0; z-index: 10; gap: 14px; align-items: center;
    padding: 12px 16px calc(12px + env(safe-area-inset-bottom)); background: rgba(255,255,255,.96);
    border-top: 1px solid var(--line); backdrop-filter: blur(8px); }}
  .bar .bar-price {{ font-weight: 700; font-size: 18px; white-space: nowrap; }}
  .bar .buy {{ flex: 1; min-height: 48px; }}
}}
</style>
</head>
<body>
<header><div class="wrap"><a class="store" href="./">{e(store)}</a></div></header>
<main class="wrap">
  <div class="hero">
    <div class="photo"><img src="{e(image)}" alt="{e(name)}" width="800" height="800"></div>
    <div>
      <h1>{e(name)}</h1>
      <p class="tagline">{e(copy["tagline"])}</p>
      <p class="price">{e(price_text)}</p>
      {buy}
      {perks_html}
    </div>
  </div>
  <div class="details">
    <section class="block"><h2>About this product</h2>{description}</section>
    <div>{features_html}{shipping_block}</div>
  </div>
</main>
<footer><div class="wrap">© {date.today().year} {e(store)}{contact_html}</div></footer>
<div class="bar"><span class="bar-price">{e(price_text)}</span>{buy_small}</div>
</body>
</html>
"""
