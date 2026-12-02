"""Command line: python -m dropship <command> ..."""
from __future__ import annotations

import argparse
import importlib.util
import sys
import urllib.error
import webbrowser
from pathlib import Path

from .config import load_config
from .net import BlockedError
from .pipeline import run_pipeline
from .sources.alibaba import SECTIONS, AlibabaClient, AlibabaError, SearchFilters
from .steps import STEPS
from .steps.select_products import RANK_OPTIONS
from .storage import Storage
from .storefront import build_site, site_config, summary
from .storefront.build import find_site_dir

# argparse dest -> (config section, key)
SERVER_FILTER_ARGS = {
    "section": ("alibaba", "section"),
    "keyword": ("alibaba", "keyword"),
    "category": ("alibaba", "category_id"),
    "ship_from": ("alibaba", "ship_from"),
    "price_min": ("alibaba", "price_min"),
    "price_max": ("alibaba", "price_max"),
    "margin_min": ("alibaba", "margin_min"),
    "margin_max": ("alibaba", "margin_max"),
    "trending": ("alibaba", "trending_only"),
    "any_trend_scrape": ("alibaba", "trending_only"),
    "tiktok": ("alibaba", "tiktok_us_ready_only"),
}
SCRAPE_ARGS = {
    "free_shipping": ("alibaba", "free_shipping_only"),
    "ship_48h": ("alibaba", "ship_in_48h_only"),
    "min_rating": ("alibaba", "min_rating"),
    "max_products": ("alibaba", "max_products"),
    "page_size": ("alibaba", "page_size"),
}
SELECT_ARGS = {
    "top": ("select_products", "top_n"),
    "rank_by": ("select_products", "rank_by"),
    "max_cost": ("select_products", "max_cost"),
    "allow_repeats": ("select_products", "avoid_repeats_days"),
    "min_margin": ("select_products", "min_margin_pct"),
    "min_profit": ("select_products", "min_profit_per_unit"),
    "sel_min_rating": ("select_products", "min_rating"),
    "any_trend": ("select_products", "require_trending"),
}


def _add_server_filters(p: argparse.ArgumentParser):
    g = p.add_argument_group("Alibaba filters (override config.toml)")
    g.add_argument("--section", choices=list(SECTIONS), help="one of Alibaba's curated lists, e.g. high_profit")
    g.add_argument("--keyword", help='search words, e.g. "hoodie"')
    g.add_argument("--category", help="category id (see the `categories` command)")
    g.add_argument("--ship-from", help="ship-from country code, e.g. US")
    g.add_argument("--price-min", type=float, help="minimum unit cost")
    g.add_argument("--price-max", type=float, help="maximum unit cost")
    g.add_argument("--margin-min", type=float, help="minimum profit margin, percent")
    g.add_argument("--margin-max", type=float, help="maximum profit margin, percent")
    trend = g.add_mutually_exclusive_group()
    trend.add_argument("--trending", action="store_true", default=None, help="only Alibaba's 'Trending' products")
    trend.add_argument("--include-non-trending", dest="any_trend_scrape", action="store_false", default=None,
                       help="don't limit to trending products")
    g.add_argument("--tiktok", action="store_true", default=None, help="only 'TikTok Shop US Ready' products")


def _add_select_options(p: argparse.ArgumentParser, full: bool = True):
    g = p.add_argument_group("Selection (step 2, overrides config.toml)")
    g.add_argument("--top", type=int, help="how many products to pick (default 3)")
    g.add_argument("--rank-by", choices=RANK_OPTIONS, help="starter (default), margin, profit_per_unit or balanced")
    g.add_argument("--max-cost", type=float, help="highest unit cost to consider (default 50)")
    g.add_argument("--allow-repeats", action="store_const", const=0, default=None,
                   help="allow products recommended in earlier runs")
    if full:
        g.add_argument("--min-margin", type=float, help="minimum margin, percent")
        g.add_argument("--min-profit", type=float, help="minimum gross profit per unit, in dollars (default 10)")
        g.add_argument("--min-rating", dest="sel_min_rating", metavar="RATING", type=float,
                       help="minimum rating (drops unrated)")
        g.add_argument("--include-non-trending", dest="any_trend", action="store_false", default=None,
                       help="don't require the Trending flag")


