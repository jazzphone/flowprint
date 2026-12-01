"""Each house kept under local/ (tools/check_book.py says how), held to the self-check with today's code: a change that
fixes one thing and quietly breaks another there fails here. Skips where there is none (GitHub's runner)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HOUSES = sorted(p.parent for p in (ROOT / "local").glob("*/flowprint.json") if (p.parent / "options.json").exists())

sys.path.insert(0, str(ROOT / "tools"))


@pytest.mark.skipif(not HOUSES, reason="no house kept under local/")
@pytest.mark.parametrize("house", HOUSES, ids=[h.name for h in HOUSES])
def test_a_kept_house_passes_every_check(house):
    from check_book import check

    problems = [f for f in check(house) if f.severity == "problem"]
    assert not problems, "\n".join(f"{f.check}: {f.text}" for f in problems)
