"""Hermetic local-server tests for scripts.web_scraper intensive research engine."""

from __future__ import annotations

import functools
import http.server
import json
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class _ResearchSiteHandler(http.server.BaseHTTPRequestHandler):
    etag_value = '"v1-alpha"'

    def log_message(self, format, *args):
        pass

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/robots.txt":
            body = b"User-agent: *\nDisallow: /private/\nSitemap: /sitemap.xml\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/llms.txt":
            body = b"# Demo Docs\n- [Hooks](/guide/hooks.md): Lifecycle hooks\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/sitemap.xml":
            host = self.headers.get("Host", "127.0.0.1")
            xml = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                f"<url><loc>http://{host}/article</loc><lastmod>2026-12-01</lastmod></url>"
                f"<url><loc>http://{host}/guide/hooks</loc><lastmod>2026-12-10</lastmod></url>"
                f"<url><loc>http://{host}/private/secret</loc></url>"
                "</urlset>"
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/xml; charset=utf-8")
            self.end_headers()
            self.wfile.write(xml)
            return

        if path == "/article":
            if self.headers.get("If-None-Match") == self.etag_value:
                self.send_response(304)
                self.end_headers()
                return
            html = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Frontier Research Architecture</title>
  <meta name="description" content="Deep technical guide on deterministic reliability.">
  <meta property="og:author" content="Research Team">
  <script type="application/ld+json">{"@type": "TechArticle", "headline": "Frontier Architecture"}</script>
</head>
<body>
  <header>
    <nav>
      <a href="/home">Home</a> | <a href="/pricing">Pricing</a> | <a href="/login">Sign In</a>
    </nav>
  </header>
  <main>
    <article>
      <h1>Deterministic Reliability Runtimes</h1>
      <p>Passive system rules degrade as context windows grow past thirty thousand tokens.</p>
      <h2>Mechanical Stop Gates</h2>
      <p>Stop gates validate append-only test evidence ledgers before allowing turn completion.</p>
      <pre><code class="language-python">def check_gate(ok: bool) -> str:
    return "allow" if ok else "continue"</code></pre>
      <h2>Comparison Metrics</h2>
      <table>
        <thead><tr><th>Engine</th><th>Latency</th><th>Mode</th></tr></thead>
        <tbody>
          <tr><td>AST Guard</td><td>4ms</td><td>Static</td></tr>
          <tr><td>Playwright</td><td>850ms</td><td>Dynamic JS</td></tr>
        </tbody>
      </table>
      <h2>Culinary Trivia</h2>
      <p>Sourdough bread requires flour, water, salt, and fermentation time in an oven.</p>
      <p>Next: <a href="/guide/hooks">Hooks Specification</a></p>
    </article>
  </main>
  <footer>
    <a href="/privacy">Privacy</a> <a href="/terms">Terms</a> Copyright 2026
  </footer>
</body>
</html>""".encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("ETag", self.etag_value)
            self.end_headers()
            self.wfile.write(html)
            return

        if path == "/guide/hooks":
            html = """<!doctype html>
