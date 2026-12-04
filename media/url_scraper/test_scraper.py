#!/usr/bin/env python3
"""Offline unit + local mock-server E2E test suite for url_scraper.py (v6.0.0).

Run with:
    python3 -B -m unittest -v test_scraper.py

No external network access is required: every HTTP-touching test runs against a
threaded mock server bound to 127.0.0.1 on an ephemeral port. The suite covers:

  * Isolated unit tests for every public helper, class, and integrator.
  * E2E tests for --index (TreeWalker, auto-expand cursor, Goonbox-style API with
    DOM fallback, soft-404 classification, resume/idempotency), --brute (padded and
    unpadded fallback), and --scrape (hub extraction, /img/<id> API resolution).
  * CLI smoke tests (--emit-wordlist, --benchmark-workload) via subprocess.
  * v6.0.0 wiring regressions: _resolve_goonbox_image reachability, delegate_atscan_brute
    fallback, _log_event journaling, --menu CLI-flag merging.
"""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs

sys.path.insert(0, str(Path(__file__).resolve().parent))

import url_scraper as us  # noqa: E402

TOOL_FILE = Path(__file__).resolve().parent / "url_scraper.py"


# --------------------------------------------------------------------------- #
# Mock self-hosted site (gallery/album + Goonbox-style API + brute assets)     #
# --------------------------------------------------------------------------- #
class MockSelfHostHandler(BaseHTTPRequestHandler):
    """Simulates a self-hosted gallery site with /a/<slug> albums, a JSON album
    API, /img/<id> viewer pages, and numbered brute-force assets."""

    def log_message(self, *args):  # silence request logging
        pass

    @property
    def origin(self) -> str:
        return f"http://{self.headers.get('Host', '127.0.0.1')}"

    def _send(self, status: int, body, ctype: str = "text/html; charset=utf-8"):
        payload = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _html(self, title: str, body: str, status: int = 200):
        self._send(status, f"<html><head><title>{title}</title></head><body>{body}</body></html>")

    def _json(self, obj, status: int = 200):
        self._send(status, json.dumps(obj), ctype="application/json")

    def do_GET(self):
        path, _, query = self.path.partition("?")
        params = parse_qs(query)
        page = params.get("page", ["1"])[0]
        origin = self.origin

        if path == "/":
            self._html(
                "SelfHost Hub",
                '<a href="/a/alpha1">alpha1</a> <a href="/a/beta2">beta2</a> '
                '<a href="/a/apiok">apiok</a> <a href="/img/i1">viewer</a> '
                '<img src="/static/hub_banner.jpg">',
            )
            return

        m = re.match(r"^/api/albums/([^/]+)/images$", path)
        if m:
            slug = m.group(1)
            if slug == "apiok":
                if page == "1":
                    self._json({
                        "album": {"title": "API Album"},
                        "images": [
                            {"id": "i1", "original_url": f"{origin}/img/i1/full.jpg",
                             "thumb_url": f"{origin}/thumb/i1.jpg"},
                            {"id": "i2", "original_url": f"{origin}/img/i2/full.jpg",
                             "thumb_url": f"{origin}/thumb/i2.jpg"},
                        ],
                        "pagination": {"last_page": 2},
                    })
                else:
                    self._json({
                        "images": [{"id": "i3", "original_url": f"{origin}/img/i3/full.jpg"}],
                        "pagination": {"last_page": 2},
                    })
                return
            if slug == "gone1":
                self._json({"error": "not found"}, status=404)
                return
            # Non-JSON 200 forces the DOM fallback path for every other slug.
            self._send(200, "<html><body>this is not json</body></html>")
            return

        m = re.match(r"^/api/images/([^/]+)$", path)
        if m:
            if m.group(1) == "i1":
                self._json({"original_url": f"{origin}/img/i1/full.jpg"})
            else:
                self._json({"error": "not found"}, status=404)
            return

        m = re.match(r"^/a/([^/]+)$", path)
        if m:
            slug = m.group(1)
            if slug == "alpha1" and page == "1":
                self._html(
                    "Alpha One",
                    '<a href="/a/alpha2">next album</a>'
                    '<img src="/static/a1_p1.jpg"><img src="/static/a1_p2.jpg">'
                    '<a rel="next" href="/a/alpha1?page=2">page 2</a>',
                )
            elif slug == "alpha1" and page == "2":
                self._html("Alpha One", '<img src="/static/a1_p3.jpg">')
            elif slug == "alpha2":
                self._html(
                    "Alpha Two",
                    '<img src="/static/a2_p1.jpg"><a href="/show/a2_1.jpg">viewer</a>',
                )
            elif slug == "beta2":
                self._html(
                    "Beta Two",
                    '<img src="/static/b2_p1.jpg"><img src="/static/b2_p2.jpg">',
                )
            elif slug == "apiok":
                self._html("API Album", '<img src="/static/never_reached.jpg">')
            elif slug == "soft1":
                self._html("Album Not Found", "<p>Album Not Found</p>")
            elif slug == "empty1":
                self._html("Empty Album", "<p>nothing here</p>")
            elif slug == "vanish1":
                self._html("Vanished", "<p>this album vanished</p>")
            else:
                self._html("404", "<p>gone</p>", status=404)
            return

        if path == "/img/i1":
            self._html("Viewer i1", '<img src="/static/i1_page.jpg">')
            return
        if path == "/img/i2":
            self._html("Viewer i2", '<img src="/static/i2_page.jpg">')
            return

        if re.fullmatch(r"/files/pic00[3-5]\.jpg", path):
            self._send(200, b"", ctype="image/jpeg")
            return
        if path == "/raw/img_7.jpg":
            self._send(200, b"", ctype="image/jpeg")
            return
        if path.startswith("/static/") and path.endswith(".jpg"):
            self._send(200, b"", ctype="image/jpeg")
            return

        self._html("404", "<p>not found</p>", status=404)

    def do_HEAD(self):
        self.do_GET()


class _MockServerMixin:
    """Starts/stops the threaded mock site for a TestCase class."""

    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), MockSelfHostHandler)
        cls.port = cls.httpd.server_address[1]
        cls.origin = f"http://127.0.0.1:{cls.port}"
        cls.server_thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.server_thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()


