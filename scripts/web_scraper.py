#!/usr/bin/env python3
"""Universal Intensive Web Research & Scraping Engine.

Adaptive multi-tier web extractor designed for deep agent research:
- Transport Cascade: httpx (HTTP/2) -> stdlib urllib (ETag / gzip / redirects) -> headless Playwright (JS SPAs)
- Format Support: HTML (structural boilerplate pruning + GFM Markdown + tables), native `.md` mirrors, JSON, XML/Atom/RSS/Sitemaps, PDF (`pymupdf` / `pypdf`)
- Token Optimization: Heading-breadcrumb chunker + pure-Python Okapi BM25 `fit_markdown` ranker
- Site Discovery & Crawling: `robots.txt`, `/llms.txt`, `/llms-full.txt`, recursive `.xml`/`.xml.gz` sitemaps, bounded concurrent priority-queue crawler with content deduplication & SQLite ETag cache
- Fail-Closed Compliance: Honors `robots.txt` and classifies auth walls, rate limits, and CAPTCHA/Turnstile challenges cleanly without anti-bot bypasses.
"""

from __future__ import annotations

import argparse
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from dataclasses import dataclass, field
import gzip
import hashlib
from html.parser import HTMLParser
import io
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import sys
import threading
import time
from typing import Any
import urllib.error
from urllib.parse import urljoin, urlparse, urlunparse
import urllib.request
import urllib.robotparser
import xml.etree.ElementTree as ET

DEFAULT_UA = (
    "UniversalFrontierResearchBot/1.0 (+https://github.com/dopesir/universal-frontier-harness; research-cli)"
)
DEFAULT_CACHE_PATH = Path(".agents") / "cache" / "web_research.db"

_VOID_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
})
_DROP_ALWAYS_TAGS = frozenset({"script", "style", "noscript", "template", "iframe", "svg", "canvas"})
_BOILERPLATE_RE = re.compile(
    r"(?:cookie|consent|gdpr|banner|popup|modal|newsletter|subscribe|share-buttons|social-share|"
    r"breadcrumb|sidebar|widget|advertisement|promo-bar|toast|skip-to-content)",
    re.IGNORECASE,
)
_CHALLENGE_MARKERS = (
    "cf-turnstile",
    "challenge-platform",
    "just a moment...",
    "checking your browser",
    "verify you are human",
    "g-recaptcha",
    "hcaptcha",
    "attention required! | cloudflare",
    "enable cookies and reload",
)
_SPA_MARKERS = (
    'id="root"',
    "id='root'",
    'id="__next"',
    'id="app"',
    "data-reactroot",
    "enable javascript to run",
    "please enable javascript",
)


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def normalize_url(url: str) -> str:
    """Normalizes scheme/host/fragment/tracking params cleanly."""
    parsed = urlparse(url.strip())
    scheme = (parsed.scheme or "https").lower()
    netloc = parsed.netloc.lower()
    if netloc.endswith(":80") and scheme == "http":
        netloc = netloc[:-3]
    elif netloc.endswith(":443") and scheme == "https":
        netloc = netloc[:-4]
    path = parsed.path or "/"
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/")
    return urlunparse((scheme, netloc, path, "", parsed.query, ""))


def _tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9_]+", text.lower())


def _est_tokens(text: str) -> int:
    return max(1, int(len(text) / 4)) if text else 0


# ---------------------------------------------------------------------------
# Lightweight DOM Tree + Structural Boilerplate Pruner + GFM Compiler
# ---------------------------------------------------------------------------


@dataclass
class _DOMNode:
    tag: str
    attrs: dict[str, str] = field(default_factory=dict)
    children: list[_DOMNode | str] = field(default_factory=list)
    parent: _DOMNode | None = field(default=None, repr=False)

    def attr(self, key: str, default: str = "") -> str:
        return self.attrs.get(key, default)

    def full_text(self) -> str:
        parts: list[str] = []
        for ch in self.children:
            if isinstance(ch, str):
                parts.append(ch)
            else:
                parts.append(ch.full_text())
        return "".join(parts)

    def iter_nodes(self):
        yield self
        for ch in self.children:
            if isinstance(ch, _DOMNode):
                yield from ch.iter_nodes()


