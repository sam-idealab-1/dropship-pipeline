"""Offline tests for step 1. Run from the project folder: python3 -m unittest discover -s tests"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dropship.config import load_config  # noqa: E402
from dropship.net import BlockedError  # noqa: E402
from dropship.sources.alibaba import (  # noqa: E402
    PRODUCT_FIELDS, AlibabaClient, AlibabaError, LocalFilters, SearchFilters, SearchPage, parse_money, parse_offer,
)
from dropship.storage import Storage  # noqa: E402

FIXTURE = json.loads((ROOT / "tests" / "fixtures" / "alibaba_search.json").read_text())
OFFERS = {o["productId"]: o for o in FIXTURE["data"]["offerList"]}


class ParseTests(unittest.TestCase):
    def test_discounted_price_range(self):
        p = parse_offer(OFFERS["1601729657282"])
        self.assertEqual(set(p), set(PRODUCT_FIELDS))
        self.assertEqual(p["price"], "$9.54 - $10.12")
        self.assertEqual(p["original_price"], "$19.08 - $20.25")
        self.assertEqual(p["cost_from"], 9.54)
        self.assertEqual(p["suggested_retail"], 39.22)
        self.assertEqual(p["profit_margin_pct"], 110.6)
        self.assertTrue(p["free_shipping"])
        self.assertTrue(p["ships_in_48h"])
        self.assertEqual(p["url"], "https://www.alibaba.com/product-detail/Grain-storage-container-rotary-separator-sealed_1601729657282.html")
        self.assertFalse(p["image"].endswith("_220x220.jpg"))
        self.assertIsNone(p["rating"])

    def test_plain_price_with_supplier_and_rating(self):
        p = parse_offer(OFFERS["1601692165287"])
        self.assertEqual(p["price"], "$2.92 - $3.36")
        self.assertEqual(p["original_price"], "")
        self.assertEqual(p["cost_from"], 2.92)
        self.assertEqual(p["supplier_country"], "US")
        self.assertEqual(p["rating"], 5.0)

    def test_parse_money(self):
        self.assertEqual(parse_money("$1,234.50 - $2,000"), 1234.5)
        self.assertEqual(parse_money("$56"), 56.0)
        self.assertIsNone(parse_money(""))
        self.assertIsNone(parse_money(None))


class FilterTests(unittest.TestCase):
    def test_to_body(self):
        f = SearchFilters(keyword="hoodie", category_id=3, ship_from="us", price_min=5, price_max=19.99,
                          margin_min=50, trending_only=True, tiktok_us_ready_only=True)
        self.assertEqual(f.to_body(), {
            "keyword": "hoodie", "categoryId": "3", "shipFrom": "US", "priceFrom": "5", "priceTo": "19.99",
            "marginFrom": "50", "isHot": "Y", "isTikTokUs": "Y",
        })
        self.assertEqual(SearchFilters().to_body(), {})

    def test_from_config_ignores_unrelated_and_empty(self):
        f = SearchFilters.from_config({"keyword": "", "ship_from": "US", "max_products": 5})
        self.assertEqual(f.active(), {"ship_from": "US"})

    def test_local_filters(self):
        p = parse_offer(OFFERS["1601692165287"])
        self.assertTrue(LocalFilters(free_shipping_only=True, ship_in_48h_only=True, min_rating=4.5).accepts(p))
        self.assertFalse(LocalFilters(min_rating=4.5).accepts({**p, "rating": None}))
        self.assertFalse(LocalFilters(free_shipping_only=True).accepts({**p, "free_shipping": False}))


class FakeSearchClient(AlibabaClient):
    """Serves fixture offers as pages without touching the network."""

    def __init__(self, pages):
        super().__init__(http=object())
        self.pages = pages
        self.calls = 0

    def search(self, page, size, filters=None):
        self.calls += 1
        offers = self.pages[page - 1] if page <= len(self.pages) else []
        return SearchPage(page=page, offers=offers, total=100, page_count=len(self.pages))


class IterTests(unittest.TestCase):
    def test_stops_at_max_products_and_dedupes(self):
        offers = list(OFFERS.values())
        client = FakeSearchClient([offers, offers, offers])
        got = list(client.iter_products(max_products=3, delay=0))
        self.assertEqual([p["product_id"] for p in got], [o["productId"] for o in offers])
        self.assertEqual(client.calls, 1)

    def test_stops_at_end_of_results(self):
        client = FakeSearchClient([list(OFFERS.values())[:2]])
        got = list(client.iter_products(max_products=50, delay=0))
        self.assertEqual(len(got), 2)
        self.assertEqual(client.calls, 1)

    def test_local_filter_skips_without_counting(self):
        client = FakeSearchClient([list(OFFERS.values())])
        got = list(client.iter_products(max_products=50, delay=0, local=LocalFilters(min_rating=4.0)))
        self.assertEqual({p["product_id"] for p in got}, {"1601692165287", "1601627199669"})


class FakeHttp:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def request_json(self, method, url, body=None, headers=None):
        self.requests.append((method, url.rsplit("/ecology/", 1)[-1], headers))
        return self.responses.pop(0)


class ClientErrorTests(unittest.TestCase):
    def test_refreshes_token_once_on_403_code(self):
        http = FakeHttp([{"token": "t1"}, {"code": "403"}, {"token": "t2"}, FIXTURE])
        page = AlibabaClient(http=http).search(1, 20)
        self.assertEqual(len(page.offers), len(OFFERS))
        self.assertEqual(http.requests[-1][2]["X-XSRF-TOKEN"], "t2")

    def test_gives_up_after_second_403(self):
        http = FakeHttp([{"token": "t1"}, {"code": "403"}, {"token": "t2"}, {"code": "403"}])
        with self.assertRaises(AlibabaError):
            AlibabaClient(http=http).search(1, 20)

    def test_verification_response_raises_blocked(self):
        http = FakeHttp([{"token": "t1"}, {"code": "500", "url": "https://x/_____tmd_____/punish?x5secdata=1"}])
        with self.assertRaises(BlockedError):
            AlibabaClient(http=http).search(1, 20)


class StorageTests(unittest.TestCase):
    def test_upsert_keeps_first_seen_and_records_history(self):
        with tempfile.TemporaryDirectory() as tmp, Storage(Path(tmp) / "t.db") as db:
            p = {**parse_offer(OFFERS["1601729657282"]), "position": 1}
            r1 = db.start_run("scrape_alibaba")
            db.save_alibaba_products(r1, [p], seen_at="2026-01-01T00:00:00Z")
            r2 = db.start_run("scrape_alibaba")
            db.save_alibaba_products(r2, [{**p, "cost_from": 8.0, "price": "$8.00"}], seen_at="2026-02-01T00:00:00Z")
            row = db.conn.execute("SELECT * FROM alibaba_products").fetchone()
            self.assertEqual(row["first_seen_at"], "2026-01-01T00:00:00Z")
            self.assertEqual(row["last_seen_at"], "2026-02-01T00:00:00Z")
            self.assertEqual(row["cost_from"], 8.0)
            self.assertEqual([h["cost_from"] for h in db.alibaba_price_history(p["product_id"])], [9.54, 8.0])
            got = db.alibaba_products_for_run(r1)
            self.assertEqual(len(got), 1)
            self.assertIs(got[0]["free_shipping"], True)


class ConfigTests(unittest.TestCase):
    def test_defaults_and_relative_data_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "c.toml"
            cfg_file.write_text('[alibaba]\nmax_products = 7\nkeyword = "lamp"\n')
            cfg = load_config(cfg_file)
            self.assertEqual(cfg["alibaba"]["max_products"], 7)
            self.assertEqual(cfg["alibaba"]["page_size"], 50)
            self.assertEqual(cfg["pipeline"]["data_dir"], str(Path(tmp).resolve() / "data"))


if __name__ == "__main__":
    unittest.main()
