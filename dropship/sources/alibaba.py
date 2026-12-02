"""Client for Alibaba's dropshipping catalog API.

These are the JSON endpoints that https://www.alibaba.com/dropshipping/products
calls in the browser. They are not an official, documented API, so they may
change without notice. No login is needed: an anonymous CSRF token is enough.

Endpoints used (all under https://myconnections.alibaba.com/ajax/ecology):
  GET  /csrf/token                           -> anonymous CSRF token (+ cookie)
  POST /distribution/product/search          -> one page of products
  POST /distribution/product/searchFilter    -> available filters with product counts
  POST /category/getChildren                 -> category names for a parent category
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
from dataclasses import asdict, dataclass, fields
from typing import Callable, Iterator

from ..net import BlockedError, HttpClient

BASE = "https://myconnections.alibaba.com/ajax/ecology"
PAGE_URL = "https://www.alibaba.com/dropshipping/products"
MAX_PAGE_SIZE = 100  # largest page size the API was seen to accept

# Columns every product row has, in output order.
PRODUCT_FIELDS = [
    "product_id",
    "title",
    "price",               # display price range actually charged, e.g. "$9.54 - $10.12"
    "original_price",      # crossed-out price when a discount applies
    "cost_from",           # lowest unit cost as a number
    "currency",
    "suggested_retail",    # Alibaba's suggested resale price as a number
    "profit_margin_pct",   # Alibaba's own estimate, in percent. Its formula isn't published and it is much
                           # lower than (suggested_retail - cost_from) / cost_from, so it likely counts shipping/fees.
    "free_shipping",
    "ships_in_48h",
    "is_trending",
    "tiktok_us_ready",
    "local_warehouse",
    "rating",
    "supplier_country",
    "supplier_years",
    "supplier_member_id",
    "badges",
    "url",
    "image",
]

_BLOCK_MARKERS = ("punish", "captcha", "x5sec", "fail_sys_user_validate", "slide to verify")

# Alibaba's curated lists, shown as the banners at the top of the dropshipping page.
SECTIONS = {
    "high_profit": "High-Profit Selections: 30%+ profit margin, data-verified (roughly highest margin first)",
    "market_trending": "Market trending: high-demand items (the same set as the Trending flag)",
    "top_deals": "Exclusive Discount: deals for dropshipping",
    "fulfillment_ready": "Fulfillment Ready: CBT-enabled products",
}


class AlibabaError(RuntimeError):
    pass


@dataclass
class SearchFilters:
    """Filters Alibaba's API applies on its side. None/False means "don't filter"."""

    section: str | None = None          # one of SECTIONS, e.g. "high_profit"
    keyword: str | None = None
    category_id: str | None = None      # see `python -m dropship categories`
    ship_from: str | None = None        # 2-letter country code, e.g. "US"
    price_min: float | None = None
    price_max: float | None = None
    margin_min: float | None = None     # percent
    margin_max: float | None = None     # percent
    trending_only: bool = False
    tiktok_us_ready_only: bool = False

    @classmethod
    def from_config(cls, cfg: dict) -> "SearchFilters":
        return cls(**{f.name: cfg[f.name] for f in fields(cls) if cfg.get(f.name) not in (None, "")})

    def to_body(self) -> dict:
        body: dict = {}
        if self.section:
            if self.section not in SECTIONS:
                raise ValueError(f"Unknown section {self.section!r}. Choose from: {', '.join(SECTIONS)}")
            body["scene"] = self.section
        if self.keyword:
            body["keyword"] = self.keyword
        if self.category_id:
            body["categoryId"] = str(self.category_id)
        if self.ship_from:
            body["shipFrom"] = self.ship_from.upper()
        for attr, key in (("price_min", "priceFrom"), ("price_max", "priceTo"),
                          ("margin_min", "marginFrom"), ("margin_max", "marginTo")):
            value = getattr(self, attr)
            if value is not None:
                body[key] = f"{float(value):g}"
        if self.trending_only:
            body["isHot"] = "Y"
        if self.tiktok_us_ready_only:
            body["isTikTokUs"] = "Y"
        return body

    def active(self) -> dict:
        return {k: v for k, v in asdict(self).items() if v not in (None, False, "")}