class _DOMBuilder(HTMLParser):
    """Tolerant HTML5 DOM tree builder using zero external dependencies."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _DOMNode("document")
        self.stack: list[_DOMNode] = [self.root]
        self._raw_tag: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if self._raw_tag:
            return
        attr_map = {k.lower(): (v if v is not None else "") for k, v in attrs}
        node = _DOMNode(t, attr_map, parent=self.stack[-1])
        self.stack[-1].children.append(node)
        if t in ("script", "style"):
            self._raw_tag = t
            self.stack.append(node)
        elif t not in _VOID_TAGS:
            self.stack.append(node)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if self._raw_tag:
            if t == self._raw_tag:
                self._raw_tag = None
                if len(self.stack) > 1 and self.stack[-1].tag == t:
                    self.stack.pop()
            return
        if t in _VOID_TAGS:
            return
        # Unwind matching open tag gracefully on malformed HTML
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == t:
                del self.stack[i:]
                break

    def handle_data(self, data: str) -> None:
        if data:
            self.stack[-1].children.append(data)


def _match_simple_selector(node: _DOMNode, sel: str) -> bool:
    s = sel.strip()
    if not s:
        return False
    # Support comma-separated union or basic tag#id.class[attr]
    for part in s.split(","):
        p = part.strip()
        if not p:
            continue
        id_m = re.search(r"#([A-Za-z0-9_-]+)", p)
        cls_ms = re.findall(r"\.([A-Za-z0-9_-]+)", p)
        attr_ms = re.findall(r"\[([A-Za-z0-9_-]+)(?:=[\"']?([^\"'\]]+)[\"']?)?\]", p)
        tag_m = re.match(r"^([A-Za-z0-9_-]+)", p)
        ok = True
        if tag_m and node.tag != tag_m.group(1).lower():
            ok = False
        if ok and id_m and node.attr("id") != id_m.group(1):
            ok = False
        if ok and cls_ms:
            node_classes = set(node.attr("class").split())
            if not all(c in node_classes for c in cls_ms):
                ok = False
        if ok and attr_ms:
            for ak, av in attr_ms:
                if ak.lower() not in node.attrs:
                    ok = False
                    break
                if av is not None and node.attr(ak.lower()) != av:
                    ok = False
                    break
        if ok:
            return True
    return False


def _is_boilerplate_node(node: _DOMNode, inside_article: bool) -> bool:
    t = node.tag
    if t in _DROP_ALWAYS_TAGS:
        return True
    if "hidden" in node.attrs or node.attr("aria-hidden").lower() == "true":
        return True
    role = node.attr("role").lower()
    if role in ("navigation", "banner", "contentinfo", "complementary", "dialog", "alertdialog"):
        return True
    if t in ("nav", "footer", "aside"):
        return True
    if t == "header" and not inside_article:
        return True
    id_cls = f"{node.attr('id')} {node.attr('class')}"
    if id_cls.strip() and _BOILERPLATE_RE.search(id_cls):
        return True
    return False


def _should_prune_link_cluster(node: _DOMNode) -> bool:
    """Prunes link-dense navigation/sitemap blocks while protecting dense prose & tables."""
    if node.tag not in ("div", "section", "ul", "ol"):
        return False
    total_chars = 0
    link_chars = 0
    link_count = 0
    has_code_or_table = False
    for n in node.iter_nodes():
        if n.tag in ("pre", "table", "h1", "h2", "h3", "article", "main"):
            has_code_or_table = True
            break
    if has_code_or_table:
        return False

    def _walk(cur: _DOMNode, in_link: bool) -> None:
        nonlocal total_chars, link_chars, link_count
        if cur.tag == "a":
            in_link = True
            link_count += 1
        for ch in cur.children:
            if isinstance(ch, str):
                ln = len(ch.strip())
                total_chars += ln
                if in_link:
                    link_chars += ln
            elif not _is_boilerplate_node(ch, inside_article=True):
                _walk(ch, in_link)

    _walk(node, False)
    if link_count >= 4 and total_chars > 0:
        ratio = link_chars / total_chars
        if ratio > 0.72 and total_chars < 900:
            return True
    return False


def _inline_md(node: _DOMNode | str, base_url: str) -> str:
    if isinstance(node, str):
        return re.sub(r"[ \t\r\n]+", " ", node)

    t = node.tag
    if t in _DROP_ALWAYS_TAGS:
        return ""
    if t == "br":
        return "\n"
    if t == "img":
        alt = node.attr("alt").strip()
        src = node.attr("src").strip()
        if src:
            return f"![{alt}]({urljoin(base_url, src)})"
        return alt
    if t == "code":
        raw = node.full_text().strip()
        return f"`{raw}`" if raw else ""

    inner = "".join(_inline_md(ch, base_url) for ch in node.children)
    if t in ("strong", "b"):
        stripped = inner.strip()
        return f"**{stripped}**" if stripped else ""
    if t in ("em", "i"):
        stripped = inner.strip()
        return f"*{stripped}*" if stripped else ""
    if t == "a":
        href = node.attr("href").strip()
        label = re.sub(r"\s+", " ", inner).strip()
        if not label:
            return ""
        if href and not href.startswith(("javascript:", "#")):
            return f"[{label}]({urljoin(base_url, href)})"
        return label
    return inner


def _compile_table(node: _DOMNode, base_url: str) -> tuple[str, dict[str, Any] | None]:
    rows_raw: list[list[str]] = []
    has_thead = False
    for n in node.iter_nodes():
        if n.tag == "thead":
            has_thead = True
        if n.tag == "tr":
            cells: list[str] = []
            for ch in n.children:
                if isinstance(ch, _DOMNode) and ch.tag in ("th", "td"):
                    txt = re.sub(r"\s+", " ", _inline_md(ch, base_url)).strip().replace("|", r"\|")
                    cells.append(txt)
            if any(c for c in cells):
                rows_raw.append(cells)

    if not rows_raw:
        return "", None

    width = max(len(r) for r in rows_raw)
    padded = [r + [""] * (width - len(r)) for r in rows_raw]
    headers = padded[0]
    body_rows = padded[1:] if len(padded) > 1 else []
    if not has_thead and not any(
        isinstance(ch, _DOMNode) and ch.tag == "th" for ch in node.iter_nodes()
    ):
        headers = [f"Col {i + 1}" for i in range(width)]
        body_rows = padded

    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join(["---"] * width) + " |",
    ]
    for r in body_rows:
        lines.append("| " + " | ".join(r) + " |")

    table_obj = {"headers": headers, "rows": body_rows}
    return "\n\n" + "\n".join(lines) + "\n\n", table_obj


def _compile_list(node: _DOMNode, base_url: str, indent: int = 0) -> str:
    ordered = node.tag == "ol"
    lines: list[str] = []
    idx = 1
    for ch in node.children:
        if not isinstance(ch, _DOMNode) or ch.tag != "li":
            continue
        bullet = f"{idx}. " if ordered else "- "
        idx += 1
        inline_parts: list[str] = []
        sublists: list[str] = []
        for sub in ch.children:
            if isinstance(sub, _DOMNode) and sub.tag in ("ul", "ol"):
                sublists.append(_compile_list(sub, base_url, indent=indent + 1))
            else:
                inline_parts.append(_inline_md(sub, base_url))
        item_text = re.sub(r"\s+", " ", "".join(inline_parts)).strip()
        prefix = "  " * indent
        if item_text:
            lines.append(f"{prefix}{bullet}{item_text}")
        for sl in sublists:
            if sl:
                lines.append(sl)
    if indent == 0:
        return "\n\n" + "\n".join(lines) + "\n\n" if lines else ""
    return "\n".join(lines)


def _node_to_markdown(
    node: _DOMNode | str,
    base_url: str,
    *,
    prune: bool,
    inside_article: bool,
    tables_out: list[dict[str, Any]],
) -> str:
    if isinstance(node, str):
        return re.sub(r"[ \t\r\n]+", " ", node)

    if node.tag in _DROP_ALWAYS_TAGS:
        return ""
    if prune and _is_boilerplate_node(node, inside_article=inside_article):
        return ""
    if prune and not inside_article and _should_prune_link_cluster(node):
        return ""

    t = node.tag
    now_article = inside_article or t in ("article", "main") or node.attr("role").lower() == "main"

    if t in ("h1", "h2", "h3", "h4", "h5", "h6"):
        lvl = int(t[1])
        txt = re.sub(r"\s+", " ", _inline_md(node, base_url)).strip()
        return f"\n\n{'#' * lvl} {txt}\n\n" if txt else ""

    if t == "pre":
        lang = ""
        code_text = ""
        for ch in node.iter_nodes():
            if ch.tag == "code":
                cls = ch.attr("class")
                m = re.search(r"(?:language-|lang-)([A-Za-z0-9_+-]+)", cls)
                if m:
                    lang = m.group(1)
                code_text = ch.full_text().strip("\n")
                break
        if not code_text:
            code_text = node.full_text().strip("\n")
        return f"\n\n```{lang}\n{code_text}\n```\n\n" if code_text else ""

    if t == "table":
        md_tbl, tbl_obj = _compile_table(node, base_url)
        if tbl_obj is not None:
            tables_out.append(tbl_obj)
        return md_tbl

    if t in ("ul", "ol"):
        return _compile_list(node, base_url)

    if t == "blockquote":
        inner = "".join(
            _node_to_markdown(ch, base_url, prune=prune, inside_article=now_article, tables_out=tables_out)
            for ch in node.children
        ).strip()
        if not inner:
            return ""
        quoted = "\n".join(f"> {line}" for line in inner.splitlines())
        return f"\n\n{quoted}\n\n"

    if t == "hr":
        return "\n\n---\n\n"

    if t in ("p", "dt", "dd", "figcaption"):
        txt = re.sub(r"[ \t]+", " ", "".join(_inline_md(ch, base_url) for ch in node.children)).strip()
        return f"\n\n{txt}\n\n" if txt else ""

    if t in ("a", "strong", "b", "em", "i", "code", "img", "span"):
        return _inline_md(node, base_url)

    parts = [
        _node_to_markdown(ch, base_url, prune=prune, inside_article=now_article, tables_out=tables_out)
        for ch in node.children
    ]
    joined = "".join(parts)
    if t in ("div", "section", "article", "main", "header"):
        return f"\n{joined}\n"
    return joined


def extract_html_structured(
    html_text: str,
    base_url: str,
    *,
    prune: bool = True,
    selector: str | None = None,
) -> dict[str, Any]:
    """Extracts metadata, JSON-LD, links, tables, headings, and clean GFM Markdown from HTML."""
    builder = _DOMBuilder()
    builder.feed(html_text)
    builder.close()
    doc = builder.root

    title = ""
    meta: dict[str, str] = {}
    og: dict[str, str] = {}
    json_ld: list[Any] = []
    canonical_url = ""
    alternate_md_url = ""
    feed_urls: list[str] = []
    lang = ""

    for n in doc.iter_nodes():
        if n.tag == "html" and n.attr("lang"):
            lang = n.attr("lang")
        elif n.tag == "title" and not title:
            title = re.sub(r"\s+", " ", n.full_text()).strip()
        elif n.tag == "meta":
            name = n.attr("name").lower()
            prop = n.attr("property").lower()
            content = n.attr("content").strip()
            if content:
                if name:
                    meta[name] = content
                if prop.startswith("og:"):
                    og[prop] = content
        elif n.tag == "link":
            rel = n.attr("rel").lower()
            href = n.attr("href").strip()
            ltype = n.attr("type").lower()
            if href:
                abs_href = urljoin(base_url, href)
                if "canonical" in rel and not canonical_url:
                    canonical_url = abs_href
                elif "alternate" in rel and ("markdown" in ltype or href.endswith(".md")) and not alternate_md_url:
                    alternate_md_url = abs_href
                elif "alternate" in rel and ("rss" in ltype or "atom" in ltype):
                    feed_urls.append(abs_href)
        elif n.tag == "script" and "ld+json" in n.attr("type").lower():
            raw_json = n.full_text().strip()
            if raw_json:
                try:
                    json_ld.append(json.loads(raw_json))
                except json.JSONDecodeError:
                    pass

    # Extract categorized links from content / full page
    base_host = urlparse(base_url).netloc.lower()
    internal_links: list[dict[str, str]] = []
    external_links: list[dict[str, str]] = []
    seen_hrefs: set[str] = set()
    for n in doc.iter_nodes():
        if n.tag == "a":
            href = n.attr("href").strip()
            if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
                continue
            abs_u = normalize_url(urljoin(base_url, href))
            if abs_u in seen_hrefs:
                continue
            seen_hrefs.add(abs_u)
            anchor = re.sub(r"\s+", " ", n.full_text()).strip()
            link_item = {"url": abs_u, "text": anchor[:120]}
            if urlparse(abs_u).netloc.lower() == base_host:
                internal_links.append(link_item)
            else:
                external_links.append(link_item)

    # Choose target root subtree
    target_nodes: list[_DOMNode] = []
    if selector:
        target_nodes = [n for n in doc.iter_nodes() if _match_simple_selector(n, selector)]
    if not target_nodes and prune:
        main_candidates = [
            n for n in doc.iter_nodes()
            if n.tag in ("main", "article") or n.attr("role").lower() == "main"
        ]
        # Prefer top-most main/article with real content (> 80 chars)
        for cand in main_candidates:
            if len(cand.full_text().strip()) >= 80:
                target_nodes = [cand]
                break
    if not target_nodes:
        bodies = [n for n in doc.iter_nodes() if n.tag == "body"]
        target_nodes = bodies if bodies else [doc]

    tables: list[dict[str, Any]] = []
    md_parts = [
        _node_to_markdown(
            n,
            base_url,
            prune=prune,
            inside_article=n.tag in ("main", "article") or n.attr("role").lower() == "main",
            tables_out=tables,
        )
        for n in target_nodes
    ]
    raw_md = "\n".join(md_parts)
    # Collapse excessive newlines while preserving fenced code formatting
    markdown = re.sub(r"\n{3,}", "\n\n", raw_md).strip()

    headings: list[dict[str, Any]] = []
    for line in markdown.splitlines():
        hm = re.match(r"^(#{1,6})\s+(.+)$", line)
        if hm:
            headings.append({"level": len(hm.group(1)), "text": hm.group(2).strip()})

    metadata = {
        "title": title or og.get("og:title", ""),
        "description": meta.get("description") or og.get("og:description", ""),
        "author": meta.get("author") or og.get("og:author", ""),
        "published_time": og.get("article:published_time") or meta.get("date", ""),
        "canonical_url": canonical_url or base_url,
        "language": lang,
        "alternate_md_url": alternate_md_url,
        "feed_urls": feed_urls,
        "open_graph": og,
    }

    return {
        "title": metadata["title"],
        "metadata": metadata,
        "json_ld": json_ld,
        "headings": headings,
        "tables": tables,
        "markdown": markdown,
        "internal_links": internal_links,
        "external_links": external_links,
    }


# ---------------------------------------------------------------------------
# Heading-Breadcrumb Chunker + Pure-Python Okapi BM25 Fit-Markdown Ranker
# ---------------------------------------------------------------------------


def chunk_markdown_sections(markdown: str) -> list[dict[str, Any]]:
    """Splits Markdown into heading-anchored chunks with hierarchical breadcrumbs."""
    if not markdown.strip():
        return []

    sections: list[dict[str, Any]] = []
    heading_stack: list[tuple[int, str]] = []
    cur_lines: list[str] = []
    cur_breadcrumb = "Document"

    def _flush() -> None:
        text = "\n".join(cur_lines).strip()
        if text:
            sections.append({
                "breadcrumb": cur_breadcrumb,
                "text": text,
                "word_count": len(text.split()),
                "estimated_tokens": _est_tokens(text),
            })

    in_code = False
    for line in markdown.splitlines():
        if line.strip().startswith("```"):
            in_code = not in_code
        hm = None if in_code else re.match(r"^(#{1,6})\s+(.+)$", line)
        if hm:
            _flush()
            cur_lines = [line]
            lvl = len(hm.group(1))
            heading_text = hm.group(2).strip()
            heading_stack = [(l, h) for l, h in heading_stack if l < lvl]
            heading_stack.append((lvl, heading_text))
            cur_breadcrumb = " > ".join(h for _, h in heading_stack)
        else:
            cur_lines.append(line)

    _flush()
    return sections


def rank_fit_markdown(
    markdown: str,
    query: str = "",
    *,
    max_chars: int = 0,
    top_k: int = 0,
) -> tuple[str, list[dict[str, Any]]]:
    """Ranks chunks using Okapi BM25 when `query` is set and produces token-tight `fit_markdown`."""
    chunks = chunk_markdown_sections(markdown)
    if not chunks:
        return "", []

    q_terms = _tokens(query)
    if q_terms:
        N = len(chunks)
        doc_tokens = [_tokens(c["breadcrumb"] + " " + c["text"]) for c in chunks]
        avg_dl = sum(len(dt) for dt in doc_tokens) / max(1, N)
        df: dict[str, int] = {}
        for dt in doc_tokens:
            for term in set(dt):
                df[term] = df.get(term, 0) + 1

        k1, b = 1.5, 0.75
        q_lower = query.strip().lower()
        for idx, (chunk, dt) in enumerate(zip(chunks, doc_tokens)):
            dl = len(dt)
            freq: dict[str, int] = {}
            for t in dt:
                freq[t] = freq.get(t, 0) + 1
            score = 0.0
            for qt in q_terms:
                tf = freq.get(qt, 0)
                if tf == 0:
                    continue
                n_qi = df.get(qt, 0)
                idf = math.log((N - n_qi + 0.5) / (n_qi + 0.5) + 1.0)
                denom = tf + k1 * (1.0 - b + b * (dl / max(1.0, avg_dl)))
                score += idf * ((tf * (k1 + 1.0)) / max(1e-9, denom))
            # Exact phrase & heading relevance boost
            if q_lower in chunk["text"].lower():
                score += 2.5
            if any(qt in _tokens(chunk["breadcrumb"]) for qt in q_terms):
                score += 1.25
            # Tie-breaker slightly favors earlier document position
            chunk["score"] = round(score, 4)
            chunk["_pos"] = idx

        ranked = sorted(chunks, key=lambda c: (-c["score"], c["_pos"]))
        for c in ranked:
            c.pop("_pos", None)
    else:
        for c in chunks:
            c["score"] = 1.0
        ranked = chunks

    selected = ranked[:top_k] if top_k > 0 else ranked
    out_parts: list[str] = []
    used = 0
    for c in selected:
        t = c["text"]
        if max_chars > 0 and used + len(t) > max_chars:
            rem = max_chars - used
            if rem > 120:
                out_parts.append(t[:rem].rstrip() + "\n[... truncated]")
            break
        out_parts.append(t)
        used += len(t) + 2

    return "\n\n".join(out_parts).strip(), ranked


# ---------------------------------------------------------------------------
# PDF, Transport & Cache Layer
# ---------------------------------------------------------------------------


def _extract_pdf_bytes(raw_bytes: bytes) -> str:
    try:
        import pymupdf  # type: ignore

        doc = pymupdf.open(stream=raw_bytes, filetype="pdf")
        pages = [f"## Page {i + 1}\n\n{page.get_text('text').strip()}" for i, page in enumerate(doc)]
        doc.close()
        return "\n\n".join(p for p in pages if p.strip())
    except ImportError:
        pass
    try:
        from pypdf import PdfReader  # type: ignore

        reader = PdfReader(io.BytesIO(raw_bytes))
        pages = [f"## Page {i + 1}\n\n{(p.extract_text() or '').strip()}" for i, p in enumerate(reader.pages)]
        return "\n\n".join(p for p in pages if p.strip())
    except ImportError:
        return "[PDF content detected, but neither pymupdf nor pypdf is installed.]"


def _decode_bytes_with_charset(raw_bytes: bytes, content_type: str = "") -> str:
    """Decodes HTTP response bytes honoring Content-Type or HTML meta charset safely."""
    charset = ""
    if content_type:
        m = re.search(r"""charset\s*=\s*["']?([A-Za-z0-9._-]+)""", content_type, re.IGNORECASE)
        if m:
            charset = m.group(1).strip()
    if not charset:
        head = raw_bytes[:2048].decode("ascii", errors="ignore")
        m_meta = re.search(
            r"""<meta[^>]+charset\s*=\s*["']?([A-Za-z0-9._-]+)""",
            head,
            re.IGNORECASE,
        )
        if m_meta:
            charset = m_meta.group(1).strip()
    if charset:
        try:
            return raw_bytes.decode(charset, errors="replace")
        except LookupError:
            pass
    return raw_bytes.decode("utf-8", errors="replace")


