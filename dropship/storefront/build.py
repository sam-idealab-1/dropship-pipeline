"""Set up a store page for one picked product: write the text, download the photo, render the page.

Each product gets a folder under data/sites/:

  <product_id>-<name>/
    public/        the website: upload this folder's contents to any static host
      index.html
      product.jpg
    site.json      private notes (cost, supplier link, the text, the price): not for upload

Building again for the same product reuses the saved text, price, photo and Buy link, so you can add a
checkout link or change the price without the text changing. Pass rewrite=True for fresh text and photo.
"""
from __future__ import annotations

import json
import math
import re
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from ..net import USER_AGENT
from .copywriting import DEFAULT_MODEL, write_copy
from .page import DEFAULT_ACCENT, money, render, safe_url

NAME = "build_site"
SITE_DEFAULTS = {
    "store_name": "",          # header and footer; defaults to the product name
    "contact_email": "",       # shown on the page if set
    "returns_policy": "",      # e.g. "Not happy? Return it within 30 days for a full refund."
    "accent_color": DEFAULT_ACCENT,
    "copywriter": "claude",    # "claude" or "template"
    "claude_model": DEFAULT_MODEL,
    "open_in_browser": True,
}
MAX_IMAGE_BYTES = 10 * 1024 * 1024


def image_extension(data: bytes) -> str | None:
    """File extension from an image's first bytes, or None if it isn't a JPEG, PNG, WebP or GIF."""
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    return None


def site_config(cfg: dict) -> dict:
    return {**SITE_DEFAULTS, **{k: v for k, v in (cfg.get("site") or {}).items() if v is not None}}


def retail_price(product: dict) -> float:
    """Default price: Alibaba's suggested retail, rounded down to .99 ($118.19 -> $117.99).

    Without a suggested retail, 2.5x the unit cost.
    """
    base = product.get("suggested_retail") or (product.get("cost_from") or 0) * 2.5
    return round(math.floor(base) - 0.01, 2) if base >= 1 else round(base, 2)


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:50].rstrip("-") or "product"


def download_image(url: str, dest_dir: Path, timeout: float = 30) -> str:
    """Save the product photo as dest_dir/product.<ext> and return the file name."""
    url = ("https:" + url) if url.startswith("//") else url
    if not url.lower().startswith(("https://", "http://")):
        raise ValueError(f"not a web address: {url!r}")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        declared = resp.headers.get_content_type()
        data = resp.read(MAX_IMAGE_BYTES + 1)
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError("image is larger than 10 MB")
    # Go by the file's first bytes: Alibaba's CDN sometimes serves a JPEG labeled as PNG.
    ext = image_extension(data)
    if not ext:
        raise ValueError(f"not an image ({declared})")
    for old in dest_dir.glob("product.*"):
        old.unlink()
    (dest_dir / f"product{ext}").write_bytes(data)
    return f"product{ext}"


def find_site_dir(sites_root: Path, product_id: str) -> Path | None:
    matches = sorted(p for p in sites_root.glob(f"{product_id}-*") if p.is_dir())
    return matches[0] if matches else None


