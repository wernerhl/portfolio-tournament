#!/usr/bin/env python3
"""
tests/test_earnings_dates_session.py — earnings_dates.json is dated by the published session (6 December 2026).

On the first weekend publish (Sunday 6 December) the file declared as_of 2026-12-06, a non-trading day, and the
referee's tournament:calendar check (phantom session) blocked the publish. Fakes only: nothing is fetched and the
output goes to a temporary file.

    python tests/test_earnings_dates_session.py
"""
from __future__ import annotations
import importlib
import json
import os
import sys
import tempfile
import traceback
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))
RESULTS = []


def check(name, fn):
    try:
        fn(); RESULTS.append((name, True)); print(f"PASS  {name}")
    except Exception:  # noqa: BLE001
        RESULTS.append((name, False)); print(f"FAIL  {name}"); traceback.print_exc()


def run_main(env: dict) -> dict:
    import entry_state
    import earnings_dates as ed
    ed = importlib.reload(ed)
    entry_state.universe_and_cards = lambda: (["AAA"], {"held": ["AAA"], "board": [], "tiers": [], "review": []})
    ed.provider_dates = lambda tk, today: []
    saved = dict(os.environ)
    argv = sys.argv
    with tempfile.TemporaryDirectory() as t:
        ed.OUT = Path(t) / "earnings_dates.json"
        ed.CURATED = Path(t) / "none.json"
        try:
            os.environ.update(env)
            sys.argv = ["earnings_dates.py"]
            assert ed.main() == 0
        finally:
            os.environ.clear(); os.environ.update(saved); sys.argv = argv
        return json.loads(ed.OUT.read_text())


def sunday_publish_is_dated_by_the_session():
    out = run_main({"NOW_ET_OVERRIDE": "2026-12-06T07:00", "PUBLISH_SESSION": "2026-12-04"})
    assert out["as_of"] == "2026-12-04", out["as_of"]


def without_publish_session_the_last_completed_session():
    os.environ.pop("PUBLISH_SESSION", None)
    out = run_main({"NOW_ET_OVERRIDE": "2026-12-06T07:00"})
    assert out["as_of"] == "2026-12-04", out["as_of"]                    # Sunday: Friday's session, never Sunday


if __name__ == "__main__":
    for n, fn in (("a Sunday publish dates the file by PUBLISH_SESSION", sunday_publish_is_dated_by_the_session),
                  ("without PUBLISH_SESSION: the last completed session", without_publish_session_the_last_completed_session)):
        check(n, fn)
    n_fail = sum(1 for _, ok in RESULTS if not ok)
    print(f"\n{len(RESULTS) - n_fail} passed, {n_fail} failed")
    sys.exit(1 if n_fail else 0)
