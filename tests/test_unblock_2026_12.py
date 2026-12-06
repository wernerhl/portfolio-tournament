#!/usr/bin/env python3
"""
tests/test_unblock_2026_12.py — the fixes of 6 December 2026, after the nightly could not publish from the
20 November session to the 4 December session. Fixtures, fakes and read-only use of the committed data only:
nothing is fetched and nothing under data/ is written.

  W1  referee: the 20 November window breach is INFO when its errata cover every stamp, CRITICAL when they do not
  W2  options_common: a chain an erratum excludes is gone from vintage_meta() and load_vintage(); others untouched
  W3  snapshot_chains: a chain that arrives at or after 16:00:00 ET is dropped, and completed_at is the last
      in-window write
  G1  require_trading_day: on a closed day it runs for PUBLISH_SESSION (the nightly's unpublished session), exits
      without it, and the intraday bot keeps exiting
  R1  audit_status: a CRITICAL restore keeps a NEW analyst snapshot file, restores a changed tracked file and
      removes other new files
  P1  referee: post-publish state files (alert_state.json) trail the publish and are HIGH at most
  M1  rates: the served-file stamp in series_meta.json no longer crashes the fetch's summary or the panel build
  S1  select_tiers: the reconstitution refuses a price store more than one session behind (exit 3, nothing written)

    python tests/test_unblock_2026_12.py
"""
from __future__ import annotations
import contextlib
import importlib
import io
import json
import os
import runpy
import shutil
import subprocess
import sys
import tempfile
import traceback
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))
sys.path.insert(0, str(REPO / "scripts" / "options"))
sys.path.insert(0, str(REPO / "scripts" / "rates"))
ET = ZoneInfo("America/New_York")
RESULTS = []


def check(name, fn):
    try:
        fn(); RESULTS.append((name, True)); print(f"PASS  {name}")
    except Exception:  # noqa: BLE001
        RESULTS.append((name, False)); print(f"FAIL  {name}"); traceback.print_exc()


def referee_output(errata_path: Path | None = None) -> str:
    """audit_nightly.py in-process on the committed data (it writes nothing), with errata read from errata_path."""
    import errata
    errata = importlib.reload(errata)
    if errata_path is not None:
        errata.ERRATA = errata_path
    buf = io.StringIO()
    argv = sys.argv
    sys.argv = ["audit_nightly.py", str(REPO / "data"), str(REPO / "data" / "screen")]
    cwd = os.getcwd()
    try:
        os.chdir(REPO)
        with contextlib.redirect_stdout(buf):
            try:
                runpy.run_path(str(REPO / "scripts" / "audit_nightly.py"), run_name="__main__")
            except SystemExit:
                pass
    finally:
        sys.argv = argv
        os.chdir(cwd)
        importlib.reload(errata)
    return buf.getvalue()


# ── W1 ────────────────────────────────────────────────────────────────────────────────────────────────────────────
def w1_window_breach_covered_and_uncovered():
    out = referee_output()
    win = [l for l in out.splitlines() if "options:snapshot_window" in l]
    assert win and all(l.startswith("[INFO") for l in win), win
    assert any("erratum-2026-11-20-options-1" in l for l in win), win
    with tempfile.TemporaryDirectory() as t:
        d = json.loads((REPO / "data" / "errata.json").read_text())
        d["entries"] = [e for e in d["entries"] if e["id"] != "erratum-2026-11-20-options-2"]   # completed_at uncovered
        p = Path(t) / "errata.json"; p.write_text(json.dumps(d))
        out2 = referee_output(p)
    crit = [l for l in out2.splitlines() if l.startswith("[CRITICAL") and "options:snapshot_window" in l]
    assert crit and "completed_at" in crit[0] and "GEV.written_at" not in crit[0], crit


# ── W2 ────────────────────────────────────────────────────────────────────────────────────────────────────────────
def w2_excluded_chain_is_skipped():
    import options_common as oc
    oc = importlib.reload(oc)
    assert oc.excluded_chains().get("2026-11-20") == {"GEV"}, oc.excluded_chains()
    raw = json.loads((oc.vintage_dir("2026-11-20") / "_meta.json").read_text())
    assert "GEV" in raw["tickers"]                                         # the file keeps its bytes
    m = oc.vintage_meta("2026-11-20")
    assert "GEV" not in m["tickers"] and len(m["tickers"]) == len(raw["tickers"]) - 1 and m["excluded_by_errata"] == ["GEV"]
    names = set(p.stem for p in oc.vintage_dir("2026-11-20").glob("*.parquet"))
    assert "GEV" in names
    v = oc.load_vintage("2026-11-20")
    assert "GEV" not in v and set(v) == names - {"GEV"}
    later = oc.vintage_meta("2026-12-03")                                  # other vintages are untouched
    assert "excluded_by_errata" not in later