# --------------------------------------------------------------------------- #
# Isolated unit tests                                                          #
# --------------------------------------------------------------------------- #
class AlphabetAndIdentifierTests(unittest.TestCase):
    def test_resolve_alphabet_presets(self):
        self.assertEqual(len(us.resolve_alphabet("base62")), 62)
        self.assertEqual(len(us.resolve_alphabet("base64url")), 64)
        self.assertEqual(len(us.resolve_alphabet("base36-lower")), 36)
        self.assertEqual(us.resolve_alphabet("base58"), us.ALPHABETS["base58"])
        self.assertEqual(len(us.resolve_alphabet("hex")), 16)
        self.assertEqual(len(us.resolve_alphabet("digits")), 10)

    def test_resolve_alphabet_custom_and_dedupe(self):
        self.assertEqual(us.resolve_alphabet("aabbc"), "abc")
        with self.assertRaises(ValueError):
            us.resolve_alphabet("a")

    def test_auto_resolve_alphabet_for_seed(self):
        self.assertEqual(us.auto_resolve_alphabet_for_seed("a-b", "base62"), "base64url")
        self.assertEqual(us.auto_resolve_alphabet_for_seed("abx", "base62"), "base62")
        self.assertEqual(us.auto_resolve_alphabet_for_seed("a_b", "hex"), "hex")

    def test_encode_decode_roundtrip(self):
        alphabet = us.resolve_alphabet("base62")
        for value in (0, 1, 61, 62, 3844, 318_940_125, 9_223_372_036_854_775_807):
            token = us.encode_id(value, alphabet)
            self.assertEqual(us.decode_id(token, alphabet), value)
        self.assertEqual(us.encode_id(7, "0123456789", width=3), "007")
        with self.assertRaises(ValueError):
            us.decode_id("", alphabet)
        with self.assertRaises(ValueError):
            us.decode_id("!!", alphabet)
        with self.assertRaises(ValueError):
            us.encode_id(-1, alphabet)

    def test_classify_identifier_keyspace(self):
        low = us.classify_identifier_keyspace("alpha1", "base62")
        self.assertFalse(low["is_high_entropy"])
        self.assertEqual(low["recommended_strategy"], "sequential_or_auto_expand")
        high = us.classify_identifier_keyspace("d3DNEwfG68R", "base62")
        self.assertTrue(high["is_high_entropy"])
        self.assertGreater(high["bits"], 48)
        self.assertEqual(high["recommended_strategy"], "discover_and_walk")

    def test_generate_random_identifiers(self):
        ids = us.generate_random_identifiers(50, 6, "base62", skip_ids={"already"})
        self.assertEqual(len(ids), 50)
        self.assertEqual(len(set(ids)), 50)
        self.assertNotIn("already", ids)
        self.assertTrue(all(len(t) == 6 for t in ids))
        self.assertEqual(us.generate_random_identifiers(0, 6), [])
        self.assertEqual(us.generate_random_identifiers(5, 0), [])

    def test_expand_id_pattern(self):
        self.assertEqual(
            us.expand_id_pattern("Lps[J-K][7-9]"),
            ["LpsJ7", "LpsJ8", "LpsJ9", "LpsK7", "LpsK8", "LpsK9"],
        )
        self.assertEqual(us.expand_id_pattern("ab[1,3]"), ["ab1", "ab3"])
        self.assertEqual(us.expand_id_pattern("x[9-7]"), ["x7", "x8", "x9"])
        self.assertEqual(us.expand_id_pattern(""), [])
        with self.assertRaises(ValueError):
            us.expand_id_pattern("a[]b")
        with self.assertRaises(ValueError):
            us.expand_id_pattern("a[0-9]" * 5, max_ids=100)

    def test_generate_identifier_sequence(self):
        seq = us.generate_identifier_sequence("alpha1", alphabet_spec="base62", steps=3)
        self.assertEqual(seq, ["alpha1", "alpha2", "alpha3", "alpha4"])
        rad = us.generate_identifier_sequence("alpha2", alphabet_spec="base62", radius=1)
        self.assertEqual(rad, ["alpha1", "alpha2", "alpha3"])
        rng = us.generate_identifier_sequence("alpha1", end_id="alpha3", alphabet_spec="base62")
        self.assertEqual(rng, ["alpha1", "alpha2", "alpha3"])
        both = us.generate_identifier_sequence(
            "alpha1", alphabet_spec="base62", explicit_ids=["zz9"], pattern="q[1-2]"
        )
        # explicit ids/pattern alone define the candidate set (seed not implicitly added)
        self.assertEqual(both, ["zz9", "q1", "q2"])
        with self.assertRaises(ValueError):
            us.generate_identifier_sequence("a", max_ids=0)

    def test_build_candidate_wordlist(self):
        wl = us.build_candidate_wordlist(
            seed_id="alpha1", alphabet_spec="base62", steps=1, sample_random=5,
            random_length=6, max_ids=100,
        )
        self.assertIn("alpha1", wl)
        self.assertIn("alpha2", wl)
        self.assertEqual(len(wl), 7)  # 2 deterministic + 5 CSPRNG
        rand_only = us.build_candidate_wordlist(sample_random=10, random_length=8)
        self.assertEqual(len(rand_only), 10)
        self.assertTrue(all(len(t) == 8 for t in rand_only))