class _ResearchCache:
    """Thread-safe SQLite disk cache storing ETag, Last-Modified, and structured responses."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._lock = threading.Lock()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._open() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS pages (
                    url TEXT PRIMARY KEY,
                    etag TEXT,
                    last_modified TEXT,
                    fetched_at REAL,
                    payload_json TEXT
                )
                """
            )

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.execute("PRAGMA busy_timeout=10000")
        return conn

    @contextmanager
    def _open(self):
        with self._lock:
            conn = self._connect()
            try:
                with conn:
                    yield conn
            finally:
                conn.close()

    def get(self, url: str) -> tuple[str | None, str | None, float, dict[str, Any] | None]:
        with self._open() as conn:
            row = conn.execute(
                "SELECT etag, last_modified, fetched_at, payload_json FROM pages WHERE url = ?",
                (url,),
            ).fetchone()
        if not row:
            return None, None, 0.0, None
        etag, lm, fetched_at, raw_json = row
        try:
            payload = json.loads(raw_json) if raw_json else None
        except Exception:
            payload = None
        return etag, lm, float(fetched_at or 0.0), payload

    def set(self, url: str, etag: str | None, last_modified: str | None, payload: dict[str, Any]) -> None:
        with self._open() as conn:
            conn.execute(
                """
                INSERT INTO pages(url, etag, last_modified, fetched_at, payload_json)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(url) DO UPDATE SET
                    etag=excluded.etag,
                    last_modified=excluded.last_modified,
                    fetched_at=excluded.fetched_at,
                    payload_json=excluded.payload_json
                """,
                (url, etag or "", last_modified or "", time.time(), json.dumps(payload)),
            )

    def stats(self) -> dict[str, Any]:
        with self._open() as conn:
            cnt = conn.execute("SELECT COUNT(*) FROM pages").fetchone()[0]
        size_kb = round(self.db_path.stat().st_size / 1024, 2) if self.db_path.is_file() else 0.0
        return {"entries": int(cnt), "db_path": str(self.db_path), "size_kb": size_kb}

    def clear(self) -> None:
        with self._open() as conn:
            conn.execute("DELETE FROM pages")