# ── W3 ────────────────────────────────────────────────────────────────────────────────────────────────────────────
def w3_late_chain_dropped():
    import pandas as pd
    import options_common as oc
    import snapshot_chains as sc
    oc = importlib.reload(oc); sc = importlib.reload(sc)
    with tempfile.TemporaryDirectory() as t:
        root = Path(t)
        oc.REPO = root; oc.VINTAGES = root / "data" / "options" / "vintages"; oc.VINTAGES.mkdir(parents=True)
        clock = iter([datetime(2026, 12, 7, 15, 59, 50, tzinfo=ET),     # main(): inside the window
                      datetime(2026, 12, 7, 15, 59, 52, tzinfo=ET),     # before AAA's pull
                      datetime(2026, 12, 7, 15, 59, 57, tzinfo=ET),     # AAA in hand: written
                      datetime(2026, 12, 7, 15, 59, 59, tzinfo=ET),     # before BBB's pull: still inside
                      datetime(2026, 12, 7, 16, 0, 4, tzinfo=ET)])      # BBB in hand after 16:00: dropped
        last = [None]

        def now():
            try:
                last[0] = next(clock)
            except StopIteration:
                last[0] = datetime(2026, 12, 7, 16, 0, 9, tzinfo=ET)     # bookkeeping after the loop
            return last[0]
        chain = pd.DataFrame({"expiry": ["2026-12-18"], "cp": ["c"], "strike": [100.0], "iv": [0.3], "delta": [0.5]})
        sc.now_et = now
        sc.is_trading_day = lambda d: True
        sc.live_spot = lambda tk: (100.0, "fake tape")
        sc.pull_chain = lambda tk, s, spot, r, q, md: (chain.copy(), {"n_expiries": 1})
        sc.front_live_share = lambda df, s: 1.0
        oc.risk_free = lambda: (0.04, "2026-12-04")
        oc.analyzed_universe = lambda: {"AAA": ["board"], "BBB": ["board"], "CCC": ["board"]}
        oc.closes = lambda names, s: (pd.DataFrame(), "fake")
        oc.dividend_yield = lambda tk: (0.0, "fake")
        argv = sys.argv; sys.argv = ["snapshot_chains.py"]
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                rc = sc.main()
        finally:
            sys.argv = argv
        assert rc == 0, rc
        meta = json.loads((oc.VINTAGES / "2026-12-07" / "_meta.json").read_text())
        assert list(meta["tickers"]) == ["AAA"], meta["tickers"].keys()
        assert not (oc.VINTAGES / "2026-12-07" / "BBB.parquet").exists()
        assert meta["tickers"]["AAA"]["written_at"] == "2026-12-07T15:59:57-05:00"
        assert meta["completed_at"] == "2026-12-07T15:59:57-05:00", meta["completed_at"]
        assert any(f.startswith("BBB: window closed during the pull") for f in meta["failed"]), meta["failed"]
        assert "CCC: window closed" in meta["failed"], meta["failed"]


# ── G1 ────────────────────────────────────────────────────────────────────────────────────────────────────────────
def g1_publish_session_on_a_closed_day():
    import trading_calendar as tc
    tc = importlib.reload(tc)
    env = dict(os.environ)
    try:
        os.environ["NOW_ET_OVERRIDE"] = "2026-12-05T14:00"                  # a Saturday
        os.environ["PUBLISH_SESSION"] = "2026-12-04"
        with contextlib.redirect_stdout(io.StringIO()):
            assert tc.require_trading_day("compute_nav") == "2026-12-04"
            for kw in ({"honor_publish_session": False}, {}):
                if not kw:
                    os.environ.pop("PUBLISH_SESSION")
                try:
                    tc.require_trading_day("compute_intraday", **kw)
                    raise AssertionError(f"should have exited ({kw or 'no PUBLISH_SESSION'})")
                except SystemExit as e:
                    assert e.code == 0
        os.environ["NOW_ET_OVERRIDE"] = "2026-12-04T17:00"                  # a trading day: the date as before
        os.environ["PUBLISH_SESSION"] = "2026-12-04"
        assert tc.require_trading_day("compute_nav") == "2026-12-04"
    finally:
        os.environ.clear(); os.environ.update(env)


