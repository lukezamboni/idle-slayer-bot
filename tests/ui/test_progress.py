"""The Progress page: its numbers (ui/progress.py) and the page drawing them, on a withdrawn root."""
import json
import os
import sys
from pathlib import Path

import pytest

from idle_runner.ui.i18n import set_language
from idle_runner.ui.progress import (HOUR, OFF, PAUSED, PLAYING, SILENT_S, UNAVAILABLE, History, Record, Span,
                                     compact, duration, summarize, timeline)

T0 = 1_797_000_000.0 - 1_797_000_000.0 % HOUR  # on the hour, so hours are easy to count
FIXTURE = Path(__file__).parent.parent / "fixtures" / "events" / "2026-10-26.jsonl"


def records(*events: tuple, beat: bool = True) -> list[dict]:
    """(minutes after T0, event, fields) as events.jsonl records; with `beat`, a "frame" every 5 minutes between
    them, as a running bot writes something every few minutes."""
    out = [{"ts": T0 + minutes * 60, "event": name, **(fields[0] if fields else {})}
           for minutes, name, *fields in events]
    if beat and out:
        out += [{"ts": ts, "event": "frame"} for ts in range(int(out[0]["ts"]), int(out[-1]["ts"]), 300)]
    return sorted(out, key=lambda r: r["ts"])


def history(*events: tuple, beat: bool = True) -> list[Record]:
    """The records as the page keeps them."""
    h = History()
    h.add(records(*events, beat=beat))
    return h.records


def test_only_the_events_the_page_needs_are_kept() -> None:
    assert compact({"ts": 1.0, "event": "routine_start", "name": "buy"}) is None
    assert compact({"ts": 1.0, "event": "frame"}) is None
    assert compact({"event": "Ascended"}) is None  # no time
    assert compact({"ts": 1.0, "event": "Paused: game not focused"}) == Record(1.0, "Paused: game not focused")
    assert compact({"ts": 2.0, "event": "AutoUpgrade Done", "upgrades": 3, "equipment": 4, "rounds": 2}) == Record(
        2.0, "AutoUpgrade Done", upgrades=3, equipment=4)
    assert compact({"ts": 3.0, "event": "Ascend bonus", "percent": 12.5}).percent == 12.5


def test_the_timeline_splits_playing_paused_and_unavailable() -> None:
    records = history((0, "Bot started"), (10, "Paused: game not focused"), (25, "Resumed"),
                      (40, "Game unavailable", {"reason": "the game window is minimized"}), (45, "Resumed"),
                      (50, "Game window lost"), (52, "Game window found"), (60, "Bot stopped"),
                      (120, "Bot started"))

    spans = timeline(records, now=T0 + 125 * 60)

    assert [(round((s.start - T0) / 60), round((s.end - T0) / 60), s.state) for s in spans] == [
        (0, 10, PLAYING), (10, 25, PAUSED), (25, 40, PLAYING), (40, 45, UNAVAILABLE), (45, 50, PLAYING),
        (50, 52, UNAVAILABLE), (52, 60, PLAYING), (120, 125, PLAYING)]  # off between 60 and 120: no span
    assert OFF not in {s.state for s in spans}


def test_a_silent_bot_is_not_counted_as_playing() -> None:
    """Killed or crashed without "Bot stopped": play ends at its last event, not at the next start or now."""
    records = history((0, "Bot started"), (5, "Ascend bonus", {"percent": 1}), (300, "Bot started"),
                      (302, "Ascend bonus", {"percent": 0}), beat=False)

    crashed = timeline(records, now=T0 + 303 * 60)
    gone = timeline(records, now=T0 + 302 * 60 + SILENT_S + 60)

    assert crashed == [Span(T0, T0 + 5 * 60, PLAYING), Span(T0 + 300 * 60, T0 + 303 * 60, PLAYING)]
    assert gone[-1] == Span(T0 + 300 * 60, T0 + 302 * 60, PLAYING)


