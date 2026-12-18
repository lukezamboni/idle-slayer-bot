"""The Progress page: its numbers (ui/progress.py) and the page drawing them, on a withdrawn root."""
import json
import os
import sys
from pathlib import Path

import pytest

from idle_runner.ui import progress_page
from idle_runner.ui.i18n import set_language
from idle_runner.ui.progress import (DAY, HOUR, KEEP_S, OFF, PAUSED, PERIODS, PLAYING, SILENT_S, UNAVAILABLE, History,
                                     LogReader, Record, Span, bonus_scale, bucket_for, compact, duration,
                                     offset_at, pace, previous, rate, summarize, timeline)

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
    assert p.bucket_s == 15 * 60  # 2.5 hours
    assert [(b.bought, b.minigames, b.problems) for b in p.buckets if b.bought or b.minigames or b.problems] == [
        (7, 0, 0), (0, 1, 0), (0, 1, 0), (0, 1, 0), (0, 0, 2), (1, 0, 0)]
    assert dict(p.problem_kinds) == {"Sync timeout": 1, "Shop click retried": 1}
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
    assert last_8.seconds[OFF] == 0 and sum(last_8.seconds.values()) == 8 * HOUR
    assert last_8.bucket_s == 30 * 60 and len(last_8.buckets) == 17  # 04:00 to 12:00, every half hour
    assert summarize(records, now=T0 + 720 * 60, period=None).boxes == 2  # since the bot started


def test_old_records_are_forgotten_but_the_state_before_the_period_is_kept() -> None:
    later = KEEP_S + 6 * HOUR  # past what any period (and the one before it) shows
    h = History()
    h.add([{"ts": T0, "event": "Bot started"}, {"ts": T0 + 60, "event": "Paused: game not focused"},
           {"ts": T0 + 120, "event": "Silver Box Collected"}, {"ts": T0 + later, "event": "Bot started"},
           {"ts": T0 + later + 60, "event": "Silver Box Collected"}])

    h.prune(now=T0 + later + 120)

    assert [r.event for r in h.records] == ["Paused: game not focused", "Silver Box Collected", "Bot started",
                                            "Silver Box Collected"]
    assert summarize(h.records, T0 + later + 120, 7 * DAY).boxes == 1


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


@pytest.mark.parametrize(("period", "bucket"), [
    ("Last hour", 5 * 60), ("Last 4 hours", 15 * 60), ("Last 8 hours", 30 * 60), ("Last 24 hours", HOUR),
    ("Last 3 days", 3 * HOUR), ("Last 7 days", 6 * HOUR)])
def test_each_range_has_its_own_bucket(period, bucket) -> None:
    p = summarize(history((0, "Bot started")), T0 + 10 * DAY, PERIODS[period])

    assert p.bucket_s == bucket
    assert 12 <= len(p.buckets) <= 30
    assert p.buckets[0].start <= p.start < p.buckets[0].start + bucket


def test_since_the_bot_started_picks_its_bucket_by_its_length() -> None:
    assert bucket_for(50 * 60) == 5 * 60
    assert bucket_for(30 * HOUR) == 3 * HOUR
    assert bucket_for(10 * DAY) == 12 * HOUR


def test_a_multi_day_history_sums_up_by_day() -> None:
    events = [(0, "Bot started")]
    for day in range(4):  # an ascension and a box every day, a night's pause on the third
        events += [(day * 1440 + 60, "Ascend bonus", {"percent": 10 + day}), (day * 1440 + 61, "Ascended"),
                   (day * 1440 + 120, "Silver Box Collected")]
    events += [(2 * 1440 + 600, "Paused: game not focused"), (2 * 1440 + 1080, "Resumed")]
    records = history(*sorted(events, key=lambda e: e[0]))
    now = T0 + 4 * DAY

    week = summarize(records, now, 7 * DAY)
    three = summarize(records, now, 3 * DAY)

    assert len(week.ascensions) == 4 and week.boxes == 4
    assert week.seconds[PAUSED] == 8 * HOUR
    assert week.seconds[OFF] == 3 * DAY + 22 * HOUR  # before the log began, and since its last event
    assert len(three.ascensions) == 3 and three.ascensions[0] == (T0 + DAY + 61 * 60, 11)
    assert pace(three) == (DAY, 12)  # one a day, at +12% on average


def test_the_period_before_is_the_same_length_just_before() -> None:
    records = history((0, "Bot started"), (10, "Silver Box Collected"), (70, "Silver Box Collected"),
                      (80, "Silver Box Collected"))
    now = T0 + 120 * 60

    before = previous(records, now, HOUR)

    assert before is not None and (before.start, before.end, before.boxes) == (now - 2 * HOUR, now - HOUR, 1)
    assert previous(records, now, None) is None  # "Since the bot started": nothing to compare with
    assert previous(records, T0 + 30 * 60, HOUR) is None  # nothing logged before the bot started


def test_one_odd_bonus_reading_does_not_flatten_the_chart() -> None:
    samples = [(n, "Ascend bonus", {"percent": 8 + n / 100}) for n in range(1, 60)] + [(60, "Ascend bonus",
                                                                                         {"percent": 151})]
    p = summarize(history((0, "Bot started"), *samples), T0 + 70 * 60, None)

    assert bonus_scale(p) == 20  # +151% is drawn at the top edge, marked
    assert bonus_scale(summarize(history((0, "Bot started"), (1, "Ascend bonus", {"percent": 151})),
                                 T0 + 120, None)) == 200  # alone, it is the scale
    assert bonus_scale(summarize(history((0, "Bot started")), T0 + 60, None)) == 10


