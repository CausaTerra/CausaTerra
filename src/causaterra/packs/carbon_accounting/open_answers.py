"""
causaterra.packs.carbon_accounting.open_answers
Keep the `wikirate_answers` rows that may go into a public deposit.

WikiRate labels its answers CC BY 4.0, but the label covers WikiRate's own hosting, not the terms of the data an answer
was compiled from. `wikirate_answers` therefore carries `license_confidence` on every row (see `causaterra.warehouse.wikirate`).
A row is kept when

* its `license_confidence` is one of `allow`: by default `sourced` (a source document is named) and `label_trusted`
  (Commons and GreenDex, whose CC BY label the project relies on although the origin is mostly unnamed), and
* its licence is a plain CC BY one: a missing licence, or one carrying a NonCommercial or NoDerivatives term, is dropped.

`unverified` and `upstream_restricted` rows are dropped. The result records how many rows each rule removed in
`df.attrs["dropped"]`, so a deposit can report what it left out.
"""

from __future__ import annotations

from collections.abc import Collection

import pandas as pd

OPEN_CONFIDENCE: tuple[str, ...] = ("sourced", "label_trusted")


def open_wikirate_answers(answers: pd.DataFrame, *, allow: Collection[str] = OPEN_CONFIDENCE) -> pd.DataFrame:
    """The rows of a `wikirate_answers` table that may be redistributed; `attrs["dropped"]` counts what was removed and why."""
    for col in ("license_confidence", "license_abbreviation"):
        if col not in answers.columns:
            raise ValueError(f"wikirate_answers has no `{col}` column; rebuild the table with the current `wikirate_answers` source")
    allow = set(allow)
    conf = answers["license_confidence"].fillna("unverified")
    lic = answers["license_abbreviation"].fillna("").str.upper()
    plain_by = lic.str.startswith("CC BY") & ~lic.str.contains(r"\b(?:NC|ND)\b", regex=True)
    keep = conf.isin(allow) & plain_by
    out = answers[keep].copy()
    out.attrs["dropped"] = {
        **{f"confidence:{c}": int(n) for c, n in conf[~conf.isin(allow)].value_counts().items()},
        "licence_not_plain_cc_by": int((conf.isin(allow) & ~plain_by).sum()),
    }
    return out


__all__ = ["OPEN_CONFIDENCE", "open_wikirate_answers"]