def test_a_pause_lasts_until_now() -> None:
    """A paused bot writes nothing: its silence is still a pause."""
    records = history((0, "Bot started"), (5, "Paused: game not focused"))

    assert timeline(records, now=T0 + 8 * HOUR)[-1] == Span(T0 + 5 * 60, T0 + 8 * HOUR, PAUSED)


def test_the_summary_counts_what_the_bot_did_in_the_period() -> None:
    records = history(
        (0, "Bot started"), (5, "AutoUpgrade Done", {"upgrades": 2, "equipment": 5}),
        (20, "Ascend bonus", {"percent": 12.0}), (40, "Ascend bonus reached", {"percent": 21.5}), (41, "Ascended"),
        (42, "Tree node bought", {"node": "Permanent Slayer"}), (70, "Start of BonusStage"),
        (80, "Chesthunt Started"), (95, "Start of BonusStage"), (100, "Silver Box Collected"),
        (110, "Quest Claimed"), (115, "Sync timeout"), (116, "Shop click retried"), (117, "Claiming quest"),
        (118, "MegaHorde Rage"), (130, "AutoUpgrade Done", {"upgrades": 1, "equipment": 0}), (140, "Ascended"))

    p = summarize(records, now=T0 + 150 * 60, period=None)

    assert (p.upgrades, p.equipment, p.tree_nodes, p.boxes, p.quests, p.problems) == (3, 5, 1, 1, 1, 2)
    assert p.ascensions == [(T0 + 41 * 60, 21.5), (T0 + 140 * 60, 21.5)]  # the last bonus read before each
    assert p.bonus == [(T0 + 20 * 60, 12.0), (T0 + 40 * 60, 21.5)]
    assert dict(p.minigames) == {"Bonus Stage": 2, "Chest Hunt": 1}
    assert (p.rages, p.rage_logged) == (1, True)  # no "Rage used" in this log: the Megahorde rages it pressed R for
    assert [(h.bought, h.minigames, h.problems) for h in p.hours] == [(7, 0, 0), (0, 3, 2), (1, 0, 0)]
    assert p.seconds[PLAYING] == 150 * 60


def test_rage_used_is_counted_where_the_bot_logs_it() -> None:
    records = history((0, "Bot started"), (1, "MegaHorde Rage"), (2, "Rage used", {"cause": "megahorde"}),
                      (12, "Rage used", {"cause": "ready"}))

    assert summarize(records, T0 + 20 * 60, None).rages == 2
    assert not summarize(history((0, "Bot started")), T0 + 60, None).rage_logged


def test_a_period_counts_only_its_own_hours() -> None:
    records = history((0, "Bot started"), (30, "Silver Box Collected"), (600, "Silver Box Collected"),
                      (700, "Paused: game not focused"))

    last_8 = summarize(records, now=T0 + 720 * 60, period=8 * HOUR)

    assert last_8.start == T0 + 240 * 60 and last_8.boxes == 1
    assert last_8.seconds[PLAYING] == 460 * 60 and last_8.seconds[PAUSED] == 20 * 60
    assert len(last_8.hours) == 9  # 04:00 to 12:00, both partial hours included
    assert summarize(records, now=T0 + 720 * 60, period=None).boxes == 2  # since the bot started


def test_old_records_are_forgotten_but_the_state_before_the_period_is_kept() -> None:
    h = History()
    h.add([{"ts": T0, "event": "Bot started"}, {"ts": T0 + 60, "event": "Paused: game not focused"},
           {"ts": T0 + 120, "event": "Silver Box Collected"}, {"ts": T0 + 30 * HOUR, "event": "Bot started"},
           {"ts": T0 + 30 * HOUR + 60, "event": "Silver Box Collected"}])

    h.prune(now=T0 + 30 * HOUR + 120)

    assert [r.event for r in h.records] == ["Paused: game not focused", "Silver Box Collected", "Bot started",
                                            "Silver Box Collected"]
    assert summarize(h.records, T0 + 30 * HOUR + 120, 24 * HOUR).boxes == 1


def test_other_events_are_kept_as_a_beat_a_minute() -> None:
    h = History()
    h.add([{"ts": T0 + s, "event": "routine_start", "name": "quests"} for s in range(0, 300, 10)])

    assert [r.ts - T0 for r in h.records] == [0, 60, 120, 180, 240] and {r.event for r in h.records} == {""}


