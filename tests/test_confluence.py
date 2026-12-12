"""Regression tests for scanner/confluence.py — the Darvas Day watchlist intersection."""
from scanner.confluence import darvas_votes, wave_votes, daily_scanner_votes, build_confluence


def _darvas_json(rows):
    return {"stocks": rows}


def test_darvas_approves_in_box_and_retest_not_failed():
    latest = _darvas_json([
        {"symbol": "A", "signal": "IN_BOX", "score": 70, "grade": "B"},
        {"symbol": "B", "signal": "RETEST", "score": 80, "grade": "A"},
        {"symbol": "C", "signal": "BREAKOUT", "score": 90, "grade": "A"},
        {"symbol": "D", "signal": "FAILED_BREAKOUT", "score": 40, "grade": "D"},
        {"symbol": "E", "signal": "WEAK_BREAKOUT", "score": 50, "grade": "C"},
    ])
    v = darvas_votes(latest)
    assert v["A"].approved and v["B"].approved and v["C"].approved
    assert not v["D"].approved
    assert not v["E"].approved


def test_wave_soft_mode_accepts_uptrend_watch():
    wave = {
        "momentum": [{"symbol": "X", "gate": True, "t": {"breakout": True, "rs": 95}}],
        "watch": [{"symbol": "W", "gate": True, "t": {"breakout": False, "trend_ok": True, "rs": 85}}],
    }
    strict = wave_votes(wave, mode="strict")
    soft = wave_votes(wave, mode="soft")
    assert strict["X"].approved and not strict["W"].approved
    assert soft["X"].approved and soft["W"].approved  # soft lets the uptrend watch name through


def test_wave_only_momentum_bucket_with_breakout_counts():
    wave = {
        "momentum": [
            {"symbol": "X", "gate": True, "t": {"breakout": True, "rs": 95}},
            {"symbol": "Y", "gate": True, "t": {"breakout": False, "rs": 90}},  # gate ok but no breakout yet
            {"symbol": "Z", "gate": False, "t": {"breakout": True, "rs": 99}},  # fails fundamentals gate
        ],
        "watch": [
            {"symbol": "W", "gate": True, "t": {"breakout": False, "trend_ok": True, "rs": 85}},
        ],
    }
    v = wave_votes(wave)
    assert v["X"].approved
    assert not v["Y"].approved  # momentum bucket but hasn't broken out
    assert not v["Z"].approved  # gate failed
    assert not v["W"].approved  # watch bucket never counts as approved


def test_daily_scanner_requires_all_four_flags():
    daily = {"stocks": [
        {"ticker": "P", "shortlist_eligible": "YES", "fundamentals_approved": "YES",
         "technicals_approved": "YES", "entry_signal": "BUY ZONE", "conviction": 80},
        {"ticker": "Q", "shortlist_eligible": "YES", "fundamentals_approved": "YES",
         "technicals_approved": "YES", "entry_signal": "WAIT FOR PULLBACK", "conviction": 75},
        {"ticker": "R", "shortlist_eligible": "NO", "fundamentals_approved": "YES",
         "technicals_approved": "YES", "entry_signal": "BUY ZONE", "conviction": 60},
    ]}
    v = daily_scanner_votes(daily)
    assert v["P"].approved
    assert not v["Q"].approved  # not in a buy zone yet
    assert not v["R"].approved  # not shortlist-eligible


def test_build_confluence_requires_all_three_engines(tmp_path):
    darvas_path = tmp_path / "latest.json"
    wave_path = tmp_path / "wave.json"
    daily_path = tmp_path / "daily.json"

    import json
    darvas_path.write_text(json.dumps({"stocks": [
        {"symbol": "ALL3", "signal": "IN_BOX", "score": 70, "grade": "B"},
        {"symbol": "TWO_OF_THREE", "signal": "IN_BOX", "score": 60, "grade": "B"},
    ]}))
    wave_path.write_text(json.dumps({"momentum": [
        {"symbol": "ALL3", "gate": True, "t": {"breakout": True, "rs": 90}},
        {"symbol": "TWO_OF_THREE", "gate": True, "t": {"breakout": True, "rs": 88}},
    ], "watch": []}))
    daily_path.write_text(json.dumps({"stocks": [
        {"ticker": "ALL3", "shortlist_eligible": "YES", "fundamentals_approved": "YES",
         "technicals_approved": "YES", "entry_signal": "BUY ZONE", "conviction": 80},
        # TWO_OF_THREE deliberately absent / not approved by the third engine
    ]}))

    payload = build_confluence(str(darvas_path), wave_url=str(wave_path), daily_url=str(daily_path))
    assert payload["watchlist_symbols"] == ["ALL3"]
    row = {r["symbol"]: r for r in payload["all_rows"]}
    assert row["TWO_OF_THREE"]["approved_count"] == 2
    assert not row["TWO_OF_THREE"]["confluence"]


def test_min_votes_2_with_darvas_required(tmp_path):
    import json
    d = tmp_path / "l.json"; w = tmp_path / "w.json"; f = tmp_path / "f.json"
    d.write_text(json.dumps({"stocks": [
        {"symbol": "DARV_DAILY", "signal": "IN_BOX"},   # darvas yes
        {"symbol": "WAVE_DAILY", "signal": "FAILED_BREAKOUT"},  # darvas no
    ]}))
    w.write_text(json.dumps({"momentum": [
        {"symbol": "WAVE_DAILY", "gate": True, "t": {"breakout": True, "rs": 90}},
    ], "watch": []}))
    f.write_text(json.dumps({"stocks": [
        {"ticker": "DARV_DAILY", "shortlist_eligible": "YES", "fundamentals_approved": "YES",
         "technicals_approved": "YES", "entry_signal": "BUY ZONE"},
        {"ticker": "WAVE_DAILY", "shortlist_eligible": "YES", "fundamentals_approved": "YES",
         "technicals_approved": "YES", "entry_signal": "BUY ZONE"},
    ]}))
    p = build_confluence(str(d), wave_url=str(w), daily_url=str(f), min_votes=2, darvas_required=True)
    # DARV_DAILY: darvas+daily (2, darvas present) -> qualifies
    # WAVE_DAILY: wave+daily (2) but darvas NOT approved -> excluded by darvas_required
    assert p["watchlist_symbols"] == ["DARV_DAILY"]


def test_build_confluence_handles_missing_source_gracefully(tmp_path):
    import json
    darvas_path = tmp_path / "latest.json"
    darvas_path.write_text(json.dumps({"stocks": [{"symbol": "A", "signal": "IN_BOX"}]}))
    payload = build_confluence(str(darvas_path), wave_url=str(tmp_path / "missing.json"),
                                daily_url=str(tmp_path / "missing2.json"))
    assert payload["sources"]["wave"] is False
    assert payload["sources"]["daily_scanner"] is False
    assert payload["watchlist_symbols"] == []