<html><head><title>Hooks Spec</title></head>
<body><main><h1>Hooks Overview</h1><p>PreToolUse inspects tool arguments safely before execution.</p></main></body></html>""".encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(html)
            return

        if path == "/private/secret":
            body = b"<html><body><p>Should not be crawled due to robots.txt.</p></body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/challenge":
            body = b"<html><head><title>Just a moment...</title></head><body><div class='cf-turnstile'>Verify you are human</div></body></html>"
            self.send_response(403)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/highlighted-latin1":
            html = (
                "<!doctype html><html><head><title>Latin1 Spec</title></head><body>"
                "<div id='noise'><p>Drop me outside selector.</p></div>"
                "<section id='spec' class='doc-panel'>"
                "<h1>Caf\u00e9 na\u00efve r\u00e9sum\u00e9 \u2014 100 \u00b0C</h1>"
                "<pre><code class='language-ts'>"
                "<span class='k'>export</span> <span class='kd'>const</span> "
                "<span class='n'>v</span> = <span class='mi'>42</span>;"
                "</code></pre>"
                "</section></body></html>"
            )
            # \u2014 is outside latin-1, replace with pure latin-1 hyphen for strict encoding test
            latin_bytes = html.replace("\u2014", "-").encode("latin-1")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=latin-1")
            self.end_headers()
            self.wfile.write(latin_bytes)
            return

        self.send_response(404)
        self.end_headers()


class _ThreadedTCPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


class TestWebScraper(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = _ThreadedTCPServer(("127.0.0.1", 0), _ResearchSiteHandler)
        cls.port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="ufh_scrape_test_"))
        self.cache_db = self.tmp_dir / "cache.db"

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_fetch_prunes_boilerplate_extracts_tables_code_metadata_and_bm25(self):
        from scripts.web_scraper import scrape_url

        res = scrape_url(
            f"{self.base_url}/article",
            query="stop gates evidence ledger",
            cache_path=self.cache_db,
            cache_ttl=3600,
        )
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["title"], "Frontier Research Architecture")
        self.assertEqual(res["metadata"]["description"], "Deep technical guide on deterministic reliability.")
        self.assertTrue(res["json_ld"])
        self.assertEqual(res["json_ld"][0]["headline"], "Frontier Architecture")

        md = res["markdown"]
        # Boilerplate nav/footer links stripped; article code & table preserved cleanly
        self.assertIn("# Deterministic Reliability Runtimes", md)
        self.assertIn("```python", md)
        self.assertIn("| Engine | Latency | Mode |", md)
        self.assertNotIn("Copyright 2026", md)
        self.assertNotIn("[Pricing]", md)

        # Tables extracted structurally
        self.assertEqual(len(res["tables"]), 1)
        self.assertEqual(res["tables"][0]["headers"], ["Engine", "Latency", "Mode"])
        self.assertEqual(res["tables"][0]["rows"][0], ["AST Guard", "4ms", "Static"])

        # BM25 fit_markdown ranks Stop Gates above unrelated Culinary Trivia
        fit = res["fit_markdown"]
        self.assertIn("Mechanical Stop Gates", fit)
        self.assertLess(fit.find("Mechanical Stop Gates"), fit.find("Culinary Trivia") if "Culinary Trivia" in fit else 10**9)

        # Cached second call (ETag / TTL hit)
        res_cached = scrape_url(
            f"{self.base_url}/article",
            query="stop gates evidence ledger",
            cache_path=self.cache_db,
            cache_ttl=3600,
        )
        self.assertTrue(res_cached["cached"])

    def test_detects_anti_bot_challenge_fail_closed_never_bypasses(self):
        from scripts.web_scraper import scrape_url

        res = scrape_url(f"{self.base_url}/challenge", no_cache=True)
        self.assertEqual(res["status"], "blocked_challenge")
        self.assertEqual(res["http_status"], 403)

    def test_discover_llms_and_sitemap_and_crawl_honors_robots(self):
        from scripts.web_scraper import crawl_site, discover_site

        disc = discover_site(self.base_url)
        self.assertTrue(disc["llms_txt"]["found"])
        self.assertIn(f"{self.base_url}/article", disc["urls"])
        self.assertIn(f"{self.base_url}/guide/hooks", disc["urls"])

        crawl_res = crawl_site(
            f"{self.base_url}/article",
            max_pages=10,
            max_depth=2,
            delay=0.0,
            out_dir=self.tmp_dir / "dossier",
            cache_path=self.cache_db,
        )
        crawled_urls = [p["url"] for p in crawl_res["pages"]]
        self.assertIn(f"{self.base_url}/article", crawled_urls)
        self.assertIn(f"{self.base_url}/guide/hooks", crawled_urls)
        # /private/secret disallowed in robots.txt MUST be skipped
        self.assertFalse(any("/private/secret" in u for u in crawled_urls))
        self.assertTrue((self.tmp_dir / "dossier" / "manifest.json").is_file())
        self.assertTrue((self.tmp_dir / "dossier" / "dossier.md").is_file())

    def test_cli_fetch_json_execution(self):
        script = ROOT / "scripts" / "web_scraper.py"
        proc = subprocess.run(
            [sys.executable, str(script), "fetch", f"{self.base_url}/guide/hooks", "--format", "json", "--no-cache"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(data["results"][0]["status"], "ok")
        self.assertIn("Hooks Overview", data["results"][0]["markdown"])

    def test_selector_highlighted_code_and_latin1_charset(self):
        from scripts.web_scraper import scrape_url

        res = scrape_url(
            f"{self.base_url}/highlighted-latin1",
            selector="section#spec.doc-panel",
            no_cache=True,
        )
        self.assertEqual(res["status"], "ok")
        md = res["markdown"]
        self.assertIn("Caf\u00e9 na\u00efve r\u00e9sum\u00e9", md)
        self.assertIn("100 \u00b0C", md)
        self.assertIn("```ts\nexport const v = 42;\n```", md)
        self.assertNotIn("Drop me outside selector", md)

    def test_playwright_executable_discovery_orders_newest_revisions(self):
        import os
        from unittest import mock
        from scripts.web_scraper import _discover_playwright_executables

        pw_dir = self.tmp_dir / "ms-playwright"
        old_full = pw_dir / "chromium-1200" / ("chrome-win64" if os.name == "nt" else "chrome-linux64")
        new_full = pw_dir / "chromium-1243" / ("chrome-win64" if os.name == "nt" else "chrome-linux64")
        shell = pw_dir / "chromium_headless_shell-1228" / (
            "chrome-headless-shell-win64" if os.name == "nt" else "chrome-headless-shell-linux64"
        )
        for d in (old_full, new_full, shell):
            d.mkdir(parents=True)
        exe_full = "chrome.exe" if os.name == "nt" else "chrome"
        exe_shell = "chrome-headless-shell.exe" if os.name == "nt" else "chrome-headless-shell"
        (old_full / exe_full).write_text("", encoding="utf-8")
        (new_full / exe_full).write_text("", encoding="utf-8")
        (shell / exe_shell).write_text("", encoding="utf-8")

        with mock.patch.dict(os.environ, {"PLAYWRIGHT_BROWSERS_PATH": str(pw_dir)}):
            found = _discover_playwright_executables()

        self.assertGreaterEqual(len(found), 3)
        self.assertEqual(found[0].parent.parent.name, "chromium_headless_shell-1228")
        self.assertEqual(found[1].parent.parent.name, "chromium-1243")
        self.assertEqual(found[2].parent.parent.name, "chromium-1200")


if __name__ == "__main__":
    unittest.main()
