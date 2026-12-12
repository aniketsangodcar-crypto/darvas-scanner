"""Tests for scanner/ai_watch.py — the simple daily AI watch layer (no network)."""
from scanner.ai_watch import build_prompt, parse_verdicts, build_watchlist


def _payload(syms):
    return {"watchlist": [{"symbol": s, "darvas": {"detail": {"box_top": 100}}} for s in syms]}


def test_parse_verdicts_defaults_to_dash_without_ai():
    v = parse_verdicts(None, ["A", "B"])
    assert v["A"]["verdict"] == "—" and v["B"]["verdict"] == "—"


def test_parse_verdicts_reads_ai_and_sanitises():
    ai = {"stocks": {"A": {"verdict": "exit", "one_line": "SEBI probe", "reason": "regulatory"},
                     "B": {"verdict": "nonsense"}}}
    v = parse_verdicts(ai, ["A", "B", "C"])
    assert v["A"]["verdict"] == "EXIT" and v["A"]["one_line"] == "SEBI probe"
    assert v["B"]["verdict"] == "—"   # invalid verdict sanitised
    assert v["C"]["verdict"] == "—"   # missing name


def test_build_prompt_includes_symbols_and_headlines():
    rows = [{"symbol": "ABC", "news": [{"date": "10 Dec", "title": "ABC wins order"}]}]
    p = build_prompt(rows, [{"title": "Nifty up"}])
    assert "ABC" in p and "ABC wins order" in p and "Nifty up" in p


def test_build_watchlist_empty_is_safe():
    wl = build_watchlist(_payload([]), with_ai=False)
    assert wl["count"] == 0 and wl["names"] == [] and wl["ai_on"] is False


def test_build_watchlist_without_ai_lists_names(monkeypatch):
    import scanner.ai_watch as m
    monkeypatch.setattr(m, "headlines", lambda *a, **k: [{"date": "10 Dec", "title": "x"}])
    wl = build_watchlist(_payload(["ABC", "XYZ"]), with_ai=False)
    assert wl["count"] == 2
    assert {n["symbol"] for n in wl["names"]} == {"ABC", "XYZ"}
    assert all(n["verdict"] == "—" for n in wl["names"])  # no AI → neutral
    assert wl["names"][0]["news"]  # headlines attached
