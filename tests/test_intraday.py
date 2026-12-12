"""Tests for scanner/intraday.py — paper entry/exit discipline."""
from datetime import datetime

from scanner.intraday import (
    IST, PaperBook, Position, scan_entries, check_exits, market_is_open,
    _target_and_stop, TARGET_PCT, MAX_STOP_PCT, ENTRY_CUTOFF, SQUARE_OFF,
)


def _row(sym, box_top, entry_trigger, stop):
    return {"symbol": sym, "confluence": True,
            "darvas": {"detail": {"box_top": box_top, "plan": {"entry": entry_trigger, "stop": stop}}}}


def _book(tmp_path):
    return PaperBook(str(tmp_path / "book.json"))


def test_market_hours():
    assert market_is_open(datetime(2026, 12, 11, 10, 0, tzinfo=IST))      # Fri 10:00
    assert not market_is_open(datetime(2026, 12, 11, 8, 0, tzinfo=IST))   # before open
    assert not market_is_open(datetime(2026, 12, 11, 16, 0, tzinfo=IST))  # after close
    assert not market_is_open(datetime(2026, 12, 13, 10, 0, tzinfo=IST))  # Saturday


def test_target_and_stop_uses_plan_stop_within_cap():
    t, s = _target_and_stop(100.0, box_top=99.0, plan_stop=97.0)
    assert t == round(100 * (1 + TARGET_PCT), 2)
    assert s == 97.0  # 3% < 6% cap → honoured


def test_target_and_stop_caps_wide_plan_stop():
    t, s = _target_and_stop(100.0, box_top=99.0, plan_stop=80.0)  # 20% stop too wide
    assert s == round(100 * (1 - MAX_STOP_PCT), 2)  # capped at 6%


def test_entry_fires_only_above_trigger(tmp_path):
    book = _book(tmp_path)
    rows = [_row("A", box_top=100, entry_trigger=100, stop=96)]
    now = datetime(2026, 12, 11, 10, 0, tzinfo=IST)
    # price below trigger → no entry
    assert scan_entries(rows, lambda s: 99.5, book, "2026-12-11", now) == []
    # price above trigger → entry
    new = scan_entries(rows, lambda s: 101.0, book, "2026-12-11", now)
    assert len(new) == 1 and new[0].symbol == "A"
    assert book.has_open("A")


def test_no_reentry_same_day(tmp_path):
    book = _book(tmp_path)
    rows = [_row("A", 100, 100, 96)]
    now = datetime(2026, 12, 11, 10, 0, tzinfo=IST)
    scan_entries(rows, lambda s: 101.0, book, "2026-12-11", now)
    # close it
    check_exits(book, lambda s: 103.0, datetime(2026, 12, 11, 11, 0, tzinfo=IST))
    # should not re-open the same symbol same day
    again = scan_entries(rows, lambda s: 105.0, book, "2026-12-11", datetime(2026, 12, 11, 12, 0, tzinfo=IST))
    assert again == []


def test_no_entry_after_cutoff(tmp_path):
    book = _book(tmp_path)
    rows = [_row("A", 100, 100, 96)]
    late = datetime(2026, 12, 11, ENTRY_CUTOFF.hour, ENTRY_CUTOFF.minute + 1, tzinfo=IST)
    assert scan_entries(rows, lambda s: 101.0, book, "2026-12-11", late) == []


def test_exit_on_target(tmp_path):
    book = _book(tmp_path)
    rows = [_row("A", 100, 100, 96)]
    scan_entries(rows, lambda s: 101.0, book, "2026-12-11", datetime(2026, 12, 11, 10, 0, tzinfo=IST))
    pos = book.open_positions()[0]
    exited = check_exits(book, lambda s: pos["target"] + 0.5, datetime(2026, 12, 11, 11, 0, tzinfo=IST))
    assert len(exited) == 1 and exited[0]["exit_reason"] == "target"
    assert not book.open_positions()


def test_exit_on_stop(tmp_path):
    book = _book(tmp_path)
    rows = [_row("A", 100, 100, 96)]
    scan_entries(rows, lambda s: 101.0, book, "2026-12-11", datetime(2026, 12, 11, 10, 0, tzinfo=IST))
    pos = book.open_positions()[0]
    exited = check_exits(book, lambda s: pos["stop"] - 0.5, datetime(2026, 12, 11, 11, 0, tzinfo=IST))
    assert len(exited) == 1 and exited[0]["exit_reason"] == "stop"


def test_square_off_forces_close(tmp_path):
    book = _book(tmp_path)
    rows = [_row("A", 100, 100, 96)]
    scan_entries(rows, lambda s: 101.0, book, "2026-12-11", datetime(2026, 12, 11, 10, 0, tzinfo=IST))
    # neither target nor stop hit, but it's square-off time
    now = datetime(2026, 12, 11, SQUARE_OFF.hour, SQUARE_OFF.minute, tzinfo=IST)
    exited = check_exits(book, lambda s: 101.2, now)
    assert len(exited) == 1 and exited[0]["exit_reason"] == "square-off"
    assert not book.open_positions()


def test_book_persists(tmp_path):
    p = str(tmp_path / "book.json")
    book = PaperBook(p)
    rows = [_row("A", 100, 100, 96)]
    scan_entries(rows, lambda s: 101.0, book, "2026-12-11", datetime(2026, 12, 11, 10, 0, tzinfo=IST))
    book.save()
    reloaded = PaperBook(p)
    assert reloaded.has_open("A")
