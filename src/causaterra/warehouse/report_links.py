"""
causaterra.warehouse.report_links
`corporate_report_links` (`tier="scoped"`, `redistribution="fetch_only"`): finds the addresses of report PDFs on each firm's own website.
It lists candidates and **downloads no PDF**; a PDF you choose to download is recorded with `stage_report_pdf`.

Where it starts: the universe's `website` column, else the official website (P856) of the firm's `wikidata_qid` / `qid` on Wikidata.
It reads that page and follows links, on the same site only, whose address or text suggests investor, sustainability or report pages
(depth 2, at most `max_pages` pages per firm). PDF links (in `<a>` tags, or in data embedded in the page) whose address or name suggests CDP, climate, sustainability, TCFD or annual
reports are listed, wherever the file is hosted.

Crawl rules: `robots.txt` is obeyed (a host whose robots.txt answers 401 or 403 is not crawled, nor is one whose robots.txt cannot be
read); requests are at least `min_interval` seconds apart, or the site's Crawl-delay if longer; a 401, 403, 429 or bot-check page stops
that site at once (status `blocked`), is never retried within a run and is not worked around. Each site's own terms of use are not read
by this code: check them before relying on a site.

Each firm's result is saved as soon as it is done. A re-run skips finished firms and retries only `unreachable` ones (`refresh` redoes all).
"""

from __future__ import annotations

import gzip
import json
import re
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import pandas as pd

from causaterra.warehouse import http
from causaterra.warehouse.home import DataHome, write_table_file
from causaterra.warehouse.sources import SourceUnavailable, register_source
from causaterra.warehouse.spine import _RateLimited, _text, _universe_rows

QID_COLUMNS = ("wikidata_qid", "qid")
MAX_BYTES = 3_000_000
PAGE_WORDS = re.compile(r"sustainab|\besg\b|climate|\bcdp\b|investor|\bir\b|report|responsib|environment|annual|download|publication", re.I)
KINDS = (  # first match wins
    ("cdp", re.compile(r"(?<![a-z])cdp(?![a-z])|carbon disclosure", re.I)),
    ("climate", re.compile(r"climate|tcfd|net[ -]?zero|emissions", re.I)),
    ("sustainability", re.compile(r"sustainab|(?<![a-z])esg(?![a-z])|responsib|environment|non[ -]?financial", re.I)),
    ("annual", re.compile(r"(annual|integrated)[ -]?(report|accounts|review)", re.I)),
)
BOT_CHECK = re.compile(r"just a moment\.\.\.|cf-challenge|challenge-platform|captcha|are you a robot|access denied", re.I)
SKIP_PAGES = re.compile(r"conference|calendar|/news|contact|subscri|share-data|general-meeting|career|alert", re.I)
_EMBEDDED = re.compile(r'https?://[^"\'\s<>\\]+?\.pdf(?![\w])', re.I)
_NAME_KEYS = re.compile(r'"(?:originalFilename|filename|fileName|title)"\s*:\s*"([^"]{3,200})"')
_LABEL_KEYS = re.compile(r'"(?:label|linkText)"\s*:\s*"([^"]{3,200})"')
CANDIDATE_COLUMNS = ["firm_id", "pdf_url", "kind", "year_guess", "link_text", "found_on", "offsite"]
SITE_COLUMNS = ["firm_id", "website", "website_from", "status", "pages_read", "n_candidates"]


class _Links(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str]] = []
        self.base: str | None = None
        self._href: str | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = dict(attrs)
        if tag == "base" and a.get("href"):
            self.base = a["href"]
        elif tag == "a":
            self._flush()
            self._href, self._text = a.get("href"), [a.get("title") or a.get("aria-label") or ""]

    def handle_data(self, data: str) -> None:
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a":
            self._flush()

    def _flush(self) -> None:
        if self._href:
            self.links.append((self._href.strip(), " ".join(" ".join(self._text).split())[:200]))
        self._href = None


def parse_links(html: str, page_url: str) -> list[tuple[str, str]]:
    """`(absolute http(s) URL without fragment, link text)` for every `<a href>`, first occurrence only."""
    p = _Links()
    p.feed(html)
    p._flush()
    base = urllib.parse.urljoin(page_url, p.base) if p.base else page_url
    out: dict[str, str] = {}
    for href, text in p.links:
        try:
            url = urllib.parse.urldefrag(urllib.parse.urljoin(base, href))[0]
            if urllib.parse.urlsplit(url).scheme in ("http", "https"):
                out.setdefault(url, text)
        except ValueError:
            continue
    return list(out.items())


def embedded_pdfs(html: str) -> list[tuple[str, str]]:
    """`(URL, name)` for PDF addresses held in data inside the page (script JSON) rather than in `<a>` tags. The name is the file name or
    title written just before the address in the same object, plus the label just after it, when present."""
    text = html.replace('\\"', '"').replace("\\/", "/").replace("\\u002F", "/")
    out: dict[str, str] = {}
    for m in _EMBEDDED.finditer(text):
        before, after = text[max(0, m.start() - 300):m.start()], text[m.end():m.end() + 200]
        before = before[before.rfind("}") + 1:]  # stay inside this object
        names = _NAME_KEYS.findall(before)[-1:]
        cut = after.find('"originalFilename"')
        label = _LABEL_KEYS.search(after if cut < 0 else after[:cut])
        out.setdefault(m.group(0), " ".join(names + ([label.group(1)] if label else []))[:200])
    return list(out.items())