def _apply(cfg: dict, args: argparse.Namespace, *mappings: dict):
    for mapping in mappings:
        for dest, (section, key) in mapping.items():
            value = getattr(args, dest, None)
            if value is not None:
                cfg.setdefault(section, {})[key] = value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m dropship", description="Dropship product pipeline.")
    parser.add_argument("--config", help="path to config.toml (default: the one next to this package)")
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="run the pipeline steps listed in config.toml")
    p_run.add_argument("--steps", help=f"comma-separated steps to run instead (available: {', '.join(STEPS)})")
    p_run.add_argument("--max-products", type=int, help="how many products step 1 fetches")
    p_run.add_argument("--site", type=int, metavar="N",
                       help="then set up a store page for pick N, without asking")
    _add_server_filters(p_run)
    _add_select_options(p_run, full=False)

    p_scrape = sub.add_parser("scrape-alibaba", help="run only step 1, with optional filter overrides")
    _add_server_filters(p_scrape)
    g = p_scrape.add_argument_group("other options")
    g.add_argument("--free-shipping", action="store_true", default=None, help="keep only products with free shipping")
    g.add_argument("--ship-48h", action="store_true", default=None, help="keep only products that ship within 48h")
    g.add_argument("--min-rating", type=float, help="keep only products rated at least this (unrated are dropped)")
    g.add_argument("--max-products", type=int, help="how many products to save")
    g.add_argument("--page-size", type=int, help="products per API request (max 100)")

    p_select = sub.add_parser("select", help="run only step 2 on the latest scrape")
    p_select.add_argument("--site", type=int, metavar="N", help="then set up a store page for pick N, without asking")
    _add_select_options(p_select)

    p_site = sub.add_parser("site", help="set up a store page for one of the latest picks")
    p_site.add_argument("pick", nargs="?", type=int, help="which of the latest picks (1, 2, 3...); asks if left out")
    p_site.add_argument("--product-id", help="any product in the database, instead of a pick number")
    p_site.add_argument("--price", type=float, help="selling price (default: Alibaba's suggested retail, as .99)")
    p_site.add_argument("--buy-url", help='checkout link for the Buy button, e.g. a Stripe Payment Link; "" removes it')
    p_site.add_argument("--rewrite", action="store_true", help="write new page text and download the photo again")
    p_site.add_argument("--template", action="store_true", help="write the text from the template, not Claude")
    p_site.add_argument("--no-open", action="store_true", help="don't open the page in the browser")

    p_filters = sub.add_parser("filters", help="show how many products each filter value matches")
    _add_server_filters(p_filters)

    p_cats = sub.add_parser("categories", help="list Alibaba category ids and names")
    p_cats.add_argument("--parent", default="0", help="parent category id (default: top level)")
    return parser


def cmd_filters(cfg: dict):
    a = cfg["alibaba"]
    client = AlibabaClient(currency=a["currency"], language=a["language"])
    filters = SearchFilters.from_config(a)
    counts = client.filter_counts(filters)
    names = {c["id"]: c["name"] for c in client.categories(0)}
    print(f"Filters applied: {filters.active() or 'none'}\n")

    def show(title, key, limit=12, label=lambda v: v):
        rows = sorted(counts.get(key, []), key=lambda r: -r[1])[:limit]
        if rows:
            print(title)
            for value, n in rows:
                print(f"  {label(value):<45} {n:>12,}")
            print()

    def yes(key):
        return dict(counts.get(key, [])).get("Y", 0)

    print("Product flags")
    for title, key in (("Trending", "is_hot"), ("Free shipping", "is_free_shipping"),
                       ("Ships in 48h", "is_48h_shipping"), ("Certified warehouse", "is_certified_warehouse")):
        print(f"  {title:<45} {yes(key):>12,}")
    print()
    show("Ship from (--ship-from)", "dispatch_locations")
    show("Supplier country", "country_code")
    show("Main category (--category)", "lv1_category_id", 20, lambda v: f"{v}  {names.get(v, '')}")


def cmd_categories(cfg: dict, parent: str):
    a = cfg["alibaba"]
    client = AlibabaClient(currency=a["currency"], language=a["language"])
    for c in client.categories(parent):
        print(f"{c['id']:>12}  {c['name']}{'  (has subcategories)' if c['has_children'] else ''}")


def _db(cfg: dict) -> Storage:
    return Storage(Path(cfg["pipeline"]["data_dir"]) / "pipeline.db")


def _latest_picks(db: Storage) -> list[dict]:
    run_id = db.latest_run_id("select_products")
    return db.selection_for_run(run_id) if run_id else []


