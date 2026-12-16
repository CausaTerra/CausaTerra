"""`corporate_report_links`: the company-site crawler. Network mocked; no PDF is ever requested."""

from __future__ import annotations

import urllib.error

import pandas as pd
import pytest

from causaterra.warehouse import DataHome, ingest
from causaterra.warehouse.report_links import CorporateReportLinks, _Blocked, classify_pdf, embedded_pdfs, guess_year, on_site, page_rank, parse_links, site_of

HOME = """<html><body><a href="/sustainability">Sustainability</a><a href="/shop">Shop</a><a href="https://other.org/report">Partner report</a>
<a href="/private/report">Investor reports</a><a href="mailto:a@b.com">mail</a></body></html>"""
SUST = """<a href="/files/CDP_Climate_Change_2024.pdf">CDP response</a><a href="https://cdn.example.net/esg-2025.pdf">ESG Report 2025</a>
<a href="/files/brochure.pdf">Product brochure</a><a href="/files/annual-report-2023.pdf"></a><a href="/">Home</a>"""


class FakeSite:
    def __init__(self, pages, robots="User-agent: *\nDisallow: /private/\n", fail=None):
        self.pages, self.robots, self.fail, self.calls = pages, robots, fail or {}, []

    def __call__(self, url, gap):
        self.calls.append(url)
        if url in self.fail:
            raise self.fail[url]
        if url.endswith("/robots.txt"):
            return url, "text/plain", self.robots
        if url not in self.pages:
            raise urllib.error.HTTPError(url, 404, "nf", {}, None)
        return url, "text/html", self.pages[url]


def wire(monkeypatch, site):
    monkeypatch.setattr(CorporateReportLinks, "_get", lambda self, url, gap: site(url, gap))


PAGES = {"https://www.firm.com/": HOME, "https://www.firm.com/sustainability": SUST}


def test_helpers():
    assert site_of("https://www.Firm.com/a") == "firm.com" and site_of("http://127.0.0.1/") is None and site_of("http://localhost/") is None and site_of("ftp://firm.com") is None
    assert on_site("https://ir.firm.com/x", "firm.com") and not on_site("https://evilfirm.com/x", "firm.com")
    links = parse_links('<base href="https://firm.com/b/"><a href="x.pdf#p=2" title="T">label</a><a href="javascript:void(0)">j</a>', "https://firm.com/a")
    assert links == [("https://firm.com/b/x.pdf", "T label")]
    assert classify_pdf("https://x.com/CDP_2024.pdf", "") == "cdp" and classify_pdf("https://x.com/a.pdf", "TCFD disclosure") == "climate"
    assert classify_pdf("https://x.com/a.pdf", "Annual Report") == "annual" and classify_pdf("https://x.com/a.pdf", "Annual Energy Conference") is None and classify_pdf("https://x.com/brochure.pdf", "Product") is None
    assert guess_year("https://x.com/2019/r.pdf", "Report 2023-2024") == 2024 and guess_year("https://x.com/r_2022.pdf", "Report") == 2022 and guess_year("https://x.com/r.pdf", "") is None


def test_crawl_lists_pdfs_obeys_robots_and_stays_on_site(tmp_path, monkeypatch):
    site = FakeSite(PAGES)
    wire(monkeypatch, site)
    home = DataHome(tmp_path)
    uni = pd.DataFrame([{"firm_id": "F", "website": "https://www.firm.com/"}, {"firm_id": "N", "website": None}])
    assert ingest(home, ["corporate_report_links"], universe=uni, fetch=True)["corporate_report_links"] == "ok"
    assert not any(u.endswith(".pdf") or "other.org" in u or "/private/" in u or "/shop" in u for u in site.calls)
    c = pd.read_parquet(home.processed / "corporate_report_links.parquet").set_index("pdf_url")
    assert c.kind.to_dict() == {"https://www.firm.com/files/CDP_Climate_Change_2024.pdf": "cdp", "https://cdn.example.net/esg-2025.pdf": "sustainability",
                                "https://www.firm.com/files/annual-report-2023.pdf": "annual"}
    assert c.loc["https://cdn.example.net/esg-2025.pdf", "offsite"] and c.year_guess.tolist().count(2025) == 1
    s = pd.read_parquet(home.processed / "corporate_report_sites.parquet").set_index("firm_id")
    assert s.loc["F", "status"] == "ok" and s.loc["F", "website_from"] == "universe" and s.loc["F", "pages_read"] == 2 and s.loc["N", "status"] == "no_website"
    n = len(site.calls)
    assert ingest(home, ["corporate_report_links"], universe=uni, fetch=True)["corporate_report_links"] == "ok"
    assert len(site.calls) == n  # finished firms are not crawled again