# ── R1 ────────────────────────────────────────────────────────────────────────────────────────────────────────────
def r1_restore_keeps_new_snapshot():
    with tempfile.TemporaryDirectory() as t:
        root = Path(t)
        g = lambda *a: subprocess.run(["git", *a], cwd=root, check=True, capture_output=True)   # noqa: E731
        g("init", "-q"); g("config", "user.email", "t@t"); g("config", "user.name", "t")
        snaps = root / "data" / "analyst" / "snapshots"; snaps.mkdir(parents=True)
        (snaps / "_index.json").write_text('{"days": []}')
        (snaps / "2026-11-19.json").write_text('{"old": 1}')
        (root / "data" / "tournament.json").write_text('{"history": [{"date": "2026-11-19"}]}')
        (root / "data" / "status.json").write_text('{"last_success": "2026-11-19"}')
        g("add", "-A"); g("commit", "-qm", "seed")
        (snaps / "2026-12-04.json").write_text('{"new": 1}')                 # the night's capture: kept
        (snaps / "_index.json").write_text('{"days": ["changed"]}')         # tracked, changed: restored
        (snaps / "2026-11-19.json").write_text('{"rewritten": 1}')         # tracked snapshot changed: restored
        (root / "data" / "tournament.json").write_text('{"history": [{"date": "2026-12-04"}]}')
        (root / "data" / "lens_new.json").write_text("{}")                  # other new file: removed
        rep = root / "audit.txt"
        rep.write_text("[CRITICAL] tournament:freshness       x.json: stale\n1 findings; 1 CRITICAL\nREFEREE COMPLETE: 1 findings; 1 CRITICAL\n")
        r = subprocess.run([sys.executable, str(REPO / "scripts" / "audit_status.py"), str(rep), "--status",
                            str(root / "data" / "status.json"), "--restore-dir", "data"], cwd=root, capture_output=True, text=True)
        assert r.returncode == 1, r.stdout + r.stderr
        assert (snaps / "2026-12-04.json").read_text() == '{"new": 1}', "the new snapshot must survive the restore"
        assert (snaps / "_index.json").read_text() == '{"days": []}'
        assert (snaps / "2026-11-19.json").read_text() == '{"old": 1}'
        assert json.loads((root / "data" / "tournament.json").read_text())["history"][-1]["date"] == "2026-11-19"
        assert not (root / "data" / "lens_new.json").exists()
        assert "kept 1 new analyst snapshot" in r.stdout, r.stdout


# ── P1 ────────────────────────────────────────────────────────────────────────────────────────────────────────────
def p1_post_publish_files_never_block():
    with tempfile.TemporaryDirectory() as t:
        data = Path(t) / "data"
        shutil.copytree(REPO / "data", data, ignore=shutil.ignore_patterns("*.parquet", "vintages", "snapshots"))
        for sub in ("source", "options/vintages", "analyst/snapshots"):                 # read-only: link the big trees
            (data / sub).parent.mkdir(parents=True, exist_ok=True)
            if (data / sub).exists():
                shutil.rmtree(data / sub)
            os.symlink(REPO / "data" / sub, data / sub)
        for f in ("alert_state.json", "audit_findings_state.json"):
            p = data / f
            if p.exists():
                d = json.loads(p.read_text())
                for k in ("session_date", "session"):
                    if k in d:
                        d[k] = "2026-11-05"
                p.write_text(json.dumps(d))
        buf = io.StringIO()
        argv = sys.argv; sys.argv = ["audit_nightly.py", str(data), str(data / "screen")]
        try:
            with contextlib.redirect_stdout(buf):
                try:
                    runpy.run_path(str(REPO / "scripts" / "audit_nightly.py"), run_name="__main__")
                except SystemExit:
                    pass
        finally:
            sys.argv = argv
        out = buf.getvalue()
    rows = [l for l in out.splitlines() if ("alert_state.json" in l or "audit_findings_state.json" in l) and ":freshness" in l]
    assert rows and all(l.startswith("[HIGH") for l in rows), rows                     # many sessions behind: HIGH, not CRITICAL