_CACHE_REGISTRY_LOCK = threading.Lock()
_CACHE_REGISTRY: dict[Path, _ResearchCache] = {}


def _get_cache(db_path: Path) -> _ResearchCache:
    """Returns a shared thread-safe _ResearchCache instance keyed by resolved db path."""
    resolved = db_path.resolve()
    with _CACHE_REGISTRY_LOCK:
        inst = _CACHE_REGISTRY.get(resolved)
        if inst is None or not resolved.exists():
            inst = _ResearchCache(resolved)
            _CACHE_REGISTRY[resolved] = inst
        return inst


def _detect_challenge_or_auth(status: int, final_url: str, body_text: str) -> str | None:
    lower = body_text[:12000].lower()
    if status == 429:
        return "rate_limited"
    if status == 401 or (status == 403 and any(m in lower for m in ("login", "sign in", "unauthorized"))):
        return "auth_required"
    if any(m in lower for m in _CHALLENGE_MARKERS) and status in (403, 429, 503):
        return "blocked_challenge"
    if "cf-turnstile" in lower or "g-recaptcha" in lower or "hcaptcha" in lower:
        if len(re.sub(r"<[^>]+>", " ", lower).split()) < 150:
            return "blocked_challenge"
    return None


def _is_spa_shell(raw_html: str, extracted_md: str) -> bool:
    if len(extracted_md.strip()) >= 220:
        return False
    lower = raw_html[:25000].lower()
    return any(marker in lower for marker in _SPA_MARKERS)


def _fetch_http_fast(
    url: str,
    *,
    timeout: float = 20.0,
    prefer_md: bool = False,
    etag: str | None = None,
    last_modified: str | None = None,
) -> tuple[int, str, dict[str, str], bytes, str]:
    headers = {
        "User-Agent": DEFAULT_UA,
        "Accept": (
            "text/markdown, text/plain;q=0.95, text/html;q=0.9, application/xhtml+xml;q=0.8, */*;q=0.5"
            if prefer_md
            else "text/html,application/xhtml+xml,application/xml;q=0.9,text/markdown;q=0.8,*/*;q=0.7"
        ),
        "Accept-Encoding": "gzip, deflate",
    }
    if etag:
        headers["If-None-Match"] = etag
    if last_modified:
        headers["If-Modified-Since"] = last_modified

    try:
        import httpx  # type: ignore

        try:
            with httpx.Client(http2=True, follow_redirects=True, timeout=timeout) as client:
                resp = client.get(url, headers=headers)
                resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                return resp.status_code, str(resp.url), resp_headers, resp.content, "httpx"
        except Exception:
            with httpx.Client(http2=False, follow_redirects=True, timeout=timeout) as client:
                resp = client.get(url, headers=headers)
                resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                return resp.status_code, str(resp.url), resp_headers, resp.content, "httpx"
    except ImportError:
        pass

    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            final_url = resp.geturl()
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            raw = resp.read()
    except urllib.error.HTTPError as e:
        status = e.code
        final_url = e.geturl() or url
        resp_headers = {k.lower(): v for k, v in (e.headers.items() if e.headers else [])}
        raw = e.read() if hasattr(e, "read") else b""

    if resp_headers.get("content-encoding", "").lower() == "gzip" and raw:
        try:
            raw = gzip.decompress(raw)
        except Exception:
            pass
    return status, final_url, resp_headers, raw, "urllib"


