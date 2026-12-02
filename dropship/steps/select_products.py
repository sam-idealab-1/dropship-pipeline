"""Step 2: pick the few products that look best to start selling today.

By default it picks 3 products from what step 1 scraped:

1. Requirements: trending, has Alibaba's margin estimate, free shipping, unit cost up to `max_cost`,
   at least `min_profit_per_unit` dollars between cost and suggested retail, and no licensed brand
   names in the title (`exclude_keywords`, plus your own `extra_exclude_keywords`).
2. Ranking (`rank_by`):
   starter          (default) a 0-100 score: 35% margin + 35% dollar profit per unit (both as
                    percentile ranks among the candidates) + 15% ships within 48h + 15% rating
                    (unrated counts as neutral).
   margin           Alibaba's margin estimate, highest first.
   profit_per_unit  suggested retail minus unit cost, highest first.
   balanced         average percentile of margin and profit per unit.
3. Variety: no two picks from the same supplier, and no near-duplicate titles.
4. Fresh picks: products recommended in the last `avoid_repeats_days` days are skipped, unless there
   aren't enough new ones; then the best repeats fill the gap and are marked as such.

profit_per_unit is gross: suggested retail minus the lowest unit cost, before shipping, fees and ads.
"""
from __future__ import annotations

import re
from datetime import datetime

from ..storage import write_csv, write_json

NAME = "select_products"
RANK_OPTIONS = ("starter", "margin", "profit_per_unit", "balanced")
DEFAULTS = {
    "top_n": 3,
    "rank_by": "starter",
    "require_trending": True,
    "require_free_shipping": True,
    "max_cost": 50.0,
    "min_profit_per_unit": 10.0,
    "min_margin_pct": None,
    "min_rating": None,
    "one_per_supplier": True,
    "avoid_repeats_days": 30,
    # Titles naming licensed brands/characters are likely knock-offs that can get a store suspended.
    # A simple word match, not a legal check.
    "exclude_keywords": [
        "nintendo", "n64", "switch oled", "playstation", "xbox", "pokemon", "disney", "marvel", "star wars",
        "mortal kombat", "barbie", "lego", "nike", "adidas", "jordan", "yeezy", "gucci", "louis vuitton",
        "chanel", "dior", "rolex", "cartier", "supreme", "north face", "airpods", "apple watch", "stanley cup",
        "ben johns", "ben john",
    ],
}
STARTER_WEIGHTS = {"margin": 0.35, "profit": 0.35, "fast_dispatch": 0.15, "rating": 0.15}
SIMILAR_TITLE = 0.35  # word-overlap (Jaccard) above which two titles count as the same kind of product
EXPORT_FIELDS = [
    "rank", "product_id", "title", "cost_from", "suggested_retail", "profit_per_unit", "profit_margin_pct",
    "score", "price", "is_trending", "free_shipping", "ships_in_48h", "rating", "supplier_country",
    "repeat", "why", "url", "image",
]
_STOPWORDS = set("the and for with from new set pcs pc piece pieces women men womens mens kids style high quality "
                 "inch inches size color colors black white usa stock free shipping hot sale".split())


def profit_per_unit(p: dict) -> float | None:
    if p.get("suggested_retail") is None or p.get("cost_from") is None:
        return None
    return round(p["suggested_retail"] - p["cost_from"], 2)


def _percentiles(values: list[float | None]) -> list[float]:
    """Percentile rank (0-100) of each value among the non-missing ones. Missing values get 0."""
    present = sorted(v for v in values if v is not None)
    n = len(present)
    out = []
    for v in values:
        if v is None or not n:
            out.append(0.0)
        else:
            below = sum(1 for x in present if x < v)
            equal = sum(1 for x in present if x == v)
            out.append(100.0 * (below + 0.5 * equal) / n)
    return out


def _words(title: str) -> set[str]:
    return {w for w in re.findall(r"[a-z]{3,}", (title or "").lower()) if w not in _STOPWORDS}


def _similar(a: str, b: str) -> bool:
    wa, wb = _words(a), _words(b)
    if not wa or not wb:
        return False
    return len(wa & wb) / len(wa | wb) >= SIMILAR_TITLE


