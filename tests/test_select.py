"""Offline tests for step 2 (select_products) and the options that feed it."""
import io
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dropship import cli  # noqa: E402
from dropship.config import load_config  # noqa: E402
from dropship.pipeline import run_pipeline  # noqa: E402
from dropship.sources.alibaba import PRODUCT_FIELDS, SearchFilters  # noqa: E402
from dropship.steps.select_products import select  # noqa: E402
from dropship.storage import Storage  # noqa: E402


def product(pid, margin, cost, retail, title, supplier, trending=True, fast=False, rating=None, free=True):
    p = {f: None for f in PRODUCT_FIELDS}
    p.update(product_id=pid, title=title, price=f"${cost}", cost_from=cost, suggested_retail=retail,
             profit_margin_pct=margin, is_trending=trending, free_shipping=free, ships_in_48h=fast,
             rating=rating, supplier_member_id=supplier, tiktok_us_ready=False, local_warehouse=False,
             currency="USD", url=f"https://example.test/{pid}")
    return p


PRODUCTS = [
    product("a", 300, 10, 40, "Wireless earbuds bluetooth headset", "s1", fast=True, rating=5.0),
    product("b", 250, 8, 30, "Ceramic plant pot planter", "s2"),
    product("c", 200, 20, 45, "Yoga mat non slip exercise", "s3", fast=True),
    product("d", 280, 12, 35, "Stainless water bottle", "s4", trending=False),       # not trending
    product("e", None, 5, 30, "Phone stand holder", "s6"),                           # no margin estimate
    product("f", 400, 60, 200, "Electric guitar body", "s7"),                        # cost above $50
    product("g", 350, 2, 8, "Hair clip claw", "s8"),                                 # only $6/unit
    product("h", 150, 15, 12, "Car seat cushion", "s9"),                             # retail below cost
    product("i", 320, 9, 39, "Silicone baking mat", "s10", free=False),              # no free shipping
    product("j", 260, 11, 33, "LED desk lamp", "s1"),                                # same supplier as "a"
    product("k", 240, 10, 34, "Wireless earbuds bluetooth headset pro", "s5"),       # near-duplicate of "a"
]
RELAXED = {"top_n": 10, "max_cost": 0, "min_profit_per_unit": 0, "require_free_shipping": False,
           "one_per_supplier": False}


def ids(picks):
    return [p["product_id"] for p in picks]


class StarterTests(unittest.TestCase):
    def test_default_picks_three_that_pass_every_rule(self):
        picks = select(PRODUCTS)
        # a scores 93 (top margin and $, 48h, rated 5), c 50.5 (48h), j 39 and k 35.5 are skipped for
        # sharing a's supplier / looking like a, so b (32) takes third place.
        self.assertEqual(ids(picks), ["a", "c", "b"])
        self.assertEqual([p["rank"] for p in picks], [1, 2, 3])
        self.assertEqual([p["score"] for p in picks], [93.0, 50.5, 32.0])
        self.assertEqual(picks[0]["profit_per_unit"], 30.0)
        self.assertIn("ships in 48h", picks[0]["why"])
        self.assertFalse(any(p["repeat"] for p in picks))

    def test_same_supplier_allowed_when_turned_off(self):
        self.assertEqual(ids(select(PRODUCTS, {"one_per_supplier": False})), ["a", "c", "j"])

    def test_fast_dispatch_breaks_a_tie(self):
        twins = [product("slow", 200, 10, 30, "Garden hose nozzle", "x1"),
                 product("fast", 200, 10, 30, "Kitchen timer digital", "x2", fast=True)]
        self.assertEqual(ids(select(twins, {"top_n": 2})), ["fast", "slow"])

    def test_skips_recent_picks(self):
        picks = select(PRODUCTS, recent_ids={"a"})
        self.assertNotIn("a", ids(picks))
        self.assertEqual(ids(picks), ["c", "j", "k"])  # with "a" out, j and k are no longer blocked

    def test_brand_names_are_excluded_as_whole_words(self):
        items = [product("n", 300, 10, 40, "Drop Shipping for N64 Video Game Cartridge", "y1"),
                 product("leg", 250, 10, 40, "High waist yoga leggings", "y2"),        # "lego" must not match
                 product("nike", 240, 10, 40, "NIKE style running shoes", "y3"),
                 product("ok", 200, 10, 40, "Bamboo cutting board", "y4")]
        self.assertEqual(ids(select(items, {"top_n": 5})), ["leg", "ok"])
        self.assertEqual(ids(select(items, {"top_n": 5, "extra_exclude_keywords": ["bamboo"]})), ["leg"])
        self.assertEqual(len(select(items, {"top_n": 5, "exclude_keywords": []})), 4)

    def test_fills_with_repeats_when_not_enough_new(self):
        picks = select(PRODUCTS, recent_ids={"a", "c", "j", "k"})
        self.assertEqual(ids(picks), ["b", "a", "c"])
        self.assertEqual([p["repeat"] for p in picks], [False, True, True])
        self.assertIn("also picked recently", picks[1]["why"])