@dataclass
class LocalFilters:
    """Filters the API doesn't offer, applied by this program after download."""

    free_shipping_only: bool = False
    ship_in_48h_only: bool = False
    min_rating: float | None = None

    @classmethod
    def from_config(cls, cfg: dict) -> "LocalFilters":
        return cls(**{f.name: cfg[f.name] for f in fields(cls) if cfg.get(f.name) not in (None, "")})

    def accepts(self, product: dict) -> bool:
        if self.free_shipping_only and not product.get("free_shipping"):
            return False
        if self.ship_in_48h_only and not product.get("ships_in_48h"):
            return False
        if self.min_rating is not None and (product.get("rating") or 0) < self.min_rating:
            return False
        return True

    def active(self) -> dict:
        return {k: v for k, v in asdict(self).items() if v not in (None, False, "")}


@dataclass
class SearchPage:
    page: int
    offers: list[dict]
    total: int | None
    page_count: int | None


def parse_money(text) -> float | None:
    """'$1,234.50 - $2,000' -> 1234.5 (the first amount)."""
    if not text:
        return None
    m = re.search(r"\d[\d,]*(?:\.\d+)?", str(text))
    return float(m.group(0).replace(",", "")) if m else None


def parse_offer(o: dict, currency: str = "USD") -> dict:
    """Turn one raw API offer into a flat product row with PRODUCT_FIELDS keys."""
    info = o.get("information") or {}
    promo = o.get("promotionInfoVO") or {}
    supplier = o.get("supplier") or {}
    has_promo = bool(promo.get("promotionPriceV2"))
    badges = [p["text"] for p in (o.get("loopSellingPoints") or []) if p.get("text")]
    badges_upper = {b.upper() for b in badges}
    margin = o.get("profitMargin")
    url = (info.get("productUrl") or "").split("?")[0]
    image = (o.get("image") or {}).get("mainImage") or ""
    rating = (o.get("reviews") or {}).get("reviewScore")
    years = supplier.get("supplierYear")
    return {
        "product_id": str(o.get("productId") or o.get("id") or ""),
        "title": (info.get("title") or "").strip(),
        "price": promo.get("promotionPriceV2") if has_promo else (promo.get("priceV2") or ""),
        "original_price": promo.get("priceV2") if has_promo else "",
        "cost_from": parse_money(
            promo.get("localPromotionPriceFromStr") or promo.get("localOriginalPriceFromStr")
            or promo.get("promotionPriceV2") or promo.get("priceV2")
        ),
        "currency": currency,
        "suggested_retail": parse_money(o.get("suggestedRetailPrice")),
        "profit_margin_pct": round(margin * 100, 1) if isinstance(margin, (int, float)) else None,
        "free_shipping": "FREE SHIPPING" in badges_upper,
        "ships_in_48h": "SHIP IN 48H" in badges_upper,
        "is_trending": o.get("isHot") == "Y",
        "tiktok_us_ready": o.get("tiktokUsReady") == "Y",
        "local_warehouse": bool(o.get("isLocalWarehouse")),
        "rating": float(rating) if rating not in (None, "") else None,
        "supplier_country": (supplier.get("supplierCountry") or {}).get("id") or "",
        "supplier_years": int(years) if str(years or "").isdigit() else None,
        "supplier_member_id": str(o.get("supplierMemberId") or ""),
        "badges": "; ".join(badges),
        "url": ("https:" + url) if url.startswith("//") else url,
        # Strip the thumbnail suffix ("..._220x220.jpg") to get the full-size image.
        "image": re.sub(r"_\d+x\d+\.(jpg|jpeg|png|webp)$", "", image),
    }