def page_rank(url: str) -> int:
    """Report and publication pages are read before sustainability pages, and those before the rest."""
    if re.search(r"report|publication|download|cdp", url, re.I):
        return 0
    return 1 if re.search(r"sustainab|esg|climate", url, re.I) else 2


def site_of(url: str) -> str | None:
    """The host to stay on, without a leading `www.`; None for anything that is not an ordinary public http(s) name."""
    try:
        p = urllib.parse.urlsplit(url)
        host = (p.hostname or "").lower()
    except ValueError:
        return None
    if p.scheme not in ("http", "https") or "." not in host or re.fullmatch(r"[\d.]+", host) or host.endswith((".local", ".localhost", ".internal")):
        return None
    return host.removeprefix("www.")


def on_site(url: str, site: str) -> bool:
    host = site_of(url)
    return host is not None and (host == site or host.endswith("." + site))


def classify_pdf(url: str, text: str) -> str | None:
    hay = f"{text} {urllib.parse.unquote(urllib.parse.urlsplit(url).path)}".replace("_", " ")
    return next((kind for kind, rx in KINDS if rx.search(hay)), None)


def guess_year(url: str, text: str) -> int | None:
    """The latest year 2010-2035 in the link text, else in the address. A guess: it may be the publication year, not the data year."""
    for hay in (text, urllib.parse.unquote(urllib.parse.urlsplit(url).path)):
        years = [int(y) for y in re.findall(r"(?<!\d)(20[123]\d)(?!\d)", hay) if 2010 <= int(y) <= 2035]
        if years:
            return max(years)
    return None


class _Blocked(Exception):
    pass