class OtherRankingTests(unittest.TestCase):
    def test_margin(self):
        # d (not trending), e (no margin), h (retail below cost) are always out; k looks like a.
        self.assertEqual(ids(select(PRODUCTS, {**RELAXED, "rank_by": "margin"})), ["f", "g", "i", "a", "j", "b", "c"])

    def test_profit_per_unit(self):
        self.assertEqual(ids(select(PRODUCTS, {**RELAXED, "rank_by": "profit_per_unit"})), ["f", "i", "a", "c", "j", "b", "g"])

    def test_balanced_scores_are_percentiles(self):
        picks = select(PRODUCTS, {**RELAXED, "rank_by": "balanced"})
        self.assertTrue(all(0 <= p["score"] <= 100 for p in picks))
        self.assertEqual(picks[0]["product_id"], "f")

    def test_include_non_trending(self):
        self.assertIn("d", ids(select(PRODUCTS, {**RELAXED, "require_trending": False})))

    def test_bad_rank_by(self):
        with self.assertRaises(ValueError):
            select(PRODUCTS, {"rank_by": "vibes"})


class StepRunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg_file = Path(self.tmp.name) / "c.toml"
        self.cfg_file.write_text("")
        self.db_path = Path(self.tmp.name) / "data" / "pipeline.db"

    def tearDown(self):
        self.tmp.cleanup()

    def scrape(self):
        with Storage(self.db_path) as db:
            run_id = db.start_run("scrape_alibaba")
            db.save_alibaba_products(run_id, [{**p, "position": i} for i, p in enumerate(PRODUCTS, 1)])
            db.finish_run(run_id, "ok", len(PRODUCTS))
        return run_id

    def select_step(self, **overrides):
        cfg = load_config(self.cfg_file)
        cfg["select_products"].update(overrides)
        with redirect_stdout(io.StringIO()):
            return run_pipeline(cfg, ["select_products"])["select_products"]

    def test_each_run_brings_new_picks(self):
        scrape_id = self.scrape()
        first = self.select_step()
        self.assertEqual(first["source_run_id"], scrape_id)
        self.assertEqual(first["product_ids"], ["a", "c", "b"])
        self.assertTrue(Path(first["csv"]).exists())

        second = self.select_step()  # a, b, c were just picked
        self.assertEqual(second["product_ids"], ["j", "k", "c"])  # only 2 new pass; c fills (a shares j's supplier)
        with Storage(self.db_path) as db:
            shortlist = db.selection_for_run(second["run_id"])
        self.assertEqual([p["product_id"] for p in shortlist], ["j", "k", "c"])
        self.assertIn("also picked recently", shortlist[2]["why"])

        again = self.select_step(avoid_repeats_days=0)
        self.assertEqual(again["product_ids"], ["a", "c", "b"])

    def test_select_without_scrape_explains(self):
        with self.assertRaises(SystemExit) as cm:
            self.select_step()
        self.assertIn("Run step 1 first", str(cm.exception))


class OptionTests(unittest.TestCase):
    def test_section_maps_to_scene(self):
        self.assertEqual(SearchFilters(section="high_profit", trending_only=True).to_body(),
                         {"scene": "high_profit", "isHot": "Y"})
        with self.assertRaises(ValueError):
            SearchFilters(section="nope").to_body()

    def run_cli(self, *argv):
        seen = {}
        with mock.patch.object(cli, "run_pipeline", lambda cfg, steps: seen.update(cfg=cfg, steps=steps)):
            cli.main(list(argv))
        return seen

    def test_run_flags(self):
        seen = self.run_cli("run", "--include-non-trending", "--top", "5", "--section", "market_trending",
                            "--max-cost", "30", "--allow-repeats")
        sel = seen["cfg"]["select_products"]
        self.assertFalse(seen["cfg"]["alibaba"]["trending_only"])
        self.assertFalse(sel["require_trending"])
        self.assertEqual((sel["top_n"], sel["max_cost"], sel["avoid_repeats_days"]), (5, 30.0, 0))
        self.assertEqual(seen["cfg"]["alibaba"]["section"], "market_trending")

    def test_default_config_picks_three_profitable_trending(self):
        cfg = load_config()
        self.assertEqual(cfg["alibaba"]["section"], "high_profit")
        self.assertTrue(cfg["alibaba"]["trending_only"])
        self.assertEqual(cfg["pipeline"]["steps"], ["scrape_alibaba", "select_products"])
        self.assertEqual((cfg["select_products"]["top_n"], cfg["select_products"]["rank_by"]), (3, "starter"))


if __name__ == "__main__":
    unittest.main()