def test_rates_and_long_durations_read_well() -> None:
    assert (rate(460, 10), rate(25, 10), rate(3, 10), rate(0, 10), rate(1, 1000)) == ("46", "2.5", "0.3", "0", "0")
    assert rate(15_780, 10) == "1,578"
    assert duration(3 * DAY + 5 * HOUR) == "3d 05h"


def log_lines(path: Path) -> list[bytes]:
    return path.read_bytes().splitlines()


def test_the_fast_read_keeps_the_same_records_as_the_slow_one(tmp_path) -> None:
    lines = log_lines(FIXTURE) + [b'{"ts": 5.0, "event": "Weird \\"quoted\\" name"}', b"not json", b'{"ts": 6',
                                  b'{"event": "Ascended", "ts": 7.5}']
    slow, fast = History(), History()
    for line in lines:
        try:
            slow.add([json.loads(line)])
        except ValueError:
            pass

    fast.add_lines(lines)

    assert fast.records == slow.records and len(fast.records) > 30


def test_the_reader_starts_where_the_kept_weeks_start(tmp_path) -> None:
    events = tmp_path / "events.jsonl"
    old = [{"ts": T0 + i * 600, "event": "frame"} for i in range(5000)]  # ~35 days, every 10 minutes
    events.write_text("".join(json.dumps(r) + "\n" for r in old) + '{"ts": ', encoding="utf-8")  # a line cut short
    now = old[-1]["ts"]

    reader = LogReader(events)
    lines = reader.read_new(now)

    assert json.loads(lines[0])["ts"] == now - KEEP_S  # the first line at or after it
    assert len(lines) == KEEP_S // 600 + 1
    assert offset_at(events, 0) == 0 and offset_at(events, now + 1) == events.stat().st_size - len('{"ts": ')
    with events.open("a", encoding="utf-8") as f:
        f.write('1.0, "event": "Bot started"}\n')
    assert reader.read_new(now) == [b'{"ts": 1.0, "event": "Bot started"}']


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
          (31, "Ascended"), (40, "Sync timeout"), (41, "Sync timeout"), (42, "Shop click retried"),
          (60, "Paused: game not focused"))

    page.update_from_log(visible=True, now=T0 + 90 * 60)

    assert page.time_bar.parts[PLAYING] == "Running 1h 00m · 12%"  # of the last 8 hours
    assert page.time_bar.parts[PAUSED] == "Paused 30m · 6%"
    assert page.time_bar.parts[OFF] == "Bot off 6h 30m · 81%"
    assert UNAVAILABLE not in page.time_bar.parts
    assert page.values["Equipment"].cget("text") == "9"
    assert page.rates["Equipment"].cget("text") == "9/h"
    assert page.deltas["Equipment"].cget("text") == ""  # nothing logged in the 8 hours before
    assert page.caption.cget("text") == ("/h: per hour the bot played  ·  "
                                         "nothing logged before to compare with")
    assert "Ascended 1×" in page.ascended_label.cget("text") and "+20%" in page.ascended_label.cget("text")
    assert page.problems_label.cget("text") == "Problems: Sync timeout ×2  ·  Shop click retried ×1"
    assert not page.cells["Rages"].winfo_manager()  # no rage logged: left out
    assert page.cells["Problems"].grid_info()["column"] == 2  # in Rages' place
    assert page.chart.find_all()  # drawn

    write(page.events, (70, "Resumed"), (75, "Start of BonusStage"), (80, "Rage used", {"cause": "ready"}))
    page.update_from_log(visible=True, now=T0 + 91 * 60)

    assert page.values["Minigames"].cget("text") == "1"
    assert page.values["Rages"].cget("text") == "1" and page.cells["Rages"].winfo_manager() == "grid"
    assert "Bonus Stage ×1" in page.minigames_label.cget("text")


@pytestmark_display
def test_every_range_can_be_picked_and_the_arrows_compare_with_the_period_before(page) -> None:
    write(page.events, (0, "Bot started"), (10, "Silver Box Collected"), (20, "Sync timeout"),
          (70, "Silver Box Collected"), (80, "Silver Box Collected"), (100, "Sync timeout"), (101, "Sync timeout"))
    page.clock = lambda: T0 + 120 * 60
    page.update_from_log(visible=False)

    for name, button in page.buttons.items():
        button.invoke()
        assert page.period.get() == name and button.cget("style") == "Current.Segment.TButton"
        assert page.range_label.cget("text").startswith(name)
        assert page.chart.find_all()
    page.buttons["Last hour"].invoke()

    assert page.values["Silver boxes"].cget("text") == "2"
    assert page.deltas["Silver boxes"].cget("text") == "▲ 100%"  # 1 the hour before
    assert str(page.deltas["Silver boxes"].cget("foreground")) == progress_page.BETTER
    assert page.deltas["Problems"].cget("text") == "▲ 100%"  # more problems: worse
    assert str(page.deltas["Problems"].cget("foreground")) == progress_page.WORSE
    assert page.deltas["Upgrades"].cget("text") == ""  # none either time
    assert page.caption.cget("text").endswith("▲▼ against the hour before")
    texts = [page.chart.itemcget(i, "text") for i in page.chart.find_all() if page.chart.type(i) == "text"]
    assert "Minigames per 5 minutes" in texts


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
        assert page.range_label.cget("text").startswith("Últimas 8 horas · de ")
        assert page.buttons["Since the bot started"].cget("text") == "Esta sesión"
    finally:
        set_language("en")