def _discover_playwright_executables() -> list[Path]:
    """Finds installed Playwright Chromium / headless-shell binaries across version skew."""
    candidates: list[Path] = []
    roots: list[Path] = []
    env_dir = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    if env_dir and env_dir != "0":
        roots.append(Path(env_dir))
    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA")
        if local_app:
            roots.append(Path(local_app) / "ms-playwright")
        roots.append(Path.home() / "AppData" / "Local" / "ms-playwright")
    elif sys.platform == "darwin":
        roots.append(Path.home() / "Library" / "Caches" / "ms-playwright")
    else:
        roots.append(Path.home() / ".cache" / "ms-playwright")

    exe_names = (
        "chrome-headless-shell.exe",
        "chrome.exe",
        "chrome-headless-shell",
        "chrome",
        "headless_shell",
    )
    seen_dirs: set[Path] = set()
    for base in roots:
        if not base.is_dir():
            continue
        resolved_base = base.resolve()
        if resolved_base in seen_dirs:
            continue
        seen_dirs.add(resolved_base)
        # Prefer headless-shell first, newest revision number first
        rev_dirs = sorted(
            [
                d
                for d in resolved_base.iterdir()
                if d.is_dir() and d.name.startswith(("chromium_headless_shell-", "chromium-"))
            ],
            key=lambda d: (
                0 if d.name.startswith("chromium_headless_shell-") else 1,
                -int(m.group(1)) if (m := re.search(r"-(\d+)$", d.name)) else 0,
            ),
        )
        for rev_dir in rev_dirs:
            for sub in rev_dir.iterdir():
                if not sub.is_dir():
                    continue
                for ename in exe_names:
                    exe = sub / ename
                    if exe.is_file():
                        candidates.append(exe)
                        break
    return candidates


def _launch_playwright_browser(p: Any):
    """Launches headless Chromium with resilient fallback across cached revisions & OS channels."""
    last_exc: Exception | None = None
    try:
        return p.chromium.launch(headless=True)
    except Exception as exc:
        last_exc = exc

    for exe in _discover_playwright_executables():
        try:
            return p.chromium.launch(headless=True, executable_path=str(exe))
        except Exception as exc:
            last_exc = exc

    for channel in ("msedge", "chrome"):
        try:
            return p.chromium.launch(headless=True, channel=channel)
        except Exception as exc:
            last_exc = exc

    if last_exc is not None:
        raise last_exc
    raise RuntimeError("No Playwright Chromium executable available.")


def _fetch_browser_playwright(
    url: str,
    *,
    timeout_ms: int = 25000,
    wait_for: str | None = None,
    scroll: bool = False,
) -> tuple[int, str, dict[str, str], bytes, str]:
    from playwright.sync_api import sync_playwright  # type: ignore

    with sync_playwright() as p:
        browser = _launch_playwright_browser(p)
        try:
            context = browser.new_context(user_agent=DEFAULT_UA)
            page = context.new_page()

            def _route_filter(route):
                if route.request.resource_type in ("image", "media", "font"):
                    return route.abort()
                return route.continue_()

            page.route("**/*", _route_filter)
            resp = page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            try:
                page.wait_for_load_state("networkidle", timeout=min(6000, timeout_ms))
            except Exception:
                pass
            if wait_for:
                page.wait_for_selector(wait_for, timeout=min(10000, timeout_ms))
            if scroll:
                for _ in range(3):
                    page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                    page.wait_for_timeout(450)
            html = page.content()
            final_url = page.url
            status = resp.status if resp else 200
            return status, final_url, {"content-type": "text/html; charset=utf-8"}, html.encode("utf-8"), "playwright"
        finally:
            browser.close()


