"""`report_download_queue` and `stage_downloaded`: ASX/HKEX reports downloaded by hand. Offline."""

from __future__ import annotations

import urllib.request

import pandas as pd
import pytest

from causaterra.packs.carbon_accounting.sources.report_queue import stage_downloaded
from causaterra.packs.carbon_accounting.sources.report_register import read_register
from causaterra.warehouse import DataHome, ingest

UNIVERSE = pd.DataFrame(
    {
        "ticker": ["BHP.AX", "BHP.AX", "0016.HK", "0016.HK", "AAPL", "0005.HK"],
        "year": [2025, 2024, 2025, 2025, 2025, None],
        "company_hint": ["BHP", "BHP", "SHKP", "SHKP", "Apple", "HSBC"],
        "website": ["https://bhp.com", "https://bhp.com", None, None, None, None],
    }
)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*a, **k):
        raise AssertionError("the queue must not make requests")

    monkeypatch.setattr(urllib.request, "urlopen", refuse)


def build(home, universe=UNIVERSE):
    assert ingest(home, ["report_download_queue"], universe=universe)["report_download_queue"] == "ok"
    return pd.read_csv(home.processed / "report_download_queue.csv", dtype=str, keep_default_na=False)


def test_queue_lists_asx_and_hkex_firm_years_once(tmp_path):
    out = build(DataHome(tmp_path))
    assert list(zip(out.unit_id, out.year)) == [("0016.HK", "2025"), ("BHP.AX", "2024"), ("BHP.AX", "2025")]
    hk, au = out.iloc[0], out.iloc[2]
    assert (hk.exchange, hk.code, hk["name"], hk.status, hk.file_name) == ("HKEX", "0016", "SHKP", "to_download", "0016.HK_2025.pdf")
    assert au.exchange_page == "https://www.asx.com.au/markets/company/BHP" and au.company_website == "https://bhp.com"
    assert set(out.local_file) == set(out.source_url) == {""}


def test_ticker_column_gives_the_listing_when_firm_id_is_something_else(tmp_path):
    uni = pd.DataFrame({"firm_id": ["F1", "bad id"], "ticker": ["BHP.AX", "CBA.AX"], "year": [2025, 2025]})
    out = build(DataHome(tmp_path), uni).set_index("unit_id")
    assert out.loc["F1", "code"] == "BHP" and out.loc["F1", "file_name"] == "F1_2025.pdf"
    assert out.loc["bad id", "status"] == "bad_unit_id"


def test_filled_copy_is_staged_and_bad_rows_are_reported(tmp_path):
    home = DataHome(tmp_path / "home")
    queue = build(home)
    work = tmp_path / "work"
    work.mkdir()
    (work / "a.pdf").write_bytes(b"%PDF-1.7\nreport\n")
    queue.loc[0, ["local_file", "source_url"]] = ['"a.pdf"', "https://example.com/a.pdf"]
    queue.loc[1, ["local_file", "source_url"]] = ["a.pdf", ""]
    queue.loc[2, ["local_file", "source_url"]] = ["absent.pdf", "https://example.com/b.pdf"]
    queue.to_csv(work / "filled.csv", index=False, encoding="utf-8-sig")
    res = stage_downloaded(home, work / "filled.csv", licence_note="company copyright")
    assert res.result.iloc[0] == "staged" and "source_url" in res.result.iloc[1] and "not a PDF" in res.result.iloc[2]
    reg = read_register(home.raw("report_pdfs"))
    assert list(reg.file) == ["0016.HK_2025.pdf"] and reg.licence_note.iloc[0] == "company copyright"
    assert build(home).set_index("file_name").loc["0016.HK_2025.pdf", "status"] == "staged"


@pytest.mark.parametrize("universe", [pd.DataFrame({"ticker": ["BHP.AX"]}), pd.DataFrame({"ticker": ["AAPL"], "year": [2025]})])
def test_universe_without_years_or_exchange_firms_is_unavailable(tmp_path, universe):
    assert ingest(DataHome(tmp_path), ["report_download_queue"], universe=universe)["report_download_queue"].startswith("unavailable")


def test_full_ingest_without_universe_skips_it(tmp_path):
    status = ingest(DataHome(tmp_path), ["report_download_queue"])["report_download_queue"]
    assert "scoped" in status
