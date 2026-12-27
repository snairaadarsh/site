"""Offline tests: extraction, search, click paths, tool handling. Run: python -m unittest"""
import json
import unittest
from unittest import mock

import crawler
from agent import Assistant
from search import SearchIndex, tokenize

HOME = """<html><head><title>Help Center</title></head><body>
<header><nav aria-label="Main"><a href="/">Home</a><a href="/returns">Returns</a></nav></header>
<main><h1>Welcome</h1><p>Find answers fast.</p></main><footer>Call 555-0100</footer></body></html>"""
RETURNS = """<html><head><title>Returns</title></head><body><main><h1>Returns</h1>
<p>Items can be returned within <b>30 days</b>.</p>
<h2>Fees</h2><table><tr><th>Item</th><th>Fee</th></tr><tr><td>Laptop</td><td>15%</td></tr></table>
<form action="/lookup"><h2>Find order</h2><label for="o">Order number</label><input id="o" name="order" required><button>Look up</button></form>
</main></body></html>"""


def site():
    pages = {u: crawler.extract(h, u) for u, h in [("https://shop.test/", HOME), ("https://shop.test/returns", RETURNS)]}
    return {"start_url": "https://shop.test/", "origins": ["https://shop.test"], "pages": pages, "crawled_at": "now"}


class Extraction(unittest.TestCase):
    def test_page_model(self):
        p = crawler.extract(RETURNS, "https://shop.test/returns")
        fees = next(s for s in p["sections"] if s["heading"] == "Fees")
        self.assertIn("Laptop | 15%", fees["text"])
        self.assertEqual(p["forms"][0]["name"], "Find order")
        self.assertEqual(p["forms"][0]["fields"][0], {"label": "Order number", "type": "input", "required": True})

    def test_navigation_and_regions(self):
        p = crawler.extract(HOME, "https://shop.test/")
        self.assertEqual([l["text"] for l in p["navigation"][0]["links"]], ["Home", "Returns"])
        self.assertEqual(p["links"][1]["region"], "Main")
        self.assertTrue(any(s["heading"] == "Site footer" for s in p["sections"]))

    def test_private_addresses_blocked(self):
        with self.assertRaises(crawler.CrawlError):
            crawler.check_public("http://127.0.0.1/", allow_private=False)
        crawler.check_public("http://127.0.0.1/", allow_private=True)


class Search(unittest.TestCase):
    def test_bm25(self):
        self.assertEqual(tokenize("Returning returns returned"), ["return"] * 3)
        top = SearchIndex(list(site()["pages"].values())).search("laptop return fee")[0]
        self.assertEqual(top["heading"], "Returns › Fees")

    def test_click_path(self):
        path = crawler.click_path(site(), "/returns")
        self.assertEqual([(s["click"], s["where"]) for s in path], [("Returns", "Main")])


class Tools(unittest.TestCase):
    def setUp(self):
        self.a = Assistant(site(), base_url="http://x", api_key="k", model="m")

    def test_read_page_refuses_other_sites(self):
        from agent import Turn
        self.assertIn("not part of this website", self.a.run_tool("read_page", {"url": "https://evil.test/"}, Turn()))

    def test_loop_with_stubbed_model(self):
        def reply(content=None, calls=None):
            msg = mock.Mock(content=content, tool_calls=calls)
            return mock.Mock(choices=[mock.Mock(message=msg)])
        call = mock.Mock(id="c1")
        call.function.name, call.function.arguments = "search_site", json.dumps({"query": "laptop fee"})
        bad = mock.Mock(id="c2")
        bad.function.name, bad.function.arguments = "show_guide", "{not json"
        self.a.client = mock.Mock()
        self.a.client.chat.completions.create.side_effect = [reply(calls=[call, bad]), reply(content="Laptops: 15% fee. [Returns](https://shop.test/returns)")]
        turn, history = self.a.answer([], "laptop return fee?")
        self.assertIn("15%", turn.text)
        self.assertEqual([m["role"] for m in history], ["user", "assistant", "tool", "tool", "assistant"])
        self.assertIn("Laptop | 15%", history[2]["content"])
        self.assertIn("invalid arguments", history[3]["content"])


if __name__ == "__main__":
    unittest.main()
