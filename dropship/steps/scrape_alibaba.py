"""Step 1: scrape Alibaba's dropshipping catalog into the database and a CSV/JSON export."""
from __future__ import annotations

from datetime import datetime

from ..net import BlockedError
from ..sources.alibaba import PRODUCT_FIELDS, AlibabaClient, LocalFilters, SearchFilters
from ..storage import write_csv, write_json

NAME = "scrape_alibaba"


def run(ctx) -> dict:
    """Returns {"run_id", "count", "product_ids", "csv", "json"} for later steps.

    Later steps can load the full rows with ctx.db.alibaba_products_for_run(run_id).
    """
    cfg = ctx.config["alibaba"]
    filters = SearchFilters.from_config(cfg)
    local = LocalFilters.from_config(cfg)
    client = AlibabaClient(currency=cfg["currency"], language=cfg["language"])
    max_products = int(cfg["max_products"])

    params = {"filters": filters.active(), "local_filters": local.active(), "max_products": max_products}
    print(f"  Alibaba filters: {filters.active() or 'none'}" + (f" | local filters: {local.active()}" if local.active() else ""))
    print(f"  Fetching up to {max_products} products, {cfg['page_size']} per request...")

    run_id = ctx.db.start_run(NAME, params)
    products: list[dict] = []

    def progress(page, new, kept):
        reported = f" (API reports about {page.total:,} matches)" if page.page == 1 and page.total else ""
        print(f"  page {page.page}: {len(page.offers)} products, {new} new, {kept} kept{reported}")

    try:
        for product in client.iter_products(
            filters,
            max_products=max_products,
            page_size=int(cfg["page_size"]),
            max_pages=int(cfg["max_pages"]),
            delay=float(cfg["delay_seconds"]),
            local=local,
            on_page=progress,
        ):
            product["position"] = len(products) + 1
            products.append(product)
    except Exception as e:
        # Keep whatever was fetched before the failure, then stop the pipeline.
        if products:
            ctx.db.save_alibaba_products(run_id, products)
        ctx.db.finish_run(run_id, "blocked" if isinstance(e, BlockedError) else "failed", len(products), str(e))
        raise

    ctx.db.save_alibaba_products(run_id, products)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    csv_path = ctx.data_dir / "exports" / f"alibaba_{stamp}.csv"
    json_path = csv_path.with_suffix(".json")
    write_csv(csv_path, products, ["position"] + PRODUCT_FIELDS)
    write_json(json_path, products)
    ctx.db.finish_run(run_id, "ok", len(products))

    if not products:
        print("  No products matched. Try loosening the filters.")
        if filters.margin_min is not None or filters.margin_max is not None:
            print("  Note: margin filters only match products that have Alibaba's margin estimate, and many"
                  " products (most US-warehouse ones, for example) have none.")
    print(f"  Saved {len(products)} products (run #{run_id}) to the database and {csv_path.name} / {json_path.name}")
    return {
        "run_id": run_id,
        "count": len(products),
        "product_ids": [p["product_id"] for p in products],
        "csv": str(csv_path),
        "json": str(json_path),
    }
