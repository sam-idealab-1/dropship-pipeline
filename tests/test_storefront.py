"""Offline tests for store pages: the page text, the HTML, building the folder, and the `site` command."""
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dropship import cli  # noqa: E402
from dropship.sources.alibaba import PRODUCT_FIELDS  # noqa: E402
from dropship.storage import Storage  # noqa: E402
from dropship.storefront import copywriting, page  # noqa: E402
from dropship.storefront.build import build_site, image_extension, retail_price, slugify  # noqa: E402


def product(pid="p1", title="61 Key Digital Piano Keyboard with 200 Tones, 200 Rhythms, Dual Speakers and Stickers",
            cost=46.94, retail=118.19, **extra):
    p = {f: None for f in PRODUCT_FIELDS}
    p.update(product_id=pid, title=title, cost_from=cost, suggested_retail=retail, profit_margin_pct=150.0,
             currency="USD", free_shipping=True, ships_in_48h=True, is_trending=True, supplier_member_id=f"s-{pid}",
             url=f"https://www.alibaba.com/product-detail/x_{pid}.html", image=f"https://s.alicdn.com/kf/{pid}.jpg")
    p.update(extra)
    return p


CLAUDE_COPY = {
    "product_name": "61-Key Beginner Keyboard",
    "tagline": "Everything a new player needs to start making music.",
    "description": ["First paragraph.", "Second paragraph."],
    "features": ["200 tones", "200 rhythms", "Built-in dual speakers"],
    "seo_title": "61-Key Beginner Keyboard",
    "meta_description": "A 61-key keyboard with 200 tones and dual speakers.",
}


class FakeClaude:
    """Stands in for anthropic.Anthropic(): records the request, returns a canned response."""

    def __init__(self, text=json.dumps(CLAUDE_COPY), stop_reason="end_turn", error=None):
        self.calls = []
        self.text, self.stop_reason, self.error = text, stop_reason, error
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return SimpleNamespace(stop_reason=self.stop_reason, content=[SimpleNamespace(type="text", text=self.text)])


def fake_fetch(url, dest_dir):
    (dest_dir / "product.jpg").write_bytes(b"\xff\xd8 fake jpeg")
    return "product.jpg"


class CopyTests(unittest.TestCase):
    def test_template_splits_the_title_into_name_and_features(self):
        copy = copywriting.template_copy(product())
        self.assertEqual(copy["product_name"], "61 Key Digital Piano Keyboard")
        self.assertEqual(copy["features"], ["200 Tones", "200 Rhythms", "Dual Speakers", "Stickers"])
        self.assertIn("Shipping is free", " ".join(copy["description"]))

    def test_template_drops_wholesale_words(self):
        title = "1pc USA Local Stock Hot Sale Women Luxury Moissanite Stud Earrings With Gift Box"
        copy = copywriting.template_copy(product(title=title))
        self.assertEqual(copy["product_name"], "Moissanite Stud Earrings")
        self.assertNotIn("stock", copy["tagline"].lower())
        self.assertNotIn("1pc", copy["tagline"].lower())

    def test_claude_request_and_answer(self):
        fake = FakeClaude()
        copy, source, note = copywriting.write_copy(product(), 117.99, "claude", client=fake)
        self.assertEqual((source, note), ("claude", None))
        self.assertEqual(copy["product_name"], "61-Key Beginner Keyboard")
        sent = fake.calls[0]
        self.assertEqual(sent["model"], "claude-opus-5-5")
        self.assertEqual(sent["output_config"]["format"]["type"], "json_schema")
        self.assertEqual(sent["fallbacks"], "default")
        facts = sent["messages"][0]["content"]
        self.assertIn("Our price: $117.99", facts)
        self.assertNotIn("46.94", facts)  # the unit cost stays private

    def test_claude_problems_fall_back_to_the_template(self):
        for fake in (FakeClaude(stop_reason="refusal"), FakeClaude(text="not json"),
                     FakeClaude(text=json.dumps({"product_name": "Only a name"})),
                     FakeClaude(error=RuntimeError("Could not resolve authentication method"))):
            copy, source, note = copywriting.write_copy(product(), 117.99, "claude", client=fake)
            self.assertEqual(source, "template")
            self.assertTrue(note.startswith("Claude didn't write the text"), note)
            self.assertEqual(copy["product_name"], "61 Key Digital Piano Keyboard")

    def test_claude_text_is_trimmed_to_limits(self):
        long = {**CLAUDE_COPY, "product_name": "word " * 40, "features": ["x"] * 10}
        copy, _, _ = copywriting.write_copy(product(), 10, "claude", client=FakeClaude(text=json.dumps(long)))
        self.assertLessEqual(len(copy["product_name"]), 60)
        self.assertEqual(len(copy["features"]), 6)