@pytest.mark.parametrize("fail, status", [(_Blocked("HTTP 403"), "blocked"), (urllib.error.URLError("x"), "unreachable")])
def test_refusal_stops_the_site_and_only_unreachable_is_retried(tmp_path, monkeypatch, fail, status):
    site = FakeSite(PAGES, fail={"https://www.firm.com/": fail})
    wire(monkeypatch, site)
    home = DataHome(tmp_path)
    uni = pd.DataFrame([{"firm_id": "F", "website": "www.firm.com/"}])
    ingest(home, ["corporate_report_links"], universe=uni, fetch=True)
    assert pd.read_parquet(home.processed / "corporate_report_sites.parquet").status.iloc[0] == status
    n = len(site.calls)
    ingest(home, ["corporate_report_links"], universe=uni, fetch=True)
    assert (len(site.calls) > n) == (status == "unreachable")


def test_robots_refusal_and_disallow_all(monkeypatch):
    for site, status in [(FakeSite(PAGES, robots="User-agent: *\nDisallow: /\n"), "robots_disallowed"),
                         (FakeSite(PAGES, fail={"https://www.firm.com/robots.txt": _Blocked("HTTP 403")}), "blocked")]:
        wire(monkeypatch, site)
        out = CorporateReportLinks().crawl("https://www.firm.com/")
        assert out["status"] == status and site.calls == ["https://www.firm.com/robots.txt"]


def test_bot_check_page_is_blocked(monkeypatch):
    wire(monkeypatch, FakeSite({"https://www.firm.com/": "<title>Just a moment...</title>"}))
    assert CorporateReportLinks().crawl("https://www.firm.com/")["status"] == "blocked"


def test_website_from_wikidata(tmp_path, monkeypatch):
    site = FakeSite(PAGES)
    wire(monkeypatch, site)
    monkeypatch.setattr(CorporateReportLinks, "_wikidata_websites", lambda self, qids: {q: "https://www.firm.com/" for q in qids})
    home = DataHome(tmp_path)
    ingest(home, ["corporate_report_links"], universe=pd.DataFrame([{"firm_id": "F", "wikidata_qid": "Q1"}]), fetch=True)
    s = pd.read_parquet(home.processed / "corporate_report_sites.parquet")
    assert s.website_from.iloc[0] == "wikidata" and s.n_candidates.iloc[0] == 3


def test_pdfs_held_in_page_data_keep_their_file_name_and_label():
    """Seen live on equinor.com: hashed CDN addresses inside escaped JSON, with the file name before and the label after."""
    html = ('<script>self.push("{\\"file\\":{\\"extension\\":\\"pdf\\",\\"originalFilename\\":\\"conduct.pdf\\",\\"url\\":\\"https://cdn.x.io/aaa.pdf\\"},\\"label\\":\\"Code of conduct\\"},'
            '{\\"file\\":{\\"originalFilename\\":\\"cdp-climate-2024.pdf\\",\\"url\\":\\"https://cdn.x.io/bbb.pdf\\"},\\"label\\":\\"CDP response\\"}")</script>')
    found = dict(embedded_pdfs(html))
    assert found == {"https://cdn.x.io/aaa.pdf": "conduct.pdf Code of conduct", "https://cdn.x.io/bbb.pdf": "cdp-climate-2024.pdf CDP response"}
    assert classify_pdf("https://cdn.x.io/bbb.pdf", found["https://cdn.x.io/bbb.pdf"]) == "cdp"
    assert page_rank("https://x.com/sustainability/reporting") == 0 and page_rank("https://x.com/sustainability") == 1 and page_rank("https://x.com/investors") == 2