class UrlHandlingTests(unittest.TestCase):
    def test_sanitize_basic(self):
        self.assertEqual(us.sanitize_input_url('"https://x.example/a/Ab3"'), "https://x.example/a/Ab3")
        self.assertEqual(us.sanitize_input_url("<https://x.example/a/Ab3>"), "https://x.example/a/Ab3")
        self.assertEqual(us.sanitize_input_url("x.example/a/Ab3,"), "https://x.example/a/Ab3")
        self.assertEqual(us.sanitize_input_url(""), "https://www.example.com")

    def test_sanitize_repairs_markdown_paste(self):
        # v6.0.0 regression: URLs corrupted by markdown double-wrapping
        url = "https://x.example/a/Ab3x9"
        self.assertEqual(us.sanitize_input_url(f"[{url}]({url})"), url)
        self.assertEqual(us.sanitize_input_url(f"{url}]({url})"), url)
        self.assertEqual(us.sanitize_input_url(f"[{url}]({url}"), url)
        self.assertEqual(us.sanitize_input_url(f"[label]({url})"), url)
        self.assertEqual(us.sanitize_input_url(f'"{f"[{url}]({url})"}"'), url)

    def test_is_hex_hash_token(self):
        self.assertTrue(us._is_hex_hash_token("d369bc98"))
        self.assertTrue(us._is_hex_hash_token("ABCDEF0123"))
        self.assertFalse(us._is_hex_hash_token("12345"))    # too short, digits only
        self.assertFalse(us._is_hex_hash_token("SOF_3381")) # not hex

    def test_analyze_url_tokens_pixieset(self):
        url = "https://images-pw.pixieset.com/site/B8vK3b/PVny4z/SOF_3381-021-d369bc98-2500.jpg"
        cands = us.analyze_url_tokens(url)
        tokens = {c["token"]: c for c in cands}
        self.assertIn("021", tokens)      # zero-padded sequence counter
        self.assertIn("3381", tokens)     # primary counter
        self.assertNotIn("d369bc98", tokens)  # hex hash excluded
        self.assertNotIn("2500", tokens)      # trailing width excluded
        chosen_tpl, num, pad = us.infer_brute_template(url, min_val=1, max_val=100)
        self.assertEqual(num, 21)
        self.assertEqual(pad, 3)
        self.assertIn("{}", chosen_tpl)

    def test_analyze_url_tokens_query(self):
        cands = us.analyze_url_tokens("https://t.example/gallery?page=0042&size=big")
        self.assertTrue(any(c["kind"] == "query" and c["value"] == 42 and c["pad"] == 4 for c in cands))

    def test_analyze_url_tokens_explicit_template(self):
        cands = us.analyze_url_tokens("https://t.example/img_{}.jpg")
        self.assertEqual(cands[0]["kind"], "explicit")

    def test_format_url_for_scraping_modes(self):
        idx = us.format_url_for_scraping("https://pixhost.to/gallery/LpsJ7")
        self.assertEqual(idx["recommended_mode"], "index")
        self.assertEqual(idx["gallery_seed_id"], "LpsJ7")
        brt = us.format_url_for_scraping("https://t.example/img_{}.jpg", mode="brute")
        self.assertEqual(brt["recommended_mode"], "brute")
        scr = us.format_url_for_scraping("https://t.example/hub/page")
        self.assertEqual(scr["recommended_mode"], "scrape")
        gbx = us.format_url_for_scraping("https://goonbox.cr/a/d3DNEwfG68R")
        self.assertEqual(gbx["recommended_mode"], "index")
        self.assertEqual(gbx["gallery_seed_id"], "d3DNEwfG68R")

    def test_classify_url_kind_and_ids(self):
        self.assertEqual(us.classify_url_kind("https://pixhost.to/gallery/LpsJ7"), "album")
        self.assertEqual(us.classify_url_kind("https://goonbox.cr/a/d3DNEwfG68R"), "album")
        self.assertEqual(us.classify_url_kind("https://t.example/a/xyz"), "album")
        self.assertEqual(us.classify_url_kind("https://t.example/img/i1.jpg"), "image")
        self.assertEqual(us.classify_url_kind("https://t3.pixhost.to/thumbs/1/p1.jpg"), "image")
        self.assertEqual(us.classify_url_kind("https://t.example/show/1/p1.jpg"), "image")
        self.assertEqual(us.classify_url_kind("https://t.example/other"), "other")
        self.assertEqual(us.extract_album_id_from_url("https://pixhost.to/gallery/LpsJ7"), "LpsJ7")
        self.assertEqual(us.extract_album_id_from_url("https://goonbox.cr/a/d3DNEwfG68R"), "d3DNEwfG68R")
        self.assertEqual(us.extract_goonbox_album_slug("https://goonbox.cr/a/abc_1/"), "abc_1")
        self.assertEqual(us.extract_goonbox_image_id("https://goonbox.cr/img/i77"), "i77")
        self.assertTrue(us.is_goonbox_url("https://goonbox.cr/a/x"))
        self.assertFalse(us.is_goonbox_url("https://example.com/a/x"))

    def test_normalize_target_type(self):
        self.assertEqual(us.normalize_target_type("galleries"), "albums")
        self.assertEqual(us.normalize_target_type(None), "all")
        with self.assertRaises(ValueError):
            us.normalize_target_type("bogus")

    def test_filter_urls_by_target_type(self):
        urls = [
            "https://t.example/a/one",
            "https://t.example/gallery/two",
            "https://t.example/static/x.jpg",
            "https://t3.pixhost.to/thumbs/1/p1.jpg",
        ]
        self.assertEqual(len(us.filter_urls_by_target_type(urls, "all")), 4)
        self.assertEqual(us.filter_urls_by_target_type(urls, "albums"), {"https://t.example/a/one", "https://t.example/gallery/two"})
        # NOTE: pixhost thumbnails are classified as images but NOT normalized here;
        # normalization to imgN.../images/... happens during gallery page parsing.
        self.assertEqual(
            us.filter_urls_by_target_type(urls, "images"),
            {"https://t.example/static/x.jpg", "https://t3.pixhost.to/thumbs/1/p1.jpg"},
        )

    def test_normalize_pixhost_image_url(self):
        self.assertEqual(
            us.normalize_pixhost_image_url("https://t3.pixhost.to/thumbs/1/p1.jpg"),
            "https://img3.pixhost.to/images/1/p1.jpg",
        )
        unchanged = "https://t.example/static/a.jpg"
        self.assertEqual(us.normalize_pixhost_image_url(unchanged), unchanged)

    def test_extract_album_urls_from_text(self):
        html = (
            '<a href="https://hub.example/a/keep1">k</a>'
            '<a href="/a/keep2">relative</a>'
            '<a href="https://other.example/a/drop">d</a>'
            '<a href="https://hub.example/img/skip.jpg">i</a>'
            "raw text https://hub.example/a/keep3 and mailto:x@y.z"
        )
        found = us.extract_album_urls_from_text(html, base_url="https://hub.example/hub", host_filter="hub.example")
        ids = {aid for aid, _ in found}
        self.assertEqual(ids, {"keep1", "keep2", "keep3"})

    def test_classify_gallery_response(self):
        parsed_media = {"title": "T", "images": ["https://x/1.jpg"], "show_links": []}
        parsed_empty = {"title": "T", "images": [], "show_links": []}
        self.assertEqual(us.classify_gallery_response("u", 200, "", parsed_media), ("valid", "ok"))
        self.assertEqual(us.classify_gallery_response("u", 404, "", parsed_empty), ("not_found", "http_404"))
        self.assertEqual(us.classify_gallery_response("u", 410, "", parsed_empty), ("not_found", "http_410"))
        self.assertEqual(us.classify_gallery_response("u", 429, "", parsed_empty), ("rate_limited", "http_429"))
        self.assertEqual(us.classify_gallery_response("u", 500, "", parsed_empty), ("error", "http_500"))
        self.assertEqual(us.classify_gallery_response("u", None, "", parsed_empty), ("error", "transport_error"))
        soft = us.classify_gallery_response("u", 200, "album not found", parsed_empty)
        self.assertEqual(soft, ("soft_404", "album not found"))
        custom = us.classify_gallery_response("u", 200, "this album vanished", parsed_empty, extra_markers=["vanished"])
        self.assertEqual(custom, ("soft_404", "vanished"))
        self.assertEqual(us.classify_gallery_response("u", 200, "plain", parsed_empty), ("empty", "zero_media_items"))

    def test_is_next_link_text_strict(self):
        # v6.0.0 fix: anchors whose text merely CONTAINS 'next' must not hijack pagination
        self.assertTrue(us._is_next_link_text("next"))
        self.assertTrue(us._is_next_link_text("Next Page"))
        self.assertTrue(us._is_next_link_text("next »"))
        self.assertTrue(us._is_next_link_text(">"))
        self.assertTrue(us._is_next_link_text("»"))
        self.assertFalse(us._is_next_link_text("next album"))
        self.assertFalse(us._is_next_link_text("next post about cats"))
        self.assertFalse(us._is_next_link_text("previous"))
        self.assertFalse(us._is_next_link_text(""))

    def test_parse_gallery_page_pagination_not_hijacked(self):
        # Regression: a same-host child link labeled 'next album' must NOT be treated
        # as the pagination target; the rel=next link must win.
        base = "https://t.example/a/alpha1"
        html = (
            "<html><head><title>My Gallery</title></head><body>"
            '<a href="https://t.example/a/alpha2">next album</a>'
            '<img src="/static/p1.jpg">'
            '<a rel="next" href="https://t.example/a/alpha1?page=2">page 2</a>'
            "</body></html>"
        )
        parsed = us.parse_gallery_page(base, html)
        self.assertEqual(parsed["next_page_url"], "https://t.example/a/alpha1?page=2")
        self.assertIn("https://t.example/a/alpha2", parsed["child_galleries"])

    def test_parse_gallery_page_next_by_strict_text(self):
        # No rel=next: a strict 'Next »' text link is still honored
        html = (
            '<html><body><img src="/static/p1.jpg">'
            '<a href="/page2">Next »</a>'
            "</body></html>"
        )
        parsed = us.parse_gallery_page("https://t.example/a/one", html)
        self.assertEqual(parsed["next_page_url"], "https://t.example/page2")

    def test_parse_gallery_page(self):
        base = "https://t.example/a/alpha1"
        html = (
            "<html><head><title>My Gallery</title></head><body>"
            '<img src="/static/p1.jpg" data-src="/static/p2.jpg">'
            '<img src="https://t3.pixhost.to/thumbs/1/p1.jpg">'
            '<a href="https://t.example/a/child1">child</a>'
            '<a href="https://t.example/show/1/p1.jpg">viewer</a>'
            '<a rel="next" href="https://t.example/a/alpha1?page=2">next</a>'
            "</body></html>"
        )
        parsed = us.parse_gallery_page(base, html)
        self.assertEqual(parsed["title"], "My Gallery")
        self.assertIn("https://t.example/static/p1.jpg", parsed["images"])
        self.assertIn("https://t.example/static/p2.jpg", parsed["images"])
        self.assertIn("https://img3.pixhost.to/images/1/p1.jpg", parsed["images"])
        self.assertIn("https://t3.pixhost.to/thumbs/1/p1.jpg", parsed["thumbnails"])
        self.assertIn("https://t.example/a/child1", parsed["child_galleries"])
        self.assertIn("https://t.example/show/1/p1.jpg", parsed["show_links"])
        self.assertEqual(parsed["next_page_url"], "https://t.example/a/alpha1?page=2")