def _interactive() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def _ask_pick(picks: list[dict], question: str) -> dict | None:
    """Ask which pick to use. None if the user skips or the answer isn't a pick number."""
    try:
        answer = input(f"\n{question} Enter 1-{len(picks)}, or press Enter to skip: ").strip()
    except (EOFError, KeyboardInterrupt):
        print()
        return None
    if answer.isdigit() and 1 <= int(answer) <= len(picks):
        return picks[int(answer) - 1]
    if answer:
        print(f"  {answer!r} isn't one of the picks; skipped.")
    return None


def _build_and_report(cfg: dict, db: Storage, product: dict, *, price=None, buy_url=None, rewrite=False,
                      template=False, open_page=True):
    site = site_config(cfg)
    print(f"\n== Store page: {product['title'][:80]}")
    existing = find_site_dir(Path(cfg["pipeline"]["data_dir"]) / "sites", product["product_id"])
    reusing_text = existing and (existing / "site.json").exists() and not rewrite
    if (site["copywriter"] == "claude" and not template and not reusing_text
            and importlib.util.find_spec("anthropic")):
        print("  Asking Claude to write the page text...")
    result = build_site(db, cfg["pipeline"]["data_dir"], product, site, price=price, buy_url=buy_url, rewrite=rewrite,
                        writer="template" if template else None)
    for line in summary(result, product):
        print(f"  {line}")
    if open_page and site["open_in_browser"]:
        webbrowser.open(result["index"].resolve().as_uri())
    return result


def _site_after_picks(cfg: dict, results: dict, pick: int | None):
    """After `run`/`select`: build a page for pick N, or ask which one when run interactively."""
    run_id = (results.get("select_products") or {}).get("run_id")
    if not run_id or (pick is None and not _interactive()):
        return
    with _db(cfg) as db:
        picks = db.selection_for_run(run_id)
        if not picks:
            return
        if pick is not None:
            if not 1 <= pick <= len(picks):
                raise ValueError(f"--site {pick}: this run has picks 1-{len(picks)}")
            product = picks[pick - 1]
        else:
            product = _ask_pick(picks, "Set up a store page for one of these?")
        if product:
            _build_and_report(cfg, db, product)


def cmd_site(cfg: dict, args: argparse.Namespace):
    with _db(cfg) as db:
        if args.product_id:
            product = db.get_product(args.product_id)
            if not product:
                raise ValueError(f"No product {args.product_id!r} in the database")
        else:
            picks = _latest_picks(db)
            if not picks:
                raise ValueError("No picks yet. Run `python3 -m dropship run` first.")
            if args.pick is None:
                if not _interactive():
                    raise ValueError(f"Say which pick, e.g. `python3 -m dropship site 1` (1-{len(picks)})")
                print("Latest picks:")
                for p in picks:
                    print(f"  {p['rank']}. {p['title'][:90]}")
                product = _ask_pick(picks, "Which one gets a store page?")
                if not product:
                    return
            elif 1 <= args.pick <= len(picks):
                product = picks[args.pick - 1]
            else:
                raise ValueError(f"Pick {args.pick} doesn't exist: the latest run has picks 1-{len(picks)}")
        _build_and_report(cfg, db, product, price=args.price, buy_url=args.buy_url, rewrite=args.rewrite,
                          template=args.template, open_page=not args.no_open)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cfg = load_config(args.config)
    try:
        if args.command == "run":
            _apply(cfg, args, SERVER_FILTER_ARGS, SCRAPE_ARGS, SELECT_ARGS)
            if args.any_trend_scrape is False:  # --include-non-trending applies to both steps
                cfg["select_products"]["require_trending"] = False
            steps = [s.strip() for s in args.steps.split(",")] if args.steps else None
            _site_after_picks(cfg, run_pipeline(cfg, steps) or {}, args.site)
        elif args.command == "scrape-alibaba":
            _apply(cfg, args, SERVER_FILTER_ARGS, SCRAPE_ARGS)
            run_pipeline(cfg, ["scrape_alibaba"])
        elif args.command == "select":
            _apply(cfg, args, SELECT_ARGS)
            _site_after_picks(cfg, run_pipeline(cfg, ["select_products"]) or {}, args.site)
        elif args.command == "site":
            cmd_site(cfg, args)
        elif args.command == "filters":
            _apply(cfg, args, SERVER_FILTER_ARGS)
            cmd_filters(cfg)
        elif args.command == "categories":
            cmd_categories(cfg, args.parent)
    except BlockedError as e:
        print(f"\nBlocked: {e}", file=sys.stderr)
        return 2
    except (AlibabaError, urllib.error.URLError, ValueError) as e:
        print(f"\nError: {e}", file=sys.stderr)
        return 1
    return 0
