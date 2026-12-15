"""`open_wikirate_answers`: the deposit filter over `wikirate_answers.license_confidence`."""

from __future__ import annotations

import pandas as pd
import pytest

from causaterra.packs.carbon_accounting import open_wikirate_answers


def table(rows):
    return pd.DataFrame(rows, columns=["answer_id", "license_confidence", "license_abbreviation"])


def test_keeps_sourced_and_label_trusted_only():
    t = table([
        (1, "sourced", "CC BY 4.0"), (2, "label_trusted", "CC BY 4.0"),
        (3, "unverified", "CC BY 4.0"), (4, "upstream_restricted", "CC BY 4.0"), (5, None, "CC BY 4.0"),
    ])
    out = open_wikirate_answers(t)
    assert list(out["answer_id"]) == [1, 2]
    assert out.attrs["dropped"] == {"confidence:unverified": 2, "confidence:upstream_restricted": 1, "licence_not_plain_cc_by": 0}


@pytest.mark.parametrize("lic", [None, "", "CC BY-NC 4.0", "CC BY-ND 4.0", "CC BY-NC-SA 4.0", "All rights reserved"])
def test_a_licence_that_is_not_plain_cc_by_is_dropped(lic):
    out = open_wikirate_answers(table([(1, "sourced", lic), (2, "sourced", "CC BY 4.0")]))
    assert list(out["answer_id"]) == [2] and out.attrs["dropped"]["licence_not_plain_cc_by"] == 1


def test_share_alike_is_kept_and_allow_can_be_narrowed():
    t = table([(1, "sourced", "CC BY-SA 4.0"), (2, "label_trusted", "CC BY 4.0")])
    assert list(open_wikirate_answers(t)["answer_id"]) == [1, 2]
    assert list(open_wikirate_answers(t, allow=("sourced",))["answer_id"]) == [1]


def test_input_is_not_modified_and_a_stale_table_is_rejected():
    t = table([(1, "sourced", "CC BY 4.0")])
    open_wikirate_answers(t)
    assert t.attrs == {} and len(t) == 1
    with pytest.raises(ValueError, match="license_confidence"):
        open_wikirate_answers(t.drop(columns=["license_confidence"]))