def scrape_url(
    url: str,
    *,
    query: str = "",
    engine: str = "auto",
    render: bool = False,
    wait_for: str | None = None,
    scroll: bool = False,
    selector: str | None = None,
    prefer_md: bool = False,
    prune: bool = True,
    max_chars: int = 0,
    top_k: int = 0,
    timeout: float = 20.0,
    cache_path: str | Path | None = DEFAULT_CACHE_PATH,
    cache_ttl: int = 3600,
    no_cache: bool = False,
) -> dict[str, Any]:
    """Fetches and extracts structured research output + BM25 fit_markdown from a URL."""
    t0 = time.perf_counter()
    norm_u = normalize_url(url)

    cache: _ResearchCache | None = None
    cached_etag: str | None = None
    cached_lm: str | None = None
    if not no_cache and cache_path:
        cache = _get_cache(Path(cache_path))
        cached_etag, cached_lm, fetched_at, cached_payload = cache.get(norm_u)
        if cached_payload and not render and (cache_ttl <= 0 or (time.time() - fetched_at) < cache_ttl):
            out = dict(cached_payload)
            out["cached"] = True
            fit_md, ranked = rank_fit_markdown(out.get("markdown", ""), query=query, max_chars=max_chars, top_k=top_k)
            out["fit_markdown"] = fit_md
            out["chunks"] = ranked
            return out

    use_browser = render or engine == "browser"
    status = 0
    final_url = norm_u
    headers: dict[str, str] = {}
    raw_bytes = b""
    used_engine = engine

    try:
        if use_browser:
            status, final_url, headers, raw_bytes, used_engine = _fetch_browser_playwright(
                norm_u, timeout_ms=int(timeout * 1000), wait_for=wait_for, scroll=scroll
            )
        else:
            status, final_url, headers, raw_bytes, used_engine = _fetch_http_fast(
                norm_u,
                timeout=timeout,
                prefer_md=prefer_md,
                etag=cached_etag,
                last_modified=cached_lm,
            )
            if status == 304 and cache is not None:
                _, _, _, cached_payload = cache.get(norm_u)
                if cached_payload:
                    out = dict(cached_payload)
                    out["cached"] = True
                    cache.set(norm_u, cached_etag, cached_lm, cached_payload)
                    fit_md, ranked = rank_fit_markdown(out.get("markdown", ""), query=query, max_chars=max_chars, top_k=top_k)
                    out["fit_markdown"] = fit_md
                    out["chunks"] = ranked
                    return out
    except Exception as exc:
        return {
            "url": norm_u,
            "final_url": norm_u,
            "status": "error",
            "http_status": status,
            "error": str(exc),
            "engine": used_engine,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
        }

    ctype = headers.get("content-type", "").lower()

    # Handle PDF directly
    if "application/pdf" in ctype or norm_u.lower().endswith(".pdf"):
        md_pdf = _extract_pdf_bytes(raw_bytes)
        fit_md, ranked = rank_fit_markdown(md_pdf, query=query, max_chars=max_chars, top_k=top_k)
        result = {
            "url": norm_u,
            "final_url": final_url,
            "status": "ok" if status < 400 else "error",
            "http_status": status,
            "content_type": ctype,
            "engine": f"{used_engine}+pdf",
            "title": Path(urlparse(final_url).path).name,
            "metadata": {"canonical_url": final_url},
            "json_ld": [],
            "headings": [],
            "tables": [],
            "markdown": md_pdf,
            "fit_markdown": fit_md,
            "chunks": ranked,
            "internal_links": [],
            "external_links": [],
            "word_count": len(md_pdf.split()),
            "estimated_tokens": _est_tokens(md_pdf),
            "content_hash": hashlib.sha256(md_pdf.encode("utf-8")).hexdigest()[:16],
            "cached": False,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
        }
        return result

    body_text = _decode_bytes_with_charset(raw_bytes, headers.get("content-type", ""))

    # Fail closed on anti-bot / auth / rate-limit walls without bypassing
    block_reason = _detect_challenge_or_auth(status, final_url, body_text)
    if block_reason:
        return {
            "url": norm_u,
            "final_url": final_url,
            "status": block_reason,
            "http_status": status,
            "content_type": ctype,
            "engine": used_engine,
            "error": f"Request gated ({block_reason}, HTTP {status}). Manual access or permitted credentials required.",
            "cached": False,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
        }

    if status >= 400:
        return {
            "url": norm_u,
            "final_url": final_url,
            "status": "http_error",
            "http_status": status,
            "content_type": ctype,
            "engine": used_engine,
            "error": f"HTTP {status}",
            "cached": False,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
        }

    # Native Markdown or Plain Text response
    if "text/markdown" in ctype or "text/plain" in ctype or final_url.lower().endswith(".md"):
        fit_md, ranked = rank_fit_markdown(body_text, query=query, max_chars=max_chars, top_k=top_k)
        result = {
            "url": norm_u,
            "final_url": final_url,
            "status": "ok",
            "http_status": status,
            "content_type": ctype,
            "engine": f"{used_engine}+native_md",
            "title": "",
            "metadata": {"canonical_url": final_url},
            "json_ld": [],
            "headings": [
                {"level": len(m.group(1)), "text": m.group(2).strip()}
                for m in re.finditer(r"^(#{1,6})\s+(.+)$", body_text, re.MULTILINE)
            ],
            "tables": [],
            "markdown": body_text.strip(),
            "fit_markdown": fit_md,
            "chunks": ranked,
            "internal_links": [],
            "external_links": [],
            "word_count": len(body_text.split()),
            "estimated_tokens": _est_tokens(body_text),
            "content_hash": hashlib.sha256(body_text.encode("utf-8")).hexdigest()[:16],
            "cached": False,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
        }
        if cache is not None:
            cache.set(norm_u, headers.get("etag"), headers.get("last-modified"), result)
        return result

    # JSON response
    if "application/json" in ctype or body_text.lstrip().startswith(("{", "[")):
        try:
            parsed_json = json.loads(body_text)
            pretty = "```json\n" + json.dumps(parsed_json, indent=2) + "\n```"
            return {
                "url": norm_u,
                "final_url": final_url,
                "status": "ok",
                "http_status": status,
                "content_type": ctype,
                "engine": used_engine,
                "title": final_url,
                "metadata": {"canonical_url": final_url},
                "json_ld": [parsed_json] if isinstance(parsed_json, dict) else [],
                "headings": [],
                "tables": [],
                "markdown": pretty,
                "fit_markdown": pretty[:max_chars] if max_chars > 0 else pretty,
                "chunks": [{"breadcrumb": "JSON", "text": pretty, "score": 1.0}],
                "internal_links": [],
                "external_links": [],
                "word_count": len(pretty.split()),
                "estimated_tokens": _est_tokens(pretty),
                "content_hash": hashlib.sha256(pretty.encode("utf-8")).hexdigest()[:16],
                "cached": False,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
            }
        except Exception:
            pass

    extracted = extract_html_structured(body_text, final_url, prune=prune, selector=selector)

    # Prefer native Markdown mirror if server advertises <link rel="alternate" type="text/markdown">
    alt_md = extracted["metadata"].get("alternate_md_url")
    if prefer_md and alt_md and alt_md != final_url:
        md_res = scrape_url(
            alt_md,
            query=query,
            engine="fast",
            prefer_md=False,
            max_chars=max_chars,
            top_k=top_k,
            timeout=timeout,
            cache_path=cache_path,
            cache_ttl=cache_ttl,
            no_cache=no_cache,
        )
        if md_res.get("status") == "ok":
            md_res["source_html_url"] = final_url
            return md_res

    # Optional Trafilatura upgrade when explicitly requested & installed
    if engine == "trafilatura":
        try:
            import trafilatura  # type: ignore

            tr_md = trafilatura.extract(body_text, output_format="markdown", include_tables=True, include_links=True)
            if tr_md:
                extracted["markdown"] = tr_md
                used_engine = f"{used_engine}+trafilatura"
        except ImportError:
            pass

    # Auto-escalate to headless Chromium only when static HTML is an empty JS SPA shell
    if engine == "auto" and not use_browser and _is_spa_shell(body_text, extracted["markdown"]):
        try:
            b_status, b_url, _, b_bytes, b_eng = _fetch_browser_playwright(
                final_url, timeout_ms=int(timeout * 1000), wait_for=wait_for, scroll=scroll
            )
            if b_status < 400 and b_bytes:
                b_html = b_bytes.decode("utf-8", errors="replace")
                if not _detect_challenge_or_auth(b_status, b_url, b_html):
                    extracted = extract_html_structured(b_html, b_url, prune=prune, selector=selector)
                    final_url = b_url
                    used_engine = b_eng
        except Exception:
            pass

    fit_md, ranked = rank_fit_markdown(extracted["markdown"], query=query, max_chars=max_chars, top_k=top_k)

    result = {
        "url": norm_u,
        "final_url": final_url,
        "status": "ok",
        "http_status": status,
        "content_type": ctype,
        "engine": used_engine,
        "title": extracted["title"],
        "metadata": extracted["metadata"],
        "json_ld": extracted["json_ld"],
        "headings": extracted["headings"],
        "tables": extracted["tables"],
        "markdown": extracted["markdown"],
        "fit_markdown": fit_md,
        "chunks": ranked,
        "internal_links": extracted["internal_links"],
        "external_links": extracted["external_links"],
        "word_count": len(extracted["markdown"].split()),
        "estimated_tokens": _est_tokens(extracted["markdown"]),
        "content_hash": hashlib.sha256(extracted["markdown"].encode("utf-8")).hexdigest()[:16],
        "cached": False,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
    }

    if cache is not None:
        cache.set(norm_u, headers.get("etag"), headers.get("last-modified"), result)

    return result


# ---------------------------------------------------------------------------
# Discovery (robots.txt, llms.txt, XML Sitemaps, RSS/Atom) & Research Crawler
# ---------------------------------------------------------------------------


def _parse_sitemap_xml(
    sitemap_url: str,
    *,
    timeout: float = 15.0,
    since: str | None = None,
    max_depth: int = 3,
) -> list[dict[str, str]]:
    if max_depth <= 0:
        return []
    status, _, headers, raw, _ = _fetch_http_fast(sitemap_url, timeout=timeout)
    if status >= 400 or not raw:
        return []
    if sitemap_url.endswith(".gz") or "gzip" in headers.get("content-type", "").lower():
        try:
            raw = gzip.decompress(raw)
        except Exception:
            pass
    try:
        root = ET.fromstring(raw.decode("utf-8", errors="replace"))
    except ET.ParseError:
        return []

    tag_name = root.tag.split("}")[-1].lower()
    results: list[dict[str, str]] = []
    if tag_name == "sitemapindex":
        for child in root:
            loc = ""
            for elem in child:
                if elem.tag.split("}")[-1].lower() == "loc" and elem.text:
                    loc = elem.text.strip()
                    break
            if loc:
                results.extend(_parse_sitemap_xml(loc, timeout=timeout, since=since, max_depth=max_depth - 1))
    elif tag_name == "urlset":
        for child in root:
            loc = ""
            lastmod = ""
            for elem in child:
                sub = elem.tag.split("}")[-1].lower()
                if sub == "loc" and elem.text:
                    loc = normalize_url(elem.text.strip())
                elif sub == "lastmod" and elem.text:
                    lastmod = elem.text.strip()
            if loc and (not since or not lastmod or lastmod >= since):
                results.append({"url": loc, "lastmod": lastmod})
    elif tag_name in ("rss", "feed"):
        for item in root.iter():
            t = item.tag.split("}")[-1].lower()
            if t == "link":
                href = item.attrib.get("href") or (item.text.strip() if item.text else "")
                if href.startswith("http"):
                    results.append({"url": normalize_url(href), "lastmod": ""})
    return results


