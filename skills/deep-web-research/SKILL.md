---
name: deep-web-research
description: Top-class intensive web scraping, documentation discovery (`llms.txt` / XML sitemaps), JS-rendered extraction, PDF parsing, and BM25 citation chunking workflow. Use when gathering deep technical research, docs corpora, or structured web tables.
---

# Deep Web Research & Intensive Scraping SOP

> [!IMPORTANT]
> **Ethical & Verification Rules**:
> - Never bypass CAPTCHAs, Turnstile, paywalls, authentication walls, or `robots.txt` rules. If `scripts/web_scraper.py` reports `blocked_challenge`, `auth_required`, or `rate_limited`, stop and report the block honestly.
> - Always inspect and cite exact retrieved URLs (`final_url` / `source_html_url`); never extrapolate unvisited page content.

---

## 1. Adaptive Engine Tiers (Zero Setup)

`scripts/web_scraper.py` works out of the box with Python 3.10+ stdlib and automatically scales when optional libraries exist:

| Layer | Built-In Fallback | Auto-Upgraded Backend |
| :--- | :--- | :--- |
| **Transport** | Python `urllib` + ETag cache | `httpx` HTTP/2 + Playwright headless Chromium (`--render` / auto-SPA) |
| **Format** | HTML structural pruner -> GFM Markdown, XML/Atom/Sitemaps, JSON | Native `text/markdown` mirrors (`--prefer-md`), PDF (`pymupdf` / `pypdf`), optional `trafilatura` |
| **Filtering** | Link-density boilerplate pruning + CSS selector scoping | Heading-breadcrumb chunker + pure-Python Okapi BM25 `fit_markdown` |

---

## 2. Standard 3-Step Research Workflow

### Step 1: Discover Site Map & `llms.txt` First (Avoid Blind Crawling)
```bash
python scripts/web_scraper.py discover https://docs.example.com --include "/hooks|/plugins" --limit 100
```
Probes `robots.txt`, `/llms.txt`, `/llms-full.txt`, and expands XML sitemaps (including `.xml.gz` and sitemap indices) cleanly.

### Step 2: Fetch & BM25-Filter Specific Pages
```bash
# Query-ranked token-efficient fit_markdown + structured tables & JSON-LD
python scripts/web_scraper.py fetch https://docs.example.com/guide --query "PreToolUse schema protojson" --prefer-md --max-chars 12000

# Force JS rendering for React/Next/SPA pages with lazy loading
python scripts/web_scraper.py fetch https://spa.example.com/pricing --render --scroll --format json
```

### Step 3: Polite Bounded Crawl -> Citation Research Dossier
```bash
python scripts/web_scraper.py crawl https://docs.example.com/ --query "lifecycle hooks" --max-pages 20 --max-depth 2 --out .agents/research/example_docs
```
Exports `manifest.json`, unified `dossier.md` with exact source attribution, and individual Markdown pages under `pages/`. Respects `robots.txt` strictly and deduplicates mirror pages by content hash.

---

## 3. Cache Management

```bash
python scripts/web_scraper.py cache          # Inspect SQLite ETag cache stats
python scripts/web_scraper.py cache --clear  # Purge cached entries
```
