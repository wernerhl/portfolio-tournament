"""
Read data/scored_universe.csv. Apply per-tier universe filter + factor reweighting.
Pick top-N per tier. Write data/tier_holdings.json (with previous + turnover).
Runs after score_universe.py.
"""
from __future__ import annotations
import json
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

REPO = Path(__file__).resolve().parent.parent
DATA = REPO / "data"


def apply_filter(df: pd.DataFrame, f: dict | None) -> pd.DataFrame:
    if not f: return df
    out = df.copy()
    if "sectors" in f:
        out = out[out["sector"].isin(f["sectors"])]
    if "min_gross_margin" in f:
        out = out[out["grossMargins"].fillna(-1) >= f["min_gross_margin"]]
    if f.get("require_positive_fcf"):
        out = out[out["freeCashflow"].fillna(0) > 0]
    return out


def select_for_tier(scored: pd.DataFrame, spec: dict) -> list[str]:
    cand = apply_filter(scored, spec.get("universe_filter"))
    if cand.empty:
        return []
    w = spec["factor_weights"]
    total_w = w["ma200"] + w["rsi"] + w["rs6m"]
    cand = cand.assign(
        tier_tech = (
            cand["ma200_rank"].fillna(0.5) * w["ma200"] +
            cand["rsi_rank"].fillna(0.5)   * w["rsi"] +
            cand["rs6m_rank"].fillna(0.5)  * w["rs6m"]
        ) / total_w * 25,
    )
    cand["tier_composite"] = cand["tier_tech"] + cand["fund_score"].fillna(cand["fund_score"].median())
    # Tournament audit 30-Sept-2026 (2.4 / T3): never two classes of one issuer in a tier — the
    # universe is collapsed upstream (build_universe.py); this guard walks the ranking and skips a
    # class whose issuer is already picked, filling the slot from the next rank.
    issuer_of = {}
    scp = DATA / "share_classes.json"
    if scp.exists():
        try:
            for issuer, s in (json.load(open(scp)).get("issuers") or {}).items():
                for c in s.get("classes", []):
                    issuer_of[str(c).upper().replace(".", "-")] = issuer
        except Exception:
            issuer_of = {}
    ranked = cand.sort_values("tier_composite", ascending=False)["ticker"].tolist()
    picks, taken = [], set()
    for tk in ranked:
        iss = issuer_of.get(str(tk).upper().replace(".", "-"))
        if iss and iss in taken:
            continue
        picks.append(tk)
        if iss:
            taken.add(iss)
        if len(picks) >= spec["n_holdings"]:
            break
    return picks


def stale_inputs(max_lag: int = 1) -> str | None:
    """6-Dec-2026: the reconstitution refuses scores built on a stale price store. On 2 December the monthly run
    selected the December tiers from the 19 November store (the nightly could not publish from 20 November to
    4 December) and nothing said so. Returns the reason, or None when the store is current."""
    from trading_calendar import last_completed_session, prev_trading_day
    try:
        store = str(pd.Timestamp(pd.read_parquet(DATA / "source" / "prices_daily.parquet").index.max()).date())
    except Exception as e:  # noqa: BLE001
        return f"price store unreadable ({type(e).__name__})"
    last = last_completed_session()
    lag, d = 0, last
    while d > store and lag <= 60:
        d = prev_trading_day(d); lag += 1
    return None if lag <= max_lag else f"price store ends {store}, {lag} sessions behind the last completed session {last}"


def main():
    from trading_calendar import require_trading_day  # SEPT AUDIT [2.4]
    require_trading_day("select_tiers")
    why = stale_inputs()
    if why and "--allow-stale" not in sys.argv:
        print(f"::error::select_tiers refuses to reconstitute: {why}. Nothing written; the workflow retries on the "
              f"following days (monthly_rebalance.yml), or dispatch it once the nightly has published.", flush=True)
        sys.exit(3)
    with open(REPO / "config.json") as f:
        cfg = json.load(f)
    tier_specs = cfg["tier_specs"]
    scored = pd.read_csv(DATA / "scored_universe.csv")
    print(f"Loaded {len(scored)} scored tickers")

    # Previous holdings, if any
    prev_path = DATA / "tier_holdings.json"
    prev = {}
    if prev_path.exists():
        try:
            prev = json.load(open(prev_path)).get("tiers", {})
        except Exception:
            prev = {}

    new_holdings = {}
    turnover_map = {}
    for tier_id, spec in tier_specs.items():
        picks = select_for_tier(scored, spec)
        new_holdings[tier_id] = picks
        # turnover = symmetric difference / (2 × N)
        old = set(prev.get(tier_id, []))
        new = set(picks)
        if old:
            sym = len(old ^ new)
            turn = sym / (2 * len(new)) if new else 0
        else:
            turn = 1.0
        turnover_map[tier_id] = round(turn, 4)
        print(f"  {spec['short']:11s}  {len(picks):2d} holdings (turnover {turn*100:4.0f}%): "
              f"{', '.join(picks[:6])}{'…' if len(picks) > 6 else ''}")

    out = {
        "date": datetime.now().strftime("%Y-%m-%d"),
        "tiers": new_holdings,
        "previous_holdings": prev,
        "turnover": turnover_map,
    }
    with open(prev_path, "w") as f:
        json.dump(out, f, indent=2)
    print(f"\nSaved → {prev_path}")


if __name__ == "__main__":
    main()