def _why(p: dict) -> str:
    parts = []
    if p.get("is_trending"):
        parts.append("Trending")
    if p.get("profit_margin_pct") is not None:
        parts.append(f"{p['profit_margin_pct']:g}% margin")
    if p.get("profit_per_unit") is not None:
        parts.append(f"~${p['profit_per_unit']:.2f}/unit gross")
    if p.get("ships_in_48h"):
        parts.append("ships in 48h")
    if p.get("free_shipping"):
        parts.append("free shipping")
    if p.get("rating"):
        parts.append(f"rated {p['rating']:g}")
    if p.get("repeat"):
        parts.append("also picked recently")
    return " · ".join(parts)


def _passes(p: dict, cfg: dict) -> bool:
    if p.get("profit_margin_pct") is None:
        return False  # can't judge profitability without Alibaba's estimate
    if p["profit_per_unit"] is not None and p["profit_per_unit"] <= 0:
        return False  # suggested retail is at or below cost
    if cfg["require_trending"] and not p.get("is_trending"):
        return False
    if cfg["require_free_shipping"] and not p.get("free_shipping"):
        return False
    if cfg["max_cost"] and (p.get("cost_from") is None or p["cost_from"] > cfg["max_cost"]):  # 0 = no cap
        return False
    if cfg["min_profit_per_unit"] and (p["profit_per_unit"] or 0) < cfg["min_profit_per_unit"]:
        return False
    if cfg["min_margin_pct"] is not None and p["profit_margin_pct"] < cfg["min_margin_pct"]:
        return False
    if cfg["min_rating"] is not None and (p.get("rating") or 0) < cfg["min_rating"]:
        return False
    if _brand_hit(p.get("title"), (cfg.get("exclude_keywords") or []) + (cfg.get("extra_exclude_keywords") or [])):
        return False
    return True


def _brand_hit(title: str | None, keywords: list[str]) -> str | None:
    """The first excluded keyword found in the title as whole word(s), if any."""
    text = (title or "").lower()
    for kw in keywords:
        if re.search(r"(?<![a-z0-9])" + re.escape(kw.lower()) + r"(?![a-z0-9])", text):
            return kw
    return None


def _score(candidates: list[dict], rank_by: str):
    """Set p['score'] on each candidate and return a sort key (best first)."""
    if rank_by in ("starter", "balanced"):
        margin_pct = _percentiles([p["profit_margin_pct"] for p in candidates])
        profit_pct = _percentiles([p["profit_per_unit"] for p in candidates])
        for p, m, pr in zip(candidates, margin_pct, profit_pct):
            if rank_by == "balanced":
                p["score"] = round((m + pr) / 2, 1)
            else:
                w = STARTER_WEIGHTS
                rating = p["rating"] * 20 if p.get("rating") else 50.0  # unrated counts as neutral
                p["score"] = round(w["margin"] * m + w["profit"] * pr
                                   + w["fast_dispatch"] * (100.0 if p.get("ships_in_48h") else 0.0)
                                   + w["rating"] * rating, 1)
        return lambda p: (-p["score"], -p["profit_margin_pct"])
    if rank_by == "profit_per_unit":
        for p in candidates:
            p["score"] = p["profit_per_unit"]
        return lambda p: (-(p["profit_per_unit"] if p["profit_per_unit"] is not None else float("-inf")),
                          -p["profit_margin_pct"])
    for p in candidates:
        p["score"] = p["profit_margin_pct"]
    return lambda p: (-p["profit_margin_pct"], -(p["profit_per_unit"] or 0))