@register_source
class CorporateReportLinks(_RateLimited):
    name = "corporate_report_links"
    provider = "Companies' own websites (official site from the universe or Wikidata P856)"
    pillar = ("general", "carbon_accounting")
    unit_key = "firm"
    frequency = "static"
    licence = "Link addresses and link texts from company websites; the pages and PDFs belong to their publishers"
    redistribution = "fetch_only"
    tier = "scoped"
    outputs = ("corporate_report_links.parquet", "corporate_report_sites.parquet")
    min_interval = 5.0
    max_pages = 25
    max_depth = 2
    max_crawl_delay = 60.0

    # -- requests
    def _get(self, url: str, gap: float) -> tuple[str, str, str]:
        """`(final URL, content type, text)`. Raises `_Blocked` for refusals, OSError-like errors otherwise."""
        self._throttle(gap)
        req = urllib.request.Request(url, headers={"User-Agent": http.user_agent(), "Accept": "text/html,application/xhtml+xml,text/plain,application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                ctype = resp.headers.get_content_type()
                body = resp.read(MAX_BYTES) if ctype.startswith("text/") or "html" in ctype or "json" in ctype else b""
                text = body.decode(resp.headers.get_content_charset() or "utf-8", "replace")
                return resp.geturl(), ctype, text
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403, 429):
                raise _Blocked(f"HTTP {exc.code}") from None
            raise

    def _robots(self, url: str) -> urllib.robotparser.RobotFileParser | str:
        """The parsed rules for a URL's host, or `blocked` / `unreachable`."""
        p = urllib.parse.urlsplit(url)
        rp = urllib.robotparser.RobotFileParser()
        try:
            _, _, text = self._get(f"{p.scheme}://{p.netloc}/robots.txt", self.min_interval)
        except _Blocked:
            return "blocked"
        except urllib.error.HTTPError as exc:
            if exc.code >= 500:
                return "unreachable"
            text = ""  # no robots.txt: nothing is disallowed
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            return "unreachable"
        rp.parse(text.splitlines())
        return rp

    # -- one firm
    def crawl(self, website: str) -> dict[str, Any]:
        site = site_of(website)
        if site is None:
            return {"status": "no_website", "pages": [], "candidates": []}
        agent = "CausaTerra"
        robots: dict[str, Any] = {}
        queue: list[tuple[str, int]] = [(website, 0)]
        seen, pages, found = {website}, [], {}
        status = "ok"
        while queue and len(pages) < self.max_pages:
            url, depth = queue.pop(0)
            host = urllib.parse.urlsplit(url).netloc
            if host not in robots:
                robots[host] = self._robots(url)
            rules = robots[host]
            if isinstance(rules, str) or not rules.can_fetch(agent, url):
                if depth == 0:
                    status = rules if isinstance(rules, str) else "robots_disallowed"
                    break
                continue
            delay = max(self.min_interval, min(float(rules.crawl_delay(agent) or 0), self.max_crawl_delay))
            try:
                final, ctype, html = self._get(url, delay)
                if "html" in ctype and len(html) < 20_000 and BOT_CHECK.search(html):
                    raise _Blocked("bot check")
            except _Blocked:
                status = "blocked"
                break
            except (urllib.error.URLError, TimeoutError, OSError, ValueError):
                if depth == 0:
                    status = "unreachable"
                    break
                continue
            if depth == 0:
                site = site_of(final) or site  # the firm's own site may redirect to another domain
            elif not on_site(final, site):
                continue
            pages.append(final)
            if "html" not in ctype:
                continue
            links = dict(embedded_pdfs(html))
            links.update({u: x for u, x in parse_links(html, final) if x or u not in links})
            for link, text in links.items():
                path = urllib.parse.urlsplit(link).path.lower()
                if path.endswith(".pdf"):
                    kind = classify_pdf(link, text)
                    if kind and link not in found:
                        found[link] = {"pdf_url": link, "kind": kind, "year_guess": guess_year(link, text), "link_text": text, "found_on": final, "offsite": not on_site(link, site)}
                elif depth < self.max_depth and link not in seen and on_site(link, site) and PAGE_WORDS.search(f"{text} {path}") and not SKIP_PAGES.search(path):
                    seen.add(link)
                    queue.append((link, depth + 1))
            queue.sort(key=lambda q: (page_rank(q[0]), q[1]))
        return {"status": status, "pages": pages, "candidates": list(found.values())}

    def _wikidata_websites(self, qids: list[str]) -> dict[str, str]:
        out: dict[str, str] = {}
        for i in range(0, len(qids), 50):
            params = {"action": "wbgetentities", "ids": "|".join(qids[i:i + 50]), "props": "claims", "format": "json"}
            try:
                _, _, text = self._get("https://www.wikidata.org/w/api.php?" + urllib.parse.urlencode(params), self.min_interval)
                entities = json.loads(text).get("entities", {})
            except (_Blocked, urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
                raise SourceUnavailable(f"{self.name}: Wikidata website lookup failed ({exc if isinstance(exc, _Blocked) else type(exc).__name__}); stopped; re-run to resume") from None
            for qid, ent in entities.items():
                claims = sorted(ent.get("claims", {}).get("P856", []), key=lambda c: c.get("rank") != "preferred")
                for c in claims:
                    value = c.get("mainsnak", {}).get("datavalue", {}).get("value")
                    if c.get("rank") != "deprecated" and isinstance(value, str) and site_of(value):
                        out[qid] = value
                        break
        return out

    def fetch(self, home: DataHome, *, refresh: bool = False) -> list[Path]:
        uni = _universe_rows(self, home)
        raw = home.raw(self.name)
        raw.mkdir(parents=True, exist_ok=True)
        todo = []
        for _, row in uni.iterrows():
            fid = str(row["firm_id"])
            path = raw / f"{re.sub(r'[^A-Za-z0-9._-]', '_', fid)}.json.gz"
            if refresh or not path.exists() or self._load(path).get("status") == "unreachable":
                website = _text(row, "website")
                if website and "://" not in website:
                    website = "https://" + website
                qid = next((q for c in QID_COLUMNS if (q := _text(row, c))), None)
                todo.append((fid, path, website, qid))
        lookup = sorted({q for _, _, w, q in todo if not w and q and re.fullmatch(r"Q\d+", q)})
        from_wikidata = self._wikidata_websites(lookup) if lookup else {}
        written = []
        for fid, path, website, qid in todo:
            source = "universe" if website else ("wikidata" if qid in from_wikidata else None)
            website = website or from_wikidata.get(qid or "")
            result = self.crawl(website) if website else {"status": "no_website", "pages": [], "candidates": []}
            result.update(firm_id=fid, website=website, website_from=source)
            tmp = path.with_name(path.name + ".part")
            tmp.write_bytes(gzip.compress(json.dumps(result).encode("utf-8"), mtime=0))
            tmp.replace(path)
            written.append(path)
        return written or sorted(raw.glob("*.json.gz"))

    @staticmethod
    def _load(path: Path) -> dict[str, Any]:
        return json.loads(gzip.decompress(path.read_bytes()).decode("utf-8"))

    def build(self, home: DataHome) -> list[Path]:
        files = sorted(home.raw(self.name).glob("*.json.gz"))
        if not files:
            raise SourceUnavailable(f"{self.name}: nothing fetched yet; run with a universe first")
        sites, cands = [], []
        for f in files:
            r = self._load(f)
            sites.append({**{k: r.get(k) for k in ("firm_id", "website", "website_from", "status")}, "pages_read": len(r["pages"]), "n_candidates": len(r["candidates"])})
            cands += [{"firm_id": r["firm_id"], **c} for c in r["candidates"]]
        c = pd.DataFrame(cands, columns=CANDIDATE_COLUMNS).astype({"year_guess": "Int64"})
        return [write_table_file(c, home.processed / self.outputs[0]), write_table_file(pd.DataFrame(sites, columns=SITE_COLUMNS), home.processed / self.outputs[1])]


__all__ = ["CorporateReportLinks", "classify_pdf", "embedded_pdfs", "guess_year", "on_site", "parse_links", "site_of"]