class PageTests(unittest.TestCase):
    def render(self, **kw):
        args = dict(price=117.99, image="product.jpg", free_shipping=True, ships_in_48h=True)
        args.update(kw)
        return page.render(kw.pop("copy", CLAUDE_COPY), **{k: v for k, v in args.items() if k != "copy"})

    def test_buy_button_and_price(self):
        html = self.render(buy_url="https://buy.stripe.com/test_123")
        self.assertIn('href="https://buy.stripe.com/test_123"', html)
        self.assertIn("$117.99", html)
        self.assertIn("Free shipping", html)
        self.assertIn("Dispatched within 48 hours", html)
        self.assertNotIn("Coming soon", html)

    def test_no_link_means_coming_soon(self):
        html = self.render()
        self.assertIn("Coming soon", html)
        self.assertNotIn("<a class=\"buy\"", html)

    def test_only_web_links_are_allowed(self):
        self.assertIsNone(page.safe_url("javascript:alert(1)"))
        self.assertIsNone(page.safe_url('https://x.test/" onclick="x'))
        self.assertIn("Coming soon", self.render(buy_url="javascript:alert(1)"))

    def test_text_is_escaped(self):
        evil = {**CLAUDE_COPY, "product_name": "<script>alert(1)</script>", "features": ["<b>bold</b>"],
                "meta_description": "</script><script>alert(2)</script>"}
        html = self.render(copy=evil)
        self.assertNotIn("<script>alert", html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html)
        ld = html.split('<script type="application/ld+json">')[1].split("</script>")[0]
        self.assertEqual(json.loads(ld)["description"], "</script><script>alert(2)</script>")

    def test_bad_accent_color_is_ignored(self):
        self.assertIn(f"--accent: {page.DEFAULT_ACCENT}", self.render(accent="red;}body{display:none"))


class BuildTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        self.db = Storage(self.data / "pipeline.db")

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def build(self, p=None, **kw):
        kw.setdefault("client", FakeClaude())
        kw.setdefault("fetch_image", fake_fetch)
        return build_site(self.db, self.data, p or product(), **kw)

    def test_default_price_is_suggested_retail_as_99(self):
        self.assertEqual(retail_price(product(retail=118.19)), 117.99)
        self.assertEqual(retail_price(product(retail=30.0)), 29.99)
        self.assertEqual(retail_price(product(retail=None, cost=4.0)), 9.99)
        self.assertEqual(slugify("61-Key Beginner Keyboard!"), "61-key-beginner-keyboard")

    def test_builds_a_public_folder_and_private_notes(self):
        result = self.build()
        folder = result["dir"]
        self.assertEqual(folder.name, "p1-61-key-beginner-keyboard")
        self.assertTrue((folder / "public" / "index.html").exists())
        self.assertTrue((folder / "public" / "product.jpg").exists())
        self.assertEqual(sorted(p.name for p in (folder / "public").iterdir()), ["index.html", "product.jpg"])
        html = (folder / "public" / "index.html").read_text()
        self.assertNotIn("alibaba", html.lower())  # nothing on the page points back to the supplier
        self.assertNotIn("46.94", html)
        state = json.loads((folder / "site.json").read_text())
        self.assertEqual((state["price"], state["copy_source"], state["cost_from"]), (117.99, "claude", 46.94))
        self.assertEqual(self.db.conn.execute("SELECT step, status FROM runs").fetchall()[0][:], ("build_site", "ok"))

    def test_rebuild_keeps_text_price_and_photo(self):
        self.build(price=99.0)
        fake = FakeClaude()
        fetch = mock.Mock(side_effect=fake_fetch)
        again = self.build(client=fake, fetch_image=fetch, buy_url="https://buy.stripe.com/abc")
        self.assertEqual(fake.calls, [])        # text reused
        fetch.assert_not_called()               # photo reused
        self.assertEqual(again["price"], 99.0)  # earlier price kept
        self.assertIn('href="https://buy.stripe.com/abc"', again["index"].read_text())
        kept = self.build(client=FakeClaude())  # no --buy-url: the link stays
        self.assertEqual(kept["buy_url"], "https://buy.stripe.com/abc")
        cleared = self.build(buy_url="")
        self.assertIsNone(cleared["buy_url"])

    def test_rewrite_asks_again(self):
        self.build()
        fake = FakeClaude()
        self.build(client=fake, rewrite=True)
        self.assertEqual(len(fake.calls), 1)

    def test_bad_link_or_price_is_refused(self):
        with self.assertRaises(ValueError):
            self.build(buy_url="ftp://example.test/pay")
        with self.assertRaises(ValueError):
            self.build(price=0)

    def test_photo_download_failure_links_to_the_original(self):
        def broken(url, dest):
            raise OSError("timed out")
        result = self.build(fetch_image=broken)
        self.assertIn("Couldn't download the product photo", result["notes"][0])
        self.assertIn('src="https://s.alicdn.com/kf/p1.jpg"', result["index"].read_text())

    def test_photo_type_comes_from_its_bytes(self):
        self.assertEqual(image_extension(b"\xff\xd8\xff\xe0 jfif"), ".jpg")
        self.assertEqual(image_extension(b"\x89PNG\r\n\x1a\n..."), ".png")
        self.assertEqual(image_extension(b"RIFF\x00\x00\x00\x00WEBPVP8 "), ".webp")
        self.assertIsNone(image_extension(b"<html>verify you are human</html>"))

    def test_template_writer(self):
        fake = FakeClaude()
        result = self.build(client=fake, writer="template")
        self.assertEqual((result["copy_source"], fake.calls), ("template", []))


class SiteCommandTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.cfg_file = root / "c.toml"
        self.cfg_file.write_text('[site]\ncopywriter = "template"\n')
        with Storage(root / "data" / "pipeline.db") as db:
            scrape = db.start_run("scrape_alibaba")
            picks = [product("a"), product("b", title="Ceramic plant pot"), product("c", title="Yoga mat")]
            db.save_alibaba_products(scrape, picks)
            db.finish_run(scrape, "ok", 3)
            sel = db.start_run("select_products")
            db.save_selection(sel, scrape, [{**p, "rank": i} for i, p in enumerate(picks, 1)])
            db.finish_run(sel, "ok", 3)
        self.sites = root / "data" / "sites"

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *argv):
        out = io.StringIO()
        with redirect_stdout(out), mock.patch("dropship.storefront.build.download_image", fake_fetch), \
                mock.patch.object(cli.webbrowser, "open") as browser:
            code = cli.main(["--config", str(self.cfg_file), *argv])
        return code, out.getvalue(), browser

    def test_site_for_pick_two(self):
        code, out, browser = self.run_cli("site", "2")
        self.assertEqual(code, 0)
        folders = [p.name for p in self.sites.iterdir()]
        self.assertEqual(folders, ["b-ceramic-plant-pot"])
        self.assertIn('Store page for "Ceramic Plant Pot" is ready', out)
        self.assertIn("Coming soon", out)
        browser.assert_called_once()

    def test_buy_url_and_no_open(self):
        code, out, browser = self.run_cli("site", "--product-id", "c", "--buy-url", "https://pay.test/c", "--no-open")
        self.assertEqual(code, 0)
        browser.assert_not_called()
        html = (self.sites / "c-yoga-mat" / "public" / "index.html").read_text()
        self.assertIn('href="https://pay.test/c"', html)

    def test_bad_pick(self):
        with mock.patch("sys.stderr", io.StringIO()) as err:
            code, _, _ = self.run_cli("site", "7")
        self.assertEqual(code, 1)
        self.assertIn("picks 1-3", err.getvalue())

    def test_run_with_site_flag_builds_after_picking(self):
        with mock.patch.object(cli, "run_pipeline", return_value={"select_products": {"run_id": 2}}):
            code, out, _ = self.run_cli("run", "--site", "3")
        self.assertEqual(code, 0)
        self.assertTrue((self.sites / "c-yoga-mat" / "public" / "index.html").exists())


if __name__ == "__main__":
    unittest.main()
