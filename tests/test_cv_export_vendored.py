"""Guardrail (spec 11 / spec 12 R6): the vendored cv_export.py hasn't drifted from upstream.

`common/cv_export.py` is a copy of `context_window/cv_export.py`. If the upstream repo is
checked out alongside this one, assert the copy still matches; otherwise skip.
"""
import pathlib

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
VENDORED = ROOT / "common" / "cv_export.py"
UPSTREAM = ROOT.parent / "context_window" / "cv_export.py"


@pytest.mark.skipif(not UPSTREAM.exists(), reason="upstream context_window not checked out")
def test_vendored_cv_export_matches_upstream():
    assert VENDORED.read_text() == UPSTREAM.read_text(), (
        "common/cv_export.py has drifted from context_window/cv_export.py — re-vendor it "
        "or update the pin (spec 12 R6).")