def discover_site(
    url: str,
    *,
    include: str | None = None,
    exclude: str | None = None,
    since: str | None = None,
    limit: int = 250,
    timeout: float = 15.0,
) -> dict[str, Any]:
    """Discovers robots.txt, llms.txt, sitemaps, and prioritized URLs for a target site."""
    parsed = urlparse(normalize_url(url))
    origin = f"{parsed.scheme}://{parsed.netloc}"

    robots_url = f"{origin}/robots.txt"
    r_status, _, _, r_raw, _ = _fetch_http_fast(robots_url, timeout=timeout)
    robots_text = r_raw.decode("utf-8", errors="replace") if r_status < 400 else ""
    sitemaps: list[str] = []
    for line in robots_text.splitlines():
        if line.lower().startswith("sitemap:"):
            sm = line.split(":", 1)[1].strip()
            if sm:
                sitemaps.append(urljoin(origin, sm))
    if not sitemaps:
        sitemaps.append(f"{origin}/sitemap.xml")

    llms_info: dict[str, Any] = {"found": False, "url": f"{origin}/llms.txt", "links": []}
    for candidate in (f"{origin}/llms.txt", f"{origin}/llms-full.txt"):
        l_status, _, _, l_raw, _ = _fetch_http_fast(candidate, timeout=timeout)
        if l_status == 200 and l_raw:
            l_txt = l_raw.decode("utf-8", errors="replace")
            if "<html" not in l_txt[:300].lower():
                llms_info = {
                    "found": True,
                    "url": candidate,
                    "preview": l_txt[:1000],
                    "links": [
                        normalize_url(urljoin(origin, m.group(1)))
                        for m in re.finditer(r"\[[^\]]+\]\(([^)]+)\)", l_txt)
                    ],
                }
                break

    inc_re = re.compile(include) if include else None
    exc_re = re.compile(exclude) if exclude else None

    seen: set[str] = set()
    urls: list[str] = []
    for u in llms_info["links"]:
        if inc_re and not inc_re.search(u):
            continue
        if exc_re and exc_re.search(u):
            continue
        if u not in seen:
            seen.add(u)
            urls.append(u)

    for sm_url in sitemaps:
        for item in _parse_sitemap_xml(sm_url, timeout=timeout, since=since):
            u = item["url"]
            if inc_re and not inc_re.search(u):
                continue
            if exc_re and exc_re.search(u):
                continue
            if u not in seen:
                seen.add(u)
                urls.append(u)
                if len(urls) >= limit:
                    break
        if len(urls) >= limit:
            break

    return {
        "origin": origin,
        "robots_txt": {"url": robots_url, "found": r_status == 200},
        "llms_txt": llms_info,
        "sitemaps": sitemaps,
        "count": len(urls),
        "urls": urls[:limit],
    }


def _build_robot_parser(origin: str, timeout: float = 10.0) -> urllib.robotparser.RobotFileParser:
    rp = urllib.robotparser.RobotFileParser()
    robots_url = f"{origin}/robots.txt"
    status, _, _, raw, _ = _fetch_http_fast(robots_url, timeout=timeout)
    if status == 200 and raw:
        rp.parse(raw.decode("utf-8", errors="replace").splitlines())
    else:
        rp.allow_all = True
    return rp


def crawl_site(
    seed_url: str,
    *,
    max_pages: int = 15,
    max_depth: int = 2,
    concurrency: int = 4,
    delay: float = 0.25,
    include: str | None = None,
    exclude: str | None = None,
    query: str = "",
    allow_subdomains: bool = False,
    engine: str = "auto",
    render: bool = False,
    respect_robots: bool = True,
    out_dir: str | Path | None = None,
    cache_path: str | Path | None = DEFAULT_CACHE_PATH,
    cache_ttl: int = 3600,
    no_cache: bool = False,
) -> dict[str, Any]:
    """Bounded, robots-compliant concurrent research crawler with deduplication & dossier export."""
    seed = normalize_url(seed_url)
    parsed_seed = urlparse(seed)
    origin = f"{parsed_seed.scheme}://{parsed_seed.netloc}"
    seed_host = parsed_seed.netloc.lower()

    rp = _build_robot_parser(origin) if respect_robots else None
    inc_re = re.compile(include) if include else None
    exc_re = re.compile(exclude) if exclude else None
    q_terms = set(_tokens(query))

    def _allowed_url(u: str) -> bool:
        nu = normalize_url(u)
        p = urlparse(nu)
        if p.scheme not in ("http", "https"):
            return False
        host = p.netloc.lower()
        if allow_subdomains:
            root_dom = ".".join(seed_host.split(".")[-2:])
            if host != seed_host and not host.endswith("." + root_dom):
                return False
        elif host != seed_host:
            return False
        if inc_re and not inc_re.search(nu):
            return False
        if exc_re and exc_re.search(nu):
            return False
        if rp is not None and not rp.can_fetch(DEFAULT_UA, nu):
            return False
        return True

    def _link_priority(u: str, anchor: str) -> float:
        if not q_terms:
            return 0.0
        toks = set(_tokens(u + " " + anchor))
        return float(len(toks & q_terms))

    frontier: list[tuple[float, int, str]] = [(0.0, 0, seed)]
    visited_urls: set[str] = set()
    seen_hashes: set[str] = set()
    pages: list[dict[str, Any]] = []
    skipped_robots: list[str] = []

    while frontier and len(pages) < max_pages:
        # Sort by priority descending, depth ascending for query-guided BFS
        frontier.sort(key=lambda item: (-item[0], item[1]))
        batch: list[tuple[int, str]] = []
        while frontier and len(batch) < max(1, concurrency) and (len(pages) + len(batch)) < max_pages:
            _, depth, u = frontier.pop(0)
            nu = normalize_url(u)
            if nu in visited_urls:
                continue
            if rp is not None and not rp.can_fetch(DEFAULT_UA, nu):
                visited_urls.add(nu)
                skipped_robots.append(nu)
                continue
            if not _allowed_url(nu):
                visited_urls.add(nu)
                continue
            visited_urls.add(nu)
            batch.append((depth, nu))

        if not batch:
            break

        with ThreadPoolExecutor(max_workers=max(1, concurrency)) as pool:
            futs = {
                pool.submit(
                    scrape_url,
                    u,
                    query=query,
                    engine=engine,
                    render=render,
                    cache_path=cache_path,
                    cache_ttl=cache_ttl,
                    no_cache=no_cache,
                ): (depth, u)
                for depth, u in batch
            }
            for fut in as_completed(futs):
                depth, u = futs[fut]
                try:
                    res = fut.result()
                except Exception as exc:
                    pages.append({"url": u, "status": "error", "error": str(exc), "depth": depth})
                    continue

                if res.get("status") == "ok":
                    chash = res.get("content_hash", "")
                    if chash and chash in seen_hashes:
                        continue
                    if chash:
                        seen_hashes.add(chash)
                    res["depth"] = depth
                    pages.append(res)
                    if depth < max_depth:
                        for link in res.get("internal_links", []):
                            lu = link["url"]
                            if lu not in visited_urls and _allowed_url(lu):
                                frontier.append((_link_priority(lu, link.get("text", "")), depth + 1, lu))
                else:
                    res["depth"] = depth
                    pages.append(res)

        if delay > 0 and frontier and len(pages) < max_pages:
            time.sleep(delay)

    bundle: dict[str, Any] = {
        "seed_url": seed,
        "query": query,
        "pages_crawled": len(pages),
        "skipped_robots": skipped_robots,
        "pages": pages,
    }

    if out_dir:
        out_path = Path(out_dir)
        pages_dir = out_path / "pages"
        pages_dir.mkdir(parents=True, exist_ok=True)

        manifest_entries = []
        dossier_lines = [f"# Research Dossier: {seed}", ""]
        if query:
            dossier_lines.append(f"**Query:** `{query}`\n")

        for idx, p in enumerate(pages, 1):
            slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", urlparse(p["url"]).path.strip("/") or "index")[:60]
            md_file = pages_dir / f"{idx:03d}_{slug}.md"
            md_body = p.get("fit_markdown") or p.get("markdown") or f"_Status: {p.get('status')} ({p.get('error', '')})_"
            page_doc = f"# {p.get('title') or p['url']}\n\nSource: {p['url']}\n\n{md_body}\n"
            md_file.write_text(page_doc, encoding="utf-8")

            manifest_entries.append({
                "index": idx,
                "url": p["url"],
                "title": p.get("title", ""),
                "status": p.get("status"),
                "word_count": p.get("word_count", 0),
                "file": str(md_file.relative_to(out_path).as_posix()),
            })
            dossier_lines.append(f"## {idx}. {p.get('title') or p['url']}")
            dossier_lines.append(f"**Source:** {p['url']} | **Status:** `{p.get('status')}`\n")
            dossier_lines.append(md_body)
            dossier_lines.append("\n---\n")

        (out_path / "manifest.json").write_text(json.dumps(manifest_entries, indent=2), encoding="utf-8")
        (out_path / "dossier.md").write_text("\n".join(dossier_lines), encoding="utf-8")

    return bundle