class SiteIndexTests(unittest.TestCase):
    def _record(self, gid: str, cls: str = "valid", images=None, pages=1):
        return {
            "id": gid,
            "url": f"https://t.example/a/{gid}",
            "final_url": f"https://t.example/a/{gid}",
            "status_code": 200 if cls == "valid" else 404,
            "classification": cls,
            "reason": "ok" if cls == "valid" else "http_404",
            "title": f"Title {gid}",
            "pages_crawled": pages,
            "item_count": len(images or []),
            "images": list(images or []),
            "thumbnails": [],
            "show_links": [],
            "child_galleries": [],
            "content_sha256": "",
            "probed_at": "2026-01-01T00:00:00Z",
        }

    def test_merge_record_union_and_counts(self):
        idx = us.SiteIndex(seed_url="https://t.example/a/one", template="https://t.example/a/{}")
        idx.merge_record(self._record("one", images=["https://x/1.jpg"]))
        idx.merge_record(self._record("one", images=["https://x/2.jpg"], pages=2))
        rec = idx.galleries["one"]
        self.assertEqual(rec["images"], ["https://x/1.jpg", "https://x/2.jpg"])
        self.assertEqual(rec["pages_crawled"], 2)
        idx.merge_record(self._record("gone", cls="not_found"))
        counts = idx.summary_counts()
        self.assertEqual(counts["probed"], 2)
        self.assertEqual(counts["valid"], 1)
        self.assertEqual(counts["not_found"], 1)

    def test_valid_overrides_transient_error(self):
        idx = us.SiteIndex()
        idx.merge_record(self._record("one"))
        idx.merge_record(self._record("one", cls="error"))
        self.assertEqual(idx.galleries["one"]["classification"], "valid")

    def test_json_roundtrip_and_markdown(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "idx.json"
            idx = us.SiteIndex(seed_url="https://t.example/a/one", template="https://t.example/a/{}")
            idx.merge_record(self._record("one", images=["https://x/1.jpg"]))
            idx.frontier_queue.append({"id": "two", "url": "https://t.example/a/two", "depth": 1})
            idx.save_json(path)
            loaded = us.SiteIndex.load(path)
            self.assertEqual(loaded.galleries["one"]["images"], ["https://x/1.jpg"])
            self.assertIn("one", loaded.probed_ids)
            self.assertEqual(loaded.frontier_queue[0]["id"], "two")
            md = loaded.render_markdown(target_type="all")
            self.assertIn("| `one` | Title one |", md)
            self.assertIn("https://x/1.jpg", md)
            md_albums = loaded.render_markdown(target_type="albums")
            self.assertNotIn("https://x/1.jpg", md_albums)

    def test_advance_auto_cursor_skips_probed(self):
        idx = us.SiteIndex()
        alphabet = "base62"
        seed_num = us.decode_id("alpha1", us.resolve_alphabet(alphabet))
        idx.probed_ids.add("alpha1")
        wave1 = idx.advance_auto_cursor("alpha1", alphabet, 5)
        self.assertEqual(len(wave1), 5)
        self.assertNotIn("alpha1", wave1)
        self.assertEqual(idx.cursor["waves_completed"], 1)
        self.assertLessEqual(idx.cursor["lo"], seed_num)
        self.assertGreaterEqual(idx.cursor["hi"], seed_num)
        idx.probed_ids.update(wave1)
        wave2 = idx.advance_auto_cursor("alpha1", alphabet, 5)
        self.assertEqual(len(wave2), 5)
        self.assertFalse(set(wave1) & set(wave2))
        # Fresh cursor with a different seed resets
        idx.cursor = None
        idx.probed_ids.clear()
        wave3 = idx.advance_auto_cursor("alpha1", alphabet, 3)
        self.assertEqual(wave3[0], "alpha1")

    def test_advance_auto_cursor_seedless(self):
        idx = us.SiteIndex()
        self.assertEqual(idx.advance_auto_cursor("", "base62", 5), [])


class AtomicIoAndStorageTests(unittest.TestCase):
    def test_atomic_write_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "sub" / "out.txt"
            us._atomic_write_text(p, "hello\n")
            us._atomic_write_text(p, "hello\n")  # idempotent overwrite
            self.assertEqual(p.read_text(encoding="utf-8"), "hello\n")
            self.assertEqual(len(list(p.parent.glob("*.tmp"))), 0)

    def test_store_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "store.txt"
            us.AkashaIntegrator.store_idempotent(["https://x/2", "https://x/1"], str(p))
            us.AkashaIntegrator.store_idempotent(["https://x/1", "https://x/3"], str(p))
            us.AkashaIntegrator.store_idempotent([], str(p))
            lines = p.read_text(encoding="utf-8").splitlines()
            # newly discovered URLs are appended in sorted order after existing lines
            self.assertEqual(lines, ["https://x/1", "https://x/2", "https://x/3"])

    def test_load_proxies_and_normalize(self):
        self.assertEqual(us._normalize_proxy_entry("127.0.0.1:8080"), "http://127.0.0.1:8080")
        self.assertEqual(us._normalize_proxy_entry(" socks5://h:9050 "), "socks5://h:9050")
        self.assertEqual(us._normalize_proxy_entry("# comment"), "")
        with tempfile.TemporaryDirectory() as tmp:
            plist = Path(tmp) / "proxies.txt"
            plist.write_text("# pool\nhttp://p1:1\np2:2\n\nhttp://p1:1\n", encoding="utf-8")
            self.assertEqual(
                us._load_proxies("http://p0:0", str(plist)),
                ["http://p0:0", "http://p1:1", "http://p2:2"],
            )
            with self.assertRaises(FileNotFoundError):
                us._load_proxies(None, str(Path(tmp) / "missing.txt"))

    def test_load_ids_from_args(self):
        with tempfile.TemporaryDirectory() as tmp:
            idsf = Path(tmp) / "ids.txt"
            idsf.write_text("# comment\n\nalpha1\nalpha2\n", encoding="utf-8")
            self.assertEqual(us._load_ids_from_args("x1, x2", str(idsf)), ["x1", "x2", "alpha1", "alpha2"])
            with self.assertRaises(FileNotFoundError):
                us._load_ids_from_args(None, str(Path(tmp) / "nope.txt"))

    def test_log_event_journals_and_never_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "enum.log"
            with mock.patch.object(us, "LOG_FILE", log):
                us._log_event("mode=index target=x discovered=3")
                us._log_event("mode=brute target=x discovered=1")
            lines = log.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 2)
            self.assertIn("mode=brute", lines[1])
            self.assertRegex(lines[0], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z ")
            # Best-effort: broken parent path must not raise
            blocker = Path(tmp) / "blocker"
            blocker.write_text("x", encoding="utf-8")
            with mock.patch.object(us, "LOG_FILE", blocker / "nested" / "enum.log"):
                us._log_event("must not raise")


class IntegratorCommandTests(unittest.TestCase):
    def test_build_atscan_dork_command(self):
        cmd = us.AkashaIntegrator.build_atscan_dork_command(
            "site:goonbox.cr/a/", "/tmp/out.txt", engines="1,2", level=10,
            random_agent=True, proxy_list_file="proxies.txt",
        )
        self.assertEqual(cmd[:3], ["atscan", "-d", "site:goonbox.cr/a/"])
        self.assertIn("--random-agent", cmd)
        self.assertIn("--proxy-list", cmd)
        self.assertIn("/tmp/out.txt", cmd)

    def test_build_atscan_brute_command(self):
        cmd = us.AkashaIntegrator.build_atscan_brute_command(
            "https://selfhost.example/a/{}", "/tmp/wl.txt", "/tmp/out.txt",
            status_codes="200", no_strings=["album not found"], level=5,
        )
        self.assertIn("--brute", cmd)
        self.assertIn("https://selfhost.example/a/[target]", cmd)
        self.assertIn("--status", cmd)
        self.assertEqual(cmd[cmd.index("--no-string") + 1], "album not found")
        self.assertEqual(cmd[cmd.index("--level") + 1], "5")

    def test_delegate_atscan_brute_runs_and_harvests(self):
        wrote = {}

        def fake_run(cmd, check=False, timeout=None):
            out = cmd[cmd.index("-s") + 1]
            Path(out).write_text(
                "https://selfhost.example/a/found1\nhttps://selfhost.example/a/found2\njunk\n",
                encoding="utf-8",
            )
            wrote["cmd"] = cmd

        with tempfile.TemporaryDirectory() as tmp:
            wl = Path(tmp) / "slugs.txt"
            wl.write_text("found1\nfound2\n", encoding="utf-8")
            with mock.patch.object(us.shutil, "which", return_value="/usr/bin/atscan"), \
                 mock.patch.object(us.subprocess, "run", side_effect=fake_run):
                found = us.AkashaIntegrator.delegate_atscan_brute(
                    "https://selfhost.example/a/{}", str(wl), level=7
                )
        self.assertEqual(
            found,
            {"https://selfhost.example/a/found1", "https://selfhost.example/a/found2"},
        )
        self.assertEqual(wrote["cmd"][wrote["cmd"].index("--level") + 1], "7")

    def test_delegate_atscan_brute_missing_binary_returns_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            wl = Path(tmp) / "slugs.txt"
            wl.write_text("a\n", encoding="utf-8")
            with mock.patch.object(us.shutil, "which", return_value=None):
                self.assertIsNone(us.AkashaIntegrator.delegate_atscan_brute("https://x/a/{}", str(wl)))

    def test_delegate_atscan_brute_missing_wordlist_returns_none(self):
        self.assertIsNone(
            us.AkashaIntegrator.delegate_atscan_brute("https://x/a/{}", "/no/such/wordlist.txt")
        )

    def test_delegate_atscan_dork_missing_binary(self):
        with mock.patch.object(us.shutil, "which", return_value=None):
            self.assertEqual(us.AkashaIntegrator.delegate_atscan_dork("site:x/a/"), [])

    def test_delegate_scrapy_missing_binary(self):
        with mock.patch.object(us.shutil, "which", return_value=None):
            self.assertEqual(us.AkashaIntegrator.delegate_scrapy_crawl(["https://x/"]), set())

    def test_build_ephemeral_scrapy_spider(self):
        code = us.AkashaIntegrator.build_ephemeral_scrapy_spider(
            ["https://x.example/a/one"],
            "/tmp/out.jsonl",
            allowed_domains=["x.example"],
            max_depth=3,
            delay=0.5,
            concurrency=4,
            proxies=["http://p:1"],
        )
        self.assertIn("class AkashaSpider(scrapy.Spider)", code)
        self.assertIn('"DEPTH_LIMIT": CFG["max_depth"]', code)
        self.assertIn('"DOWNLOAD_DELAY": CFG["delay"]', code)
        self.assertIn('"CONCURRENT_REQUESTS": CFG["concurrency"]', code)
        # config is embedded as JSON with the caller's values
        self.assertIn('"max_depth": 3', code)
        self.assertIn('"delay": 0.5', code)
        self.assertIn('"concurrency": 4', code)
        self.assertIn('meta["proxy"] = random.choice(CFG["proxies"])', code)
        self.assertIn("https://x.example/a/one", code)
        compile(code, "spider.py", "exec")  # generated code must be syntactically valid

    def test_open_browser_noop_on_empty(self):
        with mock.patch.object(us.webbrowser, "open_new_tab") as op:
            us.AkashaIntegrator.open_browser([])
            op.assert_not_called()


class InteractiveMenuTests(unittest.TestCase):
    def test_menu_eof_defaults_to_index(self):
        with mock.patch("builtins.input", side_effect=EOFError), redirect_stdout(io.StringIO()):
            result = us.interactive_menu(initial_url="https://pixhost.to/gallery/LpsJ7")
        self.assertTrue(result["index"])
        self.assertFalse(result["brute"])
        self.assertTrue(result["auto_expand"])
        self.assertEqual(result["alphabet"], "base62")
        self.assertEqual(result["batch_size"], 25)
        self.assertTrue(result["walk"])
        self.assertEqual(result["index_out"], "site-index.json")
        self.assertIsNone(result["atscan_brute"])

    def test_menu_scripted_brute_flow(self):
        answers = iter([
            "2",         # mode: brute
            "images",    # target filter
            "y",         # random UA
            "",          # proxy list: skip
            "",          # atscan dork: skip
            "n",         # scrapy: skip
            "1",         # min
            "5",         # max
            "2",         # pad
        ])
        with mock.patch("builtins.input", side_effect=lambda *_: next(answers, EOFError)), \
                redirect_stdout(io.StringIO()):
            result = us.interactive_menu(initial_url="https://t.example/img_{}.jpg")
        self.assertTrue(result["brute"])
        self.assertFalse(result["index"])
        self.assertEqual(result["min_val"], 1)
        self.assertEqual(result["max_val"], 5)
        self.assertEqual(result["pad"], 2)
        self.assertEqual(result["target_type"], "images")


# --------------------------------------------------------------------------- #
# E2E tests against the local mock self-hosted site                            #
# --------------------------------------------------------------------------- #
class IndexModeE2E(_MockServerMixin, unittest.IsolatedAsyncioTestCase):
    def _temp(self, name: str) -> Path:
        tmpdir = Path(tempfile.mkdtemp(prefix="e2e_"))
        self.addCleanup(lambda: shutil.rmtree(tmpdir, ignore_errors=True))
        return tmpdir / name

    async def test_walk_discovers_children_and_pagination(self):
        index_out, map_out = self._temp("idx.json"), self._temp("map.md")
        async with us.AkashaEnumerator(headers=[], timeout=5) as engine:
            idx = await engine.run_index(
                f"{self.origin}/a/alpha1",
                walk=True, concurrency=4, delay=0.0,
                index_out=str(index_out), map_out=str(map_out),
            )
        self.assertEqual(idx.galleries["alpha1"]["classification"], "valid")
        self.assertEqual(idx.galleries["alpha1"]["pages_crawled"], 2)
        self.assertEqual(len(idx.galleries["alpha1"]["images"]), 3)
        # alpha2 discovered via TreeWalker from alpha1's child link
        self.assertEqual(idx.galleries["alpha2"]["classification"], "valid")
        self.assertEqual(idx.galleries["alpha2"]["images"], [f"{self.origin}/static/a2_p1.jpg"])
        raw = json.loads(index_out.read_text(encoding="utf-8"))
        self.assertIn("alpha1", raw["probed_ids"])
        self.assertIn("alpha2", raw["probed_ids"])
        md = map_out.read_text(encoding="utf-8")
        self.assertIn("Alpha One", md)
        self.assertIn("Alpha Two", md)
        found = {
            f"{self.origin}/a/alpha1", f"{self.origin}/a/alpha2",
            f"{self.origin}/static/a1_p1.jpg", f"{self.origin}/static/a1_p2.jpg",
            f"{self.origin}/static/a1_p3.jpg", f"{self.origin}/static/a2_p1.jpg",
        }
        self.assertLessEqual(found, engine.found_urls)

    async def test_resume_is_idempotent(self):
        index_out = self._temp("idx.json")
        kwargs = dict(
            walk=True, concurrency=4, delay=0.0,
            index_out=str(index_out), resume=True,
        )
        async with us.AkashaEnumerator(headers=[], timeout=5) as engine:
            await engine.run_index(f"{self.origin}/a/alpha1", **kwargs)
        first = json.loads(index_out.read_text(encoding="utf-8"))
        async with us.AkashaEnumerator(headers=[], timeout=5) as engine:
            await engine.run_index(f"{self.origin}/a/alpha1", **kwargs)
        second = json.loads(index_out.read_text(encoding="utf-8"))
        self.assertEqual(first["probed_ids"], second["probed_ids"])
        self.assertEqual(
            first["meta"]["counts"]["probed"], second["meta"]["counts"]["probed"]
        )
        self.assertEqual(first["galleries"].keys(), second["galleries"].keys())

    async def test_goonbox_api_album_with_pagination(self):
        index_out = self._temp("idx.json")
        async with us.AkashaEnumerator(headers=[], timeout=5) as engine:
            idx = await engine.run_index(
                f"{self.origin}/a/apiok",
                concurrency=2, delay=0.0, index_out=str(index_out),
            )
        rec = idx.galleries["apiok"]
        self.assertEqual(rec["classification"], "valid")
        self.assertEqual(rec["reason"], "goonbox_api_ok")
        self.assertEqual(rec["title"], "API Album")
        self.assertEqual(rec["pages_crawled"], 2)
        self.assertEqual(len(rec["images"]), 3)
        self.assertIn(f"{self.origin}/img/i1/full.jpg", rec["images"])
        self.assertIn(f"{self.origin}/img/i1", rec["show_links"])

    async def test_response_classifications(self):
        index_out = self._temp("idx.json")
        async with us.AkashaEnumerator(
            headers=[], timeout=5, extra_soft_404_markers=["this album vanished"]
        ) as engine:
            idx = await engine.run_index(
                f"{self.origin}/a/gone1",
                explicit_ids=["gone1", "soft1", "empty1", "vanish1"],
                concurrency=4, delay=0.0, index_out=str(index_out),
            )
        self.assertEqual(idx.galleries["gone1"]["classification"], "not_found")
        self.assertEqual(idx.galleries["soft1"]["classification"], "soft_404")
        self.assertEqual(idx.galleries["empty1"]["classification"], "empty")
        self.assertEqual(idx.galleries["vanish1"]["classification"], "soft_404")
        self.assertEqual(idx.galleries["vanish1"]["reason"], "this album vanished")

    async def test_auto_expand_cursor_persists_across_runs(self):
        index_out = self._temp("idx.json")
        async with us.AkashaEnumerator(headers=[], timeout=5) as engine:
            idx = await engine.run_index(
                f"{self.origin}/a/alpha1",
                auto_expand=True, batch_size=5, max_waves=1,
                concurrency=4, delay=0.0, index_out=str(index_out),
            )
        self.assertGreaterEqual(len(idx.probed_ids), 5)
        self.assertEqual(idx.cursor["waves_completed"], 1)
        first_probed = len(idx.probed_ids)
        async with us.AkashaEnumerator(headers=[], timeout=5) as engine:
            idx2 = await engine.run_index(
                f"{self.origin}/a/alpha1",
                auto_expand=True, batch_size=5, max_waves=1,
                concurrency=4, delay=0.0, index_out=str(index_out), resume=True,
            )
        self.assertEqual(idx2.cursor["waves_completed"], 2)
        self.assertGreater(len(idx2.probed_ids), first_probed)

    async def test_high_entropy_guard_pauses_sequential(self):
        index_out = self._temp("idx.json")
        async with us.AkashaEnumerator(headers=[], timeout=5) as engine:
            with redirect_stdout(io.StringIO()) as captured:
                idx = await engine.run_index(
                    f"{self.origin}/a/d3DNEwfG68R",
                    steps=5, concurrency=2, delay=0.0, index_out=str(index_out),
                )
        self.assertIn("HIGH-ENTROPY", captured.getvalue())
        self.assertEqual(idx.probed_ids, {"d3DNEwfG68R"})

    async def test_force_sequential_overrides_guard(self):
        async with us.AkashaEnumerator(headers=[], timeout=5) as engine:
            idx = await engine.run_index(
                f"{self.origin}/a/d3DNEwfG68R",
                steps=2, force_sequential=True, concurrency=2, delay=0.0,
                index_out=str(self._temp("idx.json")),
            )
        self.assertEqual(len(idx.probed_ids), 3)

    async def test_discover_from_local_file_with_host_filter(self):
        src = self._temp("dork_dump.html")
        src.write_text(
            f'<a href="{self.origin}/a/alpha1">a</a>'
            '<a href="https://other.example/a/x1">b</a>',
            encoding="utf-8",
        )
        async with us.AkashaEnumerator(headers=[], timeout=5) as engine:
            idx = await engine.run_index(
                f"{self.origin}/a/beta2",
                discover_from=[str(src)],
                concurrency=2, delay=0.0, index_out=str(self._temp("idx.json")),
            )
        self.assertEqual(idx.probed_ids, {"beta2", "alpha1"})
        self.assertEqual(idx.galleries["beta2"]["classification"], "valid")

    async def test_empty_streak_circuit_breaker(self):
        index_out = self._temp("idx.json")
        async with us.AkashaEnumerator(headers=[], timeout=5) as engine:
            idx = await engine.run_index(
                f"{self.origin}/a/alpha1",
                auto_expand=True, batch_size=10, max_waves=0,
                max_empty_streak=2, concurrency=4, delay=0.0,
                index_out=str(index_out),
            )
        # Circuit breaker must stop expansion even with unlimited waves
        self.assertLessEqual(len(idx.probed_ids), 12)


class BruteModeE2E(_MockServerMixin, unittest.IsolatedAsyncioTestCase):
    async def test_padded_range_hits(self):
        async with us.AkashaEnumerator(headers=[], timeout=5) as engine:
            await engine.run_brute(f"{self.origin}/files/pic{{}}.jpg", 1, 5, 3)
        self.assertEqual(
            engine.found_urls,
            {f"{self.origin}/files/pic00{i}.jpg" for i in (3, 4, 5)},
        )

    async def test_unpadded_fallback(self):
        async with us.AkashaEnumerator(headers=[], timeout=5) as engine:
            await engine.run_brute(f"{self.origin}/raw/img_{{}}.jpg", 1, 10, 3)
        self.assertEqual(engine.found_urls, {f"{self.origin}/raw/img_7.jpg"})

    async def test_target_type_filter(self):
        async with us.AkashaEnumerator(headers=[], timeout=5) as engine:
            await engine.run_brute(f"{self.origin}/files/pic{{}}.jpg", 3, 5, 3, target_type="albums")
        self.assertEqual(engine.found_urls, set())  # image URLs dropped under albums filter


class ScrapeModeE2E(_MockServerMixin, unittest.IsolatedAsyncioTestCase):
    async def test_img_page_resolves_via_api(self):
        # v6.0.0 wiring regression: _resolve_goonbox_image must be reachable
        async with us.AkashaEnumerator(headers=[], timeout=5) as engine:
            await engine.run_recursive(f"{self.origin}/img/i1", "all")
        self.assertEqual(engine.found_urls, {f"{self.origin}/img/i1/full.jpg"})

    async def test_img_page_falls_back_to_dom(self):
        async with us.AkashaEnumerator(headers=[], timeout=5) as engine:
            await engine.run_recursive(f"{self.origin}/img/i2", "all")
        self.assertEqual(engine.found_urls, {f"{self.origin}/static/i2_page.jpg"})

    async def test_hub_scrape_albums_filter(self):
        async with us.AkashaEnumerator(headers=[], timeout=5) as engine:
            await engine.run_recursive(f"{self.origin}/", "albums")
        self.assertEqual(
            engine.found_urls,
            {f"{self.origin}/a/alpha1", f"{self.origin}/a/beta2", f"{self.origin}/a/apiok"},
        )

    async def test_direct_asset_scrape(self):
        async with us.AkashaEnumerator(headers=[], timeout=5) as engine:
            await engine.run_recursive(f"{self.origin}/static/hub_banner.jpg", "images")
        self.assertEqual(engine.found_urls, {f"{self.origin}/static/hub_banner.jpg"})


class OrchestratorE2E(_MockServerMixin, unittest.IsolatedAsyncioTestCase):
    def _temp(self, name: str) -> Path:
        tmpdir = Path(tempfile.mkdtemp(prefix="orch_"))
        self.addCleanup(lambda: shutil.rmtree(tmpdir, ignore_errors=True))
        return tmpdir / name

    def _index_args(self, **overrides):
        base = {
            "url": f"{self.origin}/a/alpha1",
            "brute": False, "scrape": False, "index": True,
            "min_val": 1, "max_val": 100, "pad": 0,
            "alphabet": "base62", "steps": 0, "radius": 0, "end_id": None,
            "explicit_ids": None, "pattern": None, "discover_from": None,
            "sample_random": 0, "force_sequential": False,
            "proxies": [], "proxy_list": None, "random_agent": False, "no_string": [],
            "atscan_dork": None, "atscan_engine": "1,2", "atscan_level": 10,
            "atscan_brute": None,
            "scrapy_crawl": False, "scrapy_depth": 2,
            "concurrency": 4, "delay": 0.0, "max_pages": 5, "max_ids": 10000,
            "max_retries": 2, "retry_delay": 0.05,
            "follow_galleries": False, "walk": True, "auto_expand": False,
            "batch_size": 25, "max_waves": 1, "max_depth": 3, "max_empty_streak": 0,
            "index_out": None, "map_out": None, "resume": False, "overwrite": False,
            "target_type": "all", "checkpoint_every": 25,
            "store": None, "download": False, "browser": False,
        }
        base.update(overrides)
        return base

    async def test_execute_sequence_journals_run(self):
        log = self._temp("enum.log")
        args = self._index_args(store=None)
        with mock.patch.object(us, "LOG_FILE", log):
            found = await us.execute_sequence({"headers": [], "timeout": 5}, args)
        self.assertTrue(found)
        self.assertIn(f"{self.origin}/a/alpha1", found)
        journal = log.read_text(encoding="utf-8")
        self.assertIn("mode=index", journal)
        self.assertIn(f"target=127.0.0.1:{self.port}", journal)
        self.assertIn("discovered=", journal)

    async def test_atscan_brute_falls_back_to_internal_engine(self):
        # Wordlist path is invalid -> delegation unavailable -> internal brute runs
        args = self._index_args(
            index=False, brute=True, url=f"{self.origin}/files/pic{{}}.jpg",
            min_val=3, max_val=5, pad=3, walk=False, atscan_brute="/no/such/wordlist.txt",
        )
        found = await us.execute_sequence({"headers": [], "timeout": 5}, args)
        self.assertEqual(
            found, {f"{self.origin}/files/pic00{i}.jpg" for i in (3, 4, 5)}
        )

    async def test_atscan_brute_delegation_merges_results(self):
        def fake_delegate(template, wordlist, **kwargs):
            return {f"{self.origin}/a/delegated1"}

        args = self._index_args(atscan_brute="/tmp/any.txt")
        with mock.patch.object(
            us.AkashaIntegrator, "delegate_atscan_brute", staticmethod(fake_delegate)
        ):
            found = await us.execute_sequence({"headers": [], "timeout": 5}, args)
        self.assertIn(f"{self.origin}/a/delegated1", found)
        self.assertIn(f"{self.origin}/a/alpha1", found)


# --------------------------------------------------------------------------- #
# CLI smoke tests (subprocess)                                                 #
# --------------------------------------------------------------------------- #
class CliSmokeTests(unittest.TestCase):
    def _run(self, *argv):
        env = dict(os.environ)
        env["XDG_CACHE_HOME"] = tempfile.mkdtemp(prefix="xdg_cache_")
        proc = subprocess.run(
            [sys.executable, "-B", str(TOOL_FILE), *argv],
            capture_output=True, text=True, timeout=90, env=env,
        )
        return proc, env

    def test_emit_wordlist_random(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "slugs.txt"
            proc, env = self._run(
                "-u", "https://selfhost.example/a/d3DNEwfG68R",
                "--sample-random", "50", "--emit-wordlist", str(out),
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            lines = out.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 50)
            self.assertEqual(len(set(lines)), 50)
            # v6.0.0: the run must be journaled to enum.log
            log = Path(env["XDG_CACHE_HOME"]) / "akasha-enum" / "enum.log"
            self.assertTrue(log.is_file())
            self.assertIn("mode=emit-wordlist", log.read_text(encoding="utf-8"))

    def test_emit_wordlist_pattern(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "slugs.txt"
            proc, _ = self._run(
                "-u", "https://selfhost.example/a/Ab3x9",
                "--pattern", "Ab[3-4][x-y][0-9]", "--emit-wordlist", str(out),
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            lines = out.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 40)
            self.assertEqual(lines[0], "Ab3x0")

    def test_benchmark_workload(self):
        proc, _ = self._run("--benchmark-workload", "500")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("SCRAPER_BENCH_OK", proc.stdout)

    def test_help_lists_all_flags(self):
        proc, _ = self._run("--help")
        self.assertEqual(proc.returncode, 0)
        for flag in ("--atscan-brute", "--emit-wordlist", "--auto-expand",
                     "--proxy-list", "--no-string", "--walk", "--scrapy-crawl"):
            self.assertIn(flag, proc.stdout)

    def test_missing_url_exits_nonzero(self):
        proc, _ = self._run("--index")
        self.assertNotEqual(proc.returncode, 0)

    def test_main_benchmark_shortcut(self):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(us.main(["--benchmark-workload", "10"]), 0)

    def test_main_emit_wordlist_direct(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "wl.txt"
            with redirect_stdout(io.StringIO()):
                rc = us.main([
                    "-u", "https://selfhost.example/a/Ab3x9",
                    "--pattern", "Ab[3][x][1-2]",
                    "--emit-wordlist", str(out),
                ])
            self.assertEqual(rc, 0)
            self.assertEqual(out.read_text(encoding="utf-8").splitlines(), ["Ab3x1", "Ab3x2"])

    def test_main_requires_url_without_menu(self):
        with mock.patch.object(sys.stdin, "isatty", return_value=False), \
                redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                us.main(["--index", "--steps", "3"])
        self.assertEqual(ctx.exception.code, 1)


class CliEndToEndTests(_MockServerMixin, unittest.TestCase):
    """Full CLI path through main(): argument parsing, engine run, --store, journaling."""

    def test_main_index_run_stores_and_journals(self):
        with tempfile.TemporaryDirectory(prefix="cli_") as tmp:
            store = Path(tmp) / "found.txt"
            idx_out = Path(tmp) / "idx.json"
            log = Path(tmp) / "enum.log"
            argv = [
                "--index", "-u", f"{self.origin}/a/alpha1",
                "--walk", "--concurrency", "4", "--delay", "0",
                "--index-out", str(idx_out), "--store", str(store),
            ]
            with mock.patch.object(us, "LOG_FILE", log), \
                    mock.patch.object(sys.stdin, "isatty", return_value=False), \
                    redirect_stdout(io.StringIO()):
                rc = us.main(argv)
            self.assertEqual(rc, 0)
            self.assertTrue(idx_out.is_file())
            lines = store.read_text(encoding="utf-8").splitlines()
            self.assertIn(f"{self.origin}/a/alpha1", lines)
            self.assertIn(f"{self.origin}/static/a1_p1.jpg", lines)
            self.assertIn("mode=index", log.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