# ── M1 ────────────────────────────────────────────────────────────────────────────────────────────────────────────
def m1_stamp_in_series_meta():
    for f in ("fetch_global_rates.py", "build_global_rates.py"):
        src = (REPO / "scripts" / "rates" / f).read_text()
        assert "isinstance(v, dict)" in src, f
    with tempfile.TemporaryDirectory() as t:                                   # the panel build end to end, on a copy
        import build_global_rates as b
        b = importlib.reload(b)
        rates = Path(t) / "rates"; shutil.copytree(REPO / "data" / "rates", rates)
        meta = json.loads((rates / "series_meta.json").read_text())
        meta["cadence"] = "daily"; meta["session_date"] = "2026-10-06"         # the served-file stamp that crashed both scripts
        (rates / "series_meta.json").write_text(json.dumps(meta))
        newest = max((v.get("as_of") or "") for v in meta.values() if isinstance(v, dict))
        b.RATES = rates; b.CONFIG = rates / "global_rates_config.json"; b.META = rates / "series_meta.json"
        b.AUCTIONS = rates / "auctions.json"; b.OUT = rates / "global_rates.json"
        for name in dir(b):                                                    # any other path constant under data/rates
            v = getattr(b, name)
            if isinstance(v, Path) and str(v).startswith(str(REPO / "data" / "rates")):
                setattr(b, name, rates / Path(v).relative_to(REPO / "data" / "rates"))
        served = (REPO / "data" / "rates" / "global_rates.json").read_bytes()
        with contextlib.redirect_stdout(io.StringIO()):
            rc = b.main()
        assert rc in (0, None), rc
        g = json.loads((rates / "global_rates.json").read_text())
        assert g["as_of"] == newest[:10], (g["as_of"], newest)
        assert (REPO / "data" / "rates" / "global_rates.json").read_bytes() == served               # the repository untouched


# ── S1 ────────────────────────────────────────────────────────────────────────────────────────────────────────────
def s1_select_tiers_refuses_stale_store():
    import pandas as pd
    import select_tiers as st
    st = importlib.reload(st)
    store_end = str(pd.read_parquet(REPO / "data" / "source" / "prices_daily.parquet").index.max().date())
    if store_end != "2026-11-19":                                       # later publishes moved the store: use a fake one
        st.pd = pd
        real = pd.read_parquet
        st.pd = type("P", (), {"read_parquet": staticmethod(lambda *a, **k: real(*a, **k).loc[:"2026-11-19"]),
                               "Timestamp": pd.Timestamp})()
    env = dict(os.environ)
    try:
        os.environ["NOW_ET_OVERRIDE"] = "2026-11-20T17:00"            # store ends 19 Nov: one session behind, allowed
        assert st.stale_inputs() is None
        os.environ["NOW_ET_OVERRIDE"] = "2026-12-02T10:00"            # the 2-December run: 7 sessions behind (26 Nov closed)
        why = st.stale_inputs()
        assert why and "2026-11-19" in why and "7 sessions" in why, why
        if store_end != "2026-11-19":
            return
        before = (REPO / "data" / "tier_holdings.json").read_bytes()
        r = subprocess.run([sys.executable, str(REPO / "scripts" / "select_tiers.py")], cwd=REPO, capture_output=True, text=True,
                           env={**os.environ, "NOW_ET_OVERRIDE": "2026-12-02T10:00"})
        assert r.returncode == 3 and "refuses to reconstitute" in r.stdout, (r.returncode, r.stdout[-400:], r.stderr[-400:])
        assert (REPO / "data" / "tier_holdings.json").read_bytes() == before
    finally:
        os.environ.clear(); os.environ.update(env)


if __name__ == "__main__":
    for n, fn in (("W1 window breach: INFO when errata cover it, CRITICAL when they do not", w1_window_breach_covered_and_uncovered),
                  ("W2 an excluded chain leaves every options reader", w2_excluded_chain_is_skipped),
                  ("W3 a chain in hand after 16:00:00 ET is dropped; completed_at is the last in-window write", w3_late_chain_dropped),
                  ("G1 closed day: run for PUBLISH_SESSION; exit without it; intraday exits", g1_publish_session_on_a_closed_day),
                  ("R1 the restore keeps a new analyst snapshot and restores the rest", r1_restore_keeps_new_snapshot),
                  ("P1 post-publish state files are HIGH at most", p1_post_publish_files_never_block),
                  ("M1 the served-file stamp in series_meta.json is skipped", m1_stamp_in_series_meta),
                  ("S1 select_tiers refuses a stale price store", s1_select_tiers_refuses_stale_store)):
        check(n, fn)
    n_fail = sum(1 for _, ok in RESULTS if not ok)
    print(f"\n{len(RESULTS) - n_fail} passed, {n_fail} failed")
    sys.exit(1 if n_fail else 0)