def build_site(db, data_dir: str | Path, product: dict, cfg: dict | None = None, *, price: float | None = None,
               buy_url: str | None = None, rewrite: bool = False, writer: str | None = None, client=None,
               fetch_image=download_image) -> dict:
    """Build (or rebuild) the store page for `product`, a full product row from the database.

    buy_url: None keeps the saved link, "" removes it. Raises ValueError for a link that isn't http(s).
    Returns {"dir", "index", "price", "buy_url", "copy", "copy_source", "notes"}.
    """
    site = {**SITE_DEFAULTS, **(cfg or {})}
    pid = str(product["product_id"])
    sites_root = Path(data_dir) / "sites"
    folder = find_site_dir(sites_root, pid)
    state = {}
    if folder and (folder / "site.json").exists():
        state = json.loads((folder / "site.json").read_text(encoding="utf-8"))

    if buy_url is not None and buy_url.strip() and not safe_url(buy_url):
        raise ValueError(f"The Buy link must start with https:// (got {buy_url!r})")
    link = state.get("buy_url") if buy_url is None else (safe_url(buy_url) or None)
    if price is not None and price <= 0:
        raise ValueError("The price must be more than 0")
    price = round(price if price is not None else (state.get("price") or retail_price(product)), 2)

    run_id = db.start_run(NAME, {"product_id": pid, "price": price, "buy_url": bool(link), "rewrite": rewrite})
    try:
        notes = []
        if state.get("copy") and not rewrite:
            copy, source = state["copy"], state.get("copy_source", "template")
        else:
            copy, source, note = write_copy(product, price, writer or site["copywriter"],
                                            model=site["claude_model"], client=client)
            if note:
                notes.append(note)

        folder = folder or sites_root / f"{pid}-{slugify(copy['product_name'])}"
        public = folder / "public"
        public.mkdir(parents=True, exist_ok=True)

        image = next((p.name for p in sorted(public.glob("product.*"))), None)
        if rewrite or not image:
            try:
                image = fetch_image(product.get("image") or "", public)
            except Exception as e:  # keep going with the old photo, or link to Alibaba's
                notes.append(f"Couldn't download the product photo ({e}); "
                             + ("kept the previous one." if image else "the page links to Alibaba's copy instead."))
                image = image or product.get("image") or ""

        html = render(copy, price=price, currency=product.get("currency") or "USD", image=image, buy_url=link,
                      store_name=site["store_name"], contact_email=site["contact_email"],
                      returns_policy=site["returns_policy"], accent=site["accent_color"],
                      free_shipping=bool(product.get("free_shipping")), ships_in_48h=bool(product.get("ships_in_48h")))
        index = public / "index.html"
        index.write_text(html, encoding="utf-8")

        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        state = {
            "product_id": pid, "title": product.get("title"), "alibaba_url": product.get("url"),
            "cost_from": product.get("cost_from"), "suggested_retail": product.get("suggested_retail"),
            "price": price, "buy_url": link, "copy_source": source, "copy": copy,
            "created_at": state.get("created_at") or now, "updated_at": now,
        }
        (folder / "site.json").write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception as e:
        db.finish_run(run_id, "failed", 0, str(e))
        raise
    db.finish_run(run_id, "ok", 1)
    return {"dir": folder, "index": index, "price": price, "buy_url": link, "copy": copy,
            "copy_source": source, "notes": notes, "run_id": run_id}


def _shown(path: Path) -> str:
    """The path relative to the current folder when it's inside it, else in full."""
    try:
        return str(Path(path).resolve().relative_to(Path.cwd().resolve()))
    except ValueError:
        return str(path)


def summary(result: dict, product: dict) -> list[str]:
    """Lines to print after a build."""
    price, cost = result["price"], product.get("cost_from")
    currency = product.get("currency") or "USD"
    gross = f" (cost {money(cost, currency)} -> ~{money(price - cost, currency)}/unit gross)" if cost else ""
    lines = [f'Store page for "{result["copy"]["product_name"]}" is ready:',
             f"  {_shown(result['index'])}",
             f"  Price {money(price, currency)}{gross} · text by {result['copy_source']}"]
    if cost and price <= cost:
        lines.append(f"  Warning: the price is at or below the unit cost ({money(cost, currency)}).")
    lines += [f"  Note: {n}" for n in result["notes"]]
    if not result["buy_url"]:
        lines += ['  No Buy link yet, so the button says "Coming soon". Add your checkout link with:',
                  f"    python3 -m dropship site --product-id {product['product_id']} --buy-url https://..."]
    lines.append(f"  To put it online, upload the contents of {_shown(result['index'].parent)}/ to any static host."
                 " (site.json next to it is private: don't upload it.)")
    return lines