# ---------------------------------------------------------------------------
# CLI Interface
# ---------------------------------------------------------------------------


def _format_markdown_report(results: list[dict[str, Any]]) -> str:
    blocks: list[str] = []
    for res in results:
        lines = [
            "---",
            f"url: {res.get('final_url') or res.get('url')}",
            f"status: {res.get('status')} (http={res.get('http_status', 0)}, engine={res.get('engine', '')})",
        ]
        if res.get("title"):
            lines.append(f"title: {res['title']}")
        lines.append(f"words: {res.get('word_count', 0)} | est_tokens: {res.get('estimated_tokens', 0)} | cached: {res.get('cached', False)}")
        lines.append("---\n")
        if res.get("status") == "ok":
            lines.append(res.get("fit_markdown") or res.get("markdown") or "")
        else:
            lines.append(f"Error: {res.get('error', res.get('status'))}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def main() -> None:
    _configure_stdio()
    parser = argparse.ArgumentParser(description="Universal Intensive Web Research & Scraping CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_fetch = sub.add_parser("fetch", help="Fetch and extract clean Markdown/JSON from 1 or more URLs")
    p_fetch.add_argument("urls", nargs="+", help="Target URL(s) to extract")
    p_fetch.add_argument("--query", default="", help="Rank sections with Okapi BM25 into token-tight fit_markdown")
    p_fetch.add_argument("--engine", choices=("auto", "fast", "browser", "trafilatura"), default="auto")
    p_fetch.add_argument("--render", action="store_true", help="Force Playwright JS browser rendering")
    p_fetch.add_argument("--wait-for", default=None, help="CSS selector to wait for in browser mode")
    p_fetch.add_argument("--scroll", action="store_true", help="Scroll page to trigger lazy content in browser mode")
    p_fetch.add_argument("--selector", default=None, help="CSS selector filter before Markdown conversion")
    p_fetch.add_argument("--prefer-md", action="store_true", help="Prefer native text/markdown alternates when offered")
    p_fetch.add_argument("--no-prune", action="store_true", help="Disable nav/footer boilerplate pruning")
    p_fetch.add_argument("--max-chars", type=int, default=0, help="Truncate fit_markdown neatly at N chars")
    p_fetch.add_argument("--top-k", type=int, default=0, help="Keep only top K ranked chunks")
    p_fetch.add_argument("--no-cache", action="store_true", help="Bypass local SQLite cache")
    p_fetch.add_argument("--cache-ttl", type=int, default=3600, help="Cache TTL seconds (default 3600)")
    p_fetch.add_argument("--format", choices=("markdown", "json", "chunks", "tables"), default="markdown")
    p_fetch.add_argument("--out", default=None, help="Write output to file path")

    p_disc = sub.add_parser("discover", help="Inspect robots.txt, llms.txt, and XML sitemaps for a site")
    p_disc.add_argument("url", help="Target site root URL")
    p_disc.add_argument("--include", default=None, help="Regex to include matching URLs")
    p_disc.add_argument("--exclude", default=None, help="Regex to exclude matching URLs")
    p_disc.add_argument("--since", default=None, help="Filter sitemap URLs modified on/after YYYY-MM-DD")
    p_disc.add_argument("--limit", type=int, default=250, help="Max URLs returned")

    p_crawl = sub.add_parser("crawl", help="Crawl site politely with robots.txt compliance & dossier export")
    p_crawl.add_argument("url", help="Seed URL to crawl")
    p_crawl.add_argument("--query", default="", help="Research query for link priority & BM25 ranking")
    p_crawl.add_argument("--max-pages", type=int, default=15)
    p_crawl.add_argument("--max-depth", type=int, default=2)
    p_crawl.add_argument("--concurrency", type=int, default=4)
    p_crawl.add_argument("--delay", type=float, default=0.25)
    p_crawl.add_argument("--include", default=None)
    p_crawl.add_argument("--exclude", default=None)
    p_crawl.add_argument("--allow-subdomains", action="store_true")
    p_crawl.add_argument("--render", action="store_true")
    p_crawl.add_argument("--no-cache", action="store_true")
    p_crawl.add_argument("--out", default=None, help="Output directory for manifest.json, dossier.md, and pages/")
    p_crawl.add_argument("--format", choices=("json", "markdown"), default="json")

    p_cache = sub.add_parser("cache", help="Inspect or clear the local SQLite research cache")
    p_cache.add_argument("--clear", action="store_true", help="Clear cached entries")

    args = parser.parse_args()

    if args.cmd == "cache":
        c = _get_cache(DEFAULT_CACHE_PATH)
        if args.clear:
            c.clear()
            print(json.dumps({"cleared": True, "db_path": str(DEFAULT_CACHE_PATH)}))
        else:
            print(json.dumps(c.stats(), indent=2))
        return

    if args.cmd == "discover":
        res = discover_site(args.url, include=args.include, exclude=args.exclude, since=args.since, limit=args.limit)
        print(json.dumps(res, indent=2))
        return

    if args.cmd == "crawl":
        res = crawl_site(
            args.url,
            max_pages=args.max_pages,
            max_depth=args.max_depth,
            concurrency=args.concurrency,
            delay=args.delay,
            include=args.include,
            exclude=args.exclude,
            query=args.query,
            allow_subdomains=args.allow_subdomains,
            render=args.render,
            out_dir=args.out,
            no_cache=args.no_cache,
        )
        if args.format == "markdown":
            print(_format_markdown_report(res["pages"]))
        else:
            print(json.dumps(res, indent=2))
        return

    # fetch subcommand
    results = [
        scrape_url(
            u,
            query=args.query,
            engine=args.engine,
            render=args.render,
            wait_for=args.wait_for,
            scroll=args.scroll,
            selector=args.selector,
            prefer_md=args.prefer_md,
            prune=not args.no_prune,
            max_chars=args.max_chars,
            top_k=args.top_k,
            no_cache=args.no_cache,
            cache_ttl=args.cache_ttl,
        )
        for u in args.urls
    ]

    if args.format == "json":
        rendered = json.dumps({"results": results}, indent=2)
    elif args.format == "chunks":
        rendered = json.dumps([{"url": r["url"], "chunks": r.get("chunks", [])} for r in results], indent=2)
    elif args.format == "tables":
        rendered = json.dumps([{"url": r["url"], "tables": r.get("tables", [])} for r in results], indent=2)
    else:
        rendered = _format_markdown_report(results)

    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(rendered, encoding="utf-8")
        print(f"Wrote research output -> {out_p} ({len(rendered)} chars)")
    else:
        print(rendered)


if __name__ == "__main__":
    main()