class AlibabaClient:
    def __init__(self, http: HttpClient | None = None, currency: str = "USD", language: str = "en"):
        self.http = http or HttpClient(base_headers={"Referer": PAGE_URL, "Origin": "https://www.alibaba.com"})
        self.currency = currency
        self.language = language
        self._token: str | None = None

    # --- low level ----------------------------------------------------------
    def _refresh_token(self):
        payload = self.http.request_json("GET", f"{BASE}/csrf/token")
        token = payload.get("token") if isinstance(payload, dict) else None
        if not token:
            _raise_for_payload(payload, "csrf/token")
        self._token = token

    def _post(self, path: str, body: dict):
        for attempt in (1, 2):
            if not self._token:
                self._refresh_token()
            try:
                payload = self.http.request_json("POST", f"{BASE}/{path}", body, headers={"X-XSRF-TOKEN": self._token})
            except urllib.error.HTTPError as e:
                if e.code in (401, 403) and attempt == 1:
                    self._token = None  # token expired: fetch a new one and retry once
                    continue
                raise
            code = str(payload.get("code")) if isinstance(payload, dict) else ""
            if code in ("401", "403") and attempt == 1:
                self._token = None
                continue
            if code != "200":
                _raise_for_payload(payload, path)
            return payload.get("data")
        raise AlibabaError(f"{path}: still unauthorized after refreshing the CSRF token")

    def _base_body(self, page: int = 1, size: int = 20) -> dict:
        return {
            "index": page, "size": size, "sortBy": "relevance", "useNewSearchEngine": True,
            "cur": self.currency, "language": self.language, "disableCorrection": False,
        }

    # --- endpoints ------------------------------------------------------------
    def search(self, page: int, size: int, filters: SearchFilters | None = None) -> SearchPage:
        size = max(1, min(size, MAX_PAGE_SIZE))
        data = self._post("distribution/product/search", {**self._base_body(page, size), **(filters or SearchFilters()).to_body()}) or {}
        pag = data.get("pagination") or {}
        return SearchPage(page=page, offers=data.get("offerList") or [],
                          total=pag.get("totalProductCount"), page_count=pag.get("pageCount"))

    def filter_counts(self, filters: SearchFilters | None = None) -> dict[str, list[tuple[str, int]]]:
        """Available filter values with product counts, e.g. {"dispatch_locations": [("US", 1253191), ...]}."""
        data = self._post("distribution/product/searchFilter", {**self._base_body(), **(filters or SearchFilters()).to_body()}) or {}
        return {
            pf["id"]: [(s.get("value"), s.get("count") or 0) for s in pf.get("selections") or []]
            for pf in data.get("preFilters") or [] if pf.get("id")
        }

    def categories(self, parent_id: str | int = 0) -> list[dict]:
        data = self._post("category/getChildren", {"categoryId": parent_id, "language": self.language}) or []
        return [
            {"id": str(c.get("categoryId")), "name": c.get("categoryName"), "has_children": bool(c.get("hasSubCategory"))}
            for c in data
        ]

    # --- high level -----------------------------------------------------------
    def iter_products(
        self,
        filters: SearchFilters | None = None,
        *,
        max_products: int = 100,
        page_size: int = 50,
        max_pages: int = 20,
        delay: float = 1.0,
        local: LocalFilters | None = None,
        on_page: Callable[[SearchPage, int, int], None] | None = None,
    ) -> Iterator[dict]:
        """Yield parsed products page by page until max_products, max_pages or the end of results.

        on_page(page, new_on_page, kept_so_far) is called after each page, for progress output.
        """
        seen: set[str] = set()
        kept = 0
        for page_no in range(1, max_pages + 1):
            page = self.search(page_no, page_size, filters)
            new = 0
            for offer in page.offers:
                product = parse_offer(offer, self.currency)
                if not product["product_id"] or product["product_id"] in seen:
                    continue
                seen.add(product["product_id"])
                new += 1
                if local and not local.accepts(product):
                    continue
                kept += 1
                yield product
                if kept >= max_products:
                    if on_page:
                        on_page(page, new, kept)
                    return
            if on_page:
                on_page(page, new, kept)
            if not page.offers or (page.page_count and page_no >= page.page_count):
                return
            time.sleep(delay)


def _raise_for_payload(payload, where: str):
    text = json.dumps(payload)[:2000].lower() if not isinstance(payload, str) else payload[:2000].lower()
    if any(marker in text for marker in _BLOCK_MARKERS):
        raise BlockedError(
            f"Alibaba asked for human verification on {where}. Stopping; wait a while (or lower the request rate) and try again."
        )
    code = payload.get("code") if isinstance(payload, dict) else None
    message = payload.get("message") if isinstance(payload, dict) else None
    raise AlibabaError(f"{where} failed: code={code} message={message}")