def test_durations_read_like_the_dashboards() -> None:
    assert duration(0) == "0m"
    assert duration(59 * 60) == "59m"
    assert duration(7 * HOUR + 5 * 60 + 30) == "7h 05m"


def test_the_real_log_sample_sums_up() -> None:
    h = History()
    h.add([json.loads(line) for line in FIXTURE.read_text(encoding="utf-8").splitlines()])

    p = summarize(h.records, h.records[-1].ts, None)

    assert p.rages == 1 and p.seconds[PLAYING] > 0


# --- the page ---
pytestmark_display = pytest.mark.skipif(sys.platform == "linux" and not os.environ.get("DISPLAY"),
                                        reason="needs a display")


@pytest.fixture
def page(root, tmp_path):
    from idle_runner.ui.progress_page import ProgressPage
    from idle_runner.ui.theme import apply_theme

    apply_theme(root)
    events = tmp_path / "events.jsonl"
    events.write_text("", encoding="utf-8")
    page = ProgressPage(root, events)
    page.events = events
    return page


def write(path: Path, *events: tuple) -> None:
    with path.open("a", encoding="utf-8") as f:
        f.writelines(json.dumps(record) + "\n" for record in records(*events))


@pytestmark_display
def test_the_page_shows_the_period_and_follows_the_log(page) -> None:
    write(page.events, (0, "Bot started"), (10, "Ascend bonus", {"percent": 8}),
          (20, "AutoUpgrade Done", {"upgrades": 4, "equipment": 9}), (30, "Ascend bonus", {"percent": 20}),
          (31, "Ascended"), (60, "Paused: game not focused"))

    page.update_from_log(visible=True, now=T0 + 90 * 60)

    assert page.values["Time playing"].cget("text") == "1h 00m"
    assert page.values["Time paused"].cget("text") == "30m"
    assert page.values["Equipment"].cget("text") == "9"
    assert "+20%" in page.ascended_label.cget("text")
    assert not page.cells["Rages"].winfo_manager()  # no rage logged: left out
    assert page.chart.find_all()  # drawn

    write(page.events, (70, "Resumed"), (75, "Start of BonusStage"), (80, "Rage used", {"cause": "ready"}))
    page.update_from_log(visible=True, now=T0 + 91 * 60)

    assert page.values["Minigames"].cget("text") == "1"
    assert page.values["Rages"].cget("text") == "1" and page.cells["Rages"].winfo_manager() == "grid"
    assert "Bonus Stage ×1" in page.minigames_label.cget("text")


@pytestmark_display
def test_a_hidden_page_reads_the_log_but_does_not_draw(page) -> None:
    write(page.events, (0, "Bot started"))

    page.update_from_log(visible=False, now=T0 + 60)

    assert len(page.history.records) == 1 and page.progress is None


@pytestmark_display
def test_an_empty_period_says_so_and_hover_does_not_fail(page) -> None:
    page.refresh(now=T0)
    texts = [page.chart.itemcget(item, "text") for item in page.chart.find_all()]
    assert texts == ["Nothing logged in this period."]

    write(page.events, (0, "Bot started"), (5, "Ascend bonus", {"percent": 3}), (6, "Sync timeout"))
    page.update_from_log(visible=True, now=T0 + 30 * 60)
    page.chart.event_generate("<Motion>", x=300, y=100)
    page.chart.hover(type("Event", (), {"x": 300, "y": 100})())

    assert page.chart.find_withtag("hover")


@pytestmark_display
def test_the_page_speaks_spanish(root, tmp_path) -> None:
    set_language("es")
    try:
        from idle_runner.ui.progress_page import ProgressPage
        events = tmp_path / "events.jsonl"
        write(events, (0, "Bot started"))
        page = ProgressPage(root, events)
        page.update_from_log(visible=True, now=T0 + 60)
        assert page.range_label.cget("text").startswith("de ")
    finally:
        set_language("en")
