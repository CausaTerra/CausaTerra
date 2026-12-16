"""`report_pdf_register` and `stage_report_pdf`: provenance of report PDFs. Offline; nothing is downloaded."""

from __future__ import annotations

import pandas as pd
import pytest

from causaterra.packs.carbon_accounting.sources.report_register import read_register, sha256_of, stage_report_pdf
from causaterra.warehouse import DataHome, ingest

PDF = b"%PDF-1.7\nsmall test file\n"


def make(tmp_path, name, data=PDF):
    p = tmp_path / name
    p.write_bytes(data)
    return p


def build(home):
    assert ingest(home, ["report_pdf_register"])["report_pdf_register"] == "ok"
    return pd.read_parquet(home.processed / "report_pdf_register.parquet").set_index("file")


def test_stage_records_url_date_hash_and_note(tmp_path):
    home = DataHome(tmp_path / "home")
    src = make(tmp_path, "download.pdf")
    dest = stage_report_pdf(home, src, "0016.HK", 2025, "https://example.com/cdp.pdf", retrieved_on="2026-12-16", licence_note="company copyright")
    assert dest.name == "0016.HK_2025.pdf" and dest.read_bytes() == PDF and src.exists()
    reg = read_register(home.raw("report_pdfs")).iloc[0]
    assert (reg.source_url, reg.retrieved_on, reg.sha256, reg.licence_note) == ("https://example.com/cdp.pdf", "2026-12-16", sha256_of(dest), "company copyright")
    row = build(home).loc["0016.HK_2025.pdf"]
    assert row.status == "ok" and row.unit_id == "0016.HK" and row.year == 2025 and row.bytes == len(PDF)


def test_stage_refuses_bad_input_and_silent_replacement(tmp_path):
    home = DataHome(tmp_path / "home")
    src = make(tmp_path, "a.pdf")
    for args in [("bad unit", 2025, "https://x.org/a.pdf"), ("A", 25, "https://x.org/a.pdf"), ("A", 2025, "a.pdf"), ("A", 2025, "")]:
        with pytest.raises(ValueError):
            stage_report_pdf(home, src, *args)
    with pytest.raises(ValueError):
        stage_report_pdf(home, make(tmp_path, "page.pdf", b"<html>not a pdf</html>"), "A", 2025, "https://x.org/a.pdf")
    stage_report_pdf(home, src, "A", 2025, "https://x.org/a.pdf")
    other = make(tmp_path, "b.pdf", PDF + b"changed")
    with pytest.raises(FileExistsError):
        stage_report_pdf(home, other, "A", 2025, "https://x.org/b.pdf")
    stage_report_pdf(home, other, "A", 2025, "https://x.org/b.pdf", overwrite=True)
    reg = read_register(home.raw("report_pdfs"))
    assert len(reg) == 1 and reg.source_url.iloc[0] == "https://x.org/b.pdf"


def test_build_flags_hand_placed_changed_missing_and_non_pdf(tmp_path):
    home = DataHome(tmp_path / "home")
    stage_report_pdf(home, make(tmp_path, "a.pdf"), "CHG", 2025, "https://x.org/a.pdf")
    stage_report_pdf(home, make(tmp_path, "b.pdf"), "GONE", 2025, "https://x.org/b.pdf")
    folder = home.raw("report_pdfs")
    (folder / "CHG_2025.pdf").write_bytes(PDF + b"edited")
    (folder / "GONE_2025.pdf").unlink()
    (folder / "HAND_2024.pdf").write_bytes(PDF)
    (folder / "WEB_2024.pdf").write_bytes(b"<html></html>")
    (folder / "noyear.pdf").write_bytes(PDF)
    out = build(home)
    assert out.status.to_dict() == {"CHG_2025.pdf": "changed", "GONE_2025.pdf": "missing_file", "HAND_2024.pdf": "no_provenance",
                                    "WEB_2024.pdf": "not_pdf", "noyear.pdf": "no_provenance"}
    assert pd.isna(out.loc["noyear.pdf", "year"]) and pd.isna(out.loc["GONE_2025.pdf", "bytes"])


def test_nothing_to_register_is_unavailable(tmp_path):
    assert ingest(DataHome(tmp_path), ["report_pdf_register"])["report_pdf_register"].startswith("unavailable")