def select(products: list[dict], cfg: dict | None = None, recent_ids: set[str] | None = None) -> list[dict]:
    """Filter, rank and pick. Returns at most top_n rows, best first, with rank/score/why/repeat added."""
    cfg = {**DEFAULTS, **{k: v for k, v in (cfg or {}).items() if v is not None}}
    if cfg["rank_by"] not in RANK_OPTIONS:
        raise ValueError(f"rank_by must be one of {', '.join(RANK_OPTIONS)}, not {cfg['rank_by']!r}")
    recent_ids = recent_ids or set()

    candidates = [c for c in ({**p, "profit_per_unit": profit_per_unit(p)} for p in products) if _passes(c, cfg)]
    ranked = sorted(candidates, key=_score(candidates, cfg["rank_by"]))
    top_n = int(cfg["top_n"])

    picked: list[dict] = []

    def fits(p):
        for q in picked:
            if cfg["one_per_supplier"] and p.get("supplier_member_id") and p["supplier_member_id"] == q.get("supplier_member_id"):
                return False
            if _similar(p["title"], q["title"]):
                return False
        return True

    # New products first; recently recommended ones only fill any remaining slots.
    for allow_repeats in (False, True):
        for p in ranked:
            if len(picked) >= top_n:
                break
            is_repeat = p["product_id"] in recent_ids
            if is_repeat != allow_repeats or any(q["product_id"] == p["product_id"] for q in picked) or not fits(p):
                continue
            picked.append({**p, "repeat": is_repeat})
    for i, p in enumerate(picked, 1):
        p["rank"] = i
        p["why"] = _why(p)
    return picked


def _print_picks(picks: list[dict]):
    for p in picks:
        cost = f"${p['cost_from']:.2f}" if p.get("cost_from") is not None else "?"
        retail = f"${p['suggested_retail']:.2f}" if p.get("suggested_retail") is not None else "?"
        print(f"\n  {p['rank']}. {p['title'][:90]}")
        print(f"     Cost {cost} -> suggested retail {retail} | score {p['score']}")
        print(f"     {p['why']}")
        print(f"     {p['url']}")


def run(ctx) -> dict:
    cfg = {**DEFAULTS, **{k: v for k, v in ctx.config.get(NAME, {}).items() if v is not None}}
    source_run_id = (ctx.results.get("scrape_alibaba") or {}).get("run_id") or ctx.db.latest_run_id("scrape_alibaba")
    if source_run_id is None:
        raise SystemExit("No scraped products yet. Run step 1 first: python -m dropship scrape-alibaba")
    products = ctx.db.alibaba_products_for_run(source_run_id)
    days = int(cfg["avoid_repeats_days"] or 0)
    recent = ctx.db.recently_selected_ids(NAME, days) if days > 0 else set()

    rules = {k: v for k, v in cfg.items() if v not in (None, False) and k != "exclude_keywords"}
    rules["exclude_keywords"] = f"{len(cfg.get('exclude_keywords') or [])} terms"
    print(f"  Ranking {len(products)} products from scrape run #{source_run_id}"
          + (f" | skipping {len(recent)} picked in the last {days} days" if recent else ""))
    print(f"  Rules: {rules}")
    run_id = ctx.db.start_run(NAME, {**rules, "source_run_id": source_run_id})
    picks = select(products, cfg, recent)
    ctx.db.save_selection(run_id, source_run_id, picks)

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    csv_path = ctx.data_dir / "exports" / f"picks_{stamp}.csv"
    json_path = csv_path.with_suffix(".json")
    write_csv(csv_path, picks, EXPORT_FIELDS)
    write_json(json_path, [{k: p.get(k) for k in EXPORT_FIELDS} for p in picks])
    ctx.db.finish_run(run_id, "ok", len(picks))

    if picks:
        print(f"\n  Top {len(picks)} to start selling today:")
        _print_picks(picks)
        print("\n  Before listing: check what similar products actually sell for (Alibaba's suggested retail can be"
              " optimistic) and that the product isn't a branded knock-off.")
        if any(p["repeat"] for p in picks):
            print("\n  Some picks repeat recent ones: not enough new products passed the rules."
                  " Fetch more candidates (--max-products) or loosen max_cost / min_profit_per_unit.")
    if len(picks) < int(cfg["top_n"]):
        passed = sum(_passes({**p, "profit_per_unit": profit_per_unit(p)}, cfg) for p in products)
        print(f"\n  Only {len(picks)} of {cfg['top_n']} picks: {passed} of {len(products)} candidates passed the rules."
              " Loosen max_cost / min_profit_per_unit, or fetch more candidates.")
    print(f"\n  Saved picks (run #{run_id}) -> {csv_path.name} / {json_path.name}")
    return {"run_id": run_id, "source_run_id": source_run_id, "count": len(picks),
            "product_ids": [p["product_id"] for p in picks], "csv": str(csv_path), "json": str(json_path)}
