"""Tests for scanner/monitor.summarize (no network)."""
from datetime import datetime

from scanner.intraday import PaperBook, scan_entries, check_exits, IST
from scanner.monitor import summarize


def _row(sym, trig, stop):
    return {"symbol": sym, "darvas": {"detail": {"box_top": trig, "plan": {"entry": trig, "stop": stop}}}}


def test_summarize_empty(tmp_path):
    s = summarize(PaperBook(str(tmp_path / "b.json")))
    assert s["trades_closed"] == 0 and s["win_rate_pct"] is None and s["realised_pnl"] == 0


def test_summarize_after_a_winning_and_losing_trade(tmp_path):
    book = PaperBook(str(tmp_path / "b.json"))
    # Win: A enters at >100, target +2%
    scan_entries([_row("A", 100, 96)], lambda s: 101.0, book, "2026-12-11",
                 datetime(2026, 12, 11, 10, 0, tzinfo=IST))
    check_exits(book, lambda s: 999.0, datetime(2026, 12, 11, 10, 30, tzinfo=IST))  # hits target
    # Loss: B enters then stops out
    scan_entries([_row("B", 200, 190)], lambda s: 201.0, book, "2026-12-11",
                 datetime(2026, 12, 11, 11, 0, tzinfo=IST))
    check_exits(book, lambda s: 1.0, datetime(2026, 12, 11, 11, 30, tzinfo=IST))   # hits stop
    s = summarize(book)
    assert s["trades_closed"] == 2
    assert s["wins"] == 1
    assert s["win_rate_pct"] == 50.0
    assert s["by_exit_reason"].get("target") == 1
    assert s["by_exit_reason"].get("stop") == 1
    assert s["return_pct"] is not None


def test_command_replies(tmp_path):
    from scanner.monitor import _reply_for
    book = PaperBook(str(tmp_path / "b.json"))
    scan_entries([_row("A", 100, 96)], lambda s: 101.0, book, "2026-12-11",
                 datetime(2026, 12, 11, 10, 0, tzinfo=IST))
    assert "Darvas Day" in _reply_for("/help", book)
    assert "Confluence today" in _reply_for("/today", book)
    assert "A" in _reply_for("/positions", book)
    assert "track record" in _reply_for("/pnl", book)
    assert _reply_for("/unknown", book) is None
    # tolerates @botname suffix and case
    assert _reply_for("/STATUS@mybot", book) is not None


def test_wave_mode_env(monkeypatch):
    from scanner.monitor import _wave_mode
    monkeypatch.delenv("WAVE_MODE", raising=False)
    assert _wave_mode() == "strict"
    monkeypatch.setenv("WAVE_MODE", "soft")
    assert _wave_mode() == "soft"
    monkeypatch.setenv("WAVE_MODE", "STRICT")
    assert _wave_mode() == "strict"
