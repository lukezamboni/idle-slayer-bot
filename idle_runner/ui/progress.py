"""The Progress page's numbers: how the bot's runs went over a period, mainly overnight, read from the same
`logs/events.jsonl` as the dashboard (no Tk here, so it is testable).

`LogReader` reads the file (only its last KEEP_S, cheaply), `History` keeps the events that matter here, compacted;
`summarize` turns them into a `Progress` for a period: time playing, paused, with the game unavailable and off, what
the bot did, the ascension bonus samples and the activity per bucket of time for the charts.
"""
import json
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from idle_runner.blackbox import ANOMALIES
from idle_runner.ui.activity import MINIGAMES

HOUR = 3600.0
DAY = 24 * HOUR
# The periods the page offers, in English (the page shows them through i18n.t), and their length in seconds.
# None: since the last "Bot started".
PERIODS: dict[str, float | None] = {"Last hour": HOUR, "Last 4 hours": 4 * HOUR, "Last 8 hours": 8 * HOUR,
                                    "Last 24 hours": DAY, "Last 3 days": 3 * DAY, "Last 7 days": 7 * DAY,
                                    "Since the bot started": None}
DEFAULT_PERIOD = "Last 8 hours"
# The range picker's buttons (the full name of the one chosen shows beside them).
SHORT = {"Last hour": "1h", "Last 4 hours": "4h", "Last 8 hours": "8h", "Last 24 hours": "24h", "Last 3 days": "3d",
         "Last 7 days": "7d", "Since the bot started": "This run"}
# What the arrows next to the counts compare with.
COMPARED = {"Last hour": "▲▼ against the hour before", "Last 4 hours": "▲▼ against the 4 hours before",
            "Last 8 hours": "▲▼ against the 8 hours before", "Last 24 hours": "▲▼ against the day before",
            "Last 3 days": "▲▼ against the 3 days before", "Last 7 days": "▲▼ against the week before"}
# The activity bars' bucket for a period of up to that length: a dozen to thirty bars, whatever the period.
BUCKETS = ((HOUR, 5 * 60), (4 * HOUR, 15 * 60), (8 * HOUR, 30 * 60), (DAY, HOUR), (3 * DAY, 3 * HOUR),
           (7 * DAY, 6 * HOUR))
LONG_BUCKET = 12 * HOUR  # "Since the bot started", for a run longer than a week
BUCKET_NAMES = {5 * 60: "per 5 minutes", 15 * 60: "per 15 minutes", 30 * 60: "per 30 minutes", HOUR: "per hour",
                3 * HOUR: "per 3 hours", 6 * HOUR: "per 6 hours", 12 * HOUR: "per 12 hours"}
# How far back the page reads: the longest period and the one before it (the arrows), and a day for the state the
# first of them starts in. events.jsonl never rotates (~1 MB a day), so the reader starts there.
KEEP_S = 2 * 7 * DAY + DAY
# While playing the bot writes something every few minutes (claims, purchases, the ascension bonus every 2.5
# minutes); a longer silence is a bot that was killed or crashed without "Bot stopped", not time spent playing.
SILENT_S = 15 * 60
# What a stretch of time was. OFF (the bot wasn't running, or wrote nothing for SILENT_S while playing) has no span.
PLAYING, PAUSED, UNAVAILABLE, OFF = "playing", "paused", "unavailable", "off"
# Only these events are kept (and a beat a minute of the others): a day of events.jsonl is ~1 MB, most of it routine
# timings and frames.
STATE_EVENTS = {"Bot started", "Bot stopped", "Bot stopped after repeated errors", "Resumed", "Game unavailable",
                "Game window lost", "Game window found"}
BONUS_EVENTS = {"Ascend bonus", "Ascend bonus reached"}  # both carry the CpS bonus read, `percent`
COUNTED = (BONUS_EVENTS | {"AutoUpgrade Done", "Ascended", "Tree node bought", "Silver Box Collected", "Quest Claimed",
                           "Rage used", "MegaHorde Rage"} | set(MINIGAMES) | ANOMALIES)
BEAT = ""  # any other event, at most one a minute: the bot was alive then (see SILENT_S)
BEAT_S = 60
# log.event writes `{"ts": <seconds>, "event": "<name>", ...}`: the fast path reads just that much of a line.
LINE_START = re.compile(rb'\{"ts": (\d+(?:\.\d+)?), "event": "([^"\\]*)"')


def kept(name: str) -> bool:
    return name in STATE_EVENTS or name in COUNTED or name.startswith("Paused: ")


@dataclass(frozen=True)
class Record:
    ts: float
    event: str
    upgrades: int = 0
    equipment: int = 0
    percent: float | None = None


def compact(record: dict) -> Record | None:
    """The part of an events.jsonl record the page needs, or None for one it doesn't."""
    name = record.get("event", "")
    ts = record.get("ts")
    if not isinstance(name, str) or not kept(name) or not isinstance(ts, (int, float)):
        return None
    percent = record.get("percent")
    return Record(float(ts), name, int(record.get("upgrades", 0) or 0), int(record.get("equipment", 0) or 0),
                  float(percent) if isinstance(percent, (int, float)) else None)


class History:
    """Every kept event, oldest first (events.jsonl is appended in time order)."""

    def __init__(self) -> None:
        self.records: list[Record] = []

    def add(self, records: list[dict]) -> int:
        """Keep the ones the page needs; how many were kept."""
        before = len(self.records)
        for record in records:
            self._take(record)
        return len(self.records) - before

    def add_lines(self, lines: list[bytes]) -> int:
        """Like add, from the file's lines: only the lines the page keeps are parsed as JSON; the others give their
        time (for the beat) from the start of the line."""
        before = len(self.records)
        for line in lines:
            match = LINE_START.match(line)
            if match is not None and not kept(name := match.group(2).decode()):
                self._take({"ts": float(match.group(1)), "event": name})
                continue
            try:
                record = json.loads(line)
            except ValueError:  # e.g. a line cut short by a crash
                continue
            if isinstance(record, dict):
                self._take(record)
        return len(self.records) - before

    def _take(self, record: dict) -> None:
        taken = compact(record)
        ts = record.get("ts")
        if taken is None and isinstance(ts, (int, float)) and (
                not self.records or ts - self.records[-1].ts >= BEAT_S):
            taken = Record(float(ts), BEAT)
        if taken is not None:
            self.records.append(taken)

    def prune(self, now: float) -> None:
        """Forget what no period shows any more: before KEEP_S and before the last "Bot started"."""
        starts = [r.ts for r in self.records if r.event == "Bot started"]
        keep = min(now - KEEP_S, starts[-1] if starts else now)
        first = next((i for i, r in enumerate(self.records) if r.ts >= keep), len(self.records))
        # The state at `keep` comes from the record before it: keep that one too.
        state = next((i for i in range(first - 1, -1, -1) if self.records[i].event in STATE_EVENTS
                      or self.records[i].event.startswith("Paused: ")), first)
        del self.records[:min(first, state)]


def line_ts(line: bytes) -> float | None:
    match = LINE_START.match(line)
    if match:
        return float(match.group(1))
    try:
        ts = json.loads(line).get("ts")
    except (ValueError, AttributeError):
        return None
    return float(ts) if isinstance(ts, (int, float)) else None


def offset_at(path: Path, since: float) -> int:
    """Where in the file the first line written at `since` or later starts (its size if none): a binary search
    over the lines, which are in time order."""
    with path.open("rb") as f:
        size = f.seek(0, 2)

        def first_after(pos: int) -> tuple[int, float | None]:
            """The first line starting after `pos` (at 0: the first line) and its time; lines without one skipped."""
            f.seek(pos)
            if pos:
                f.readline()
            while True:
                start, line = f.tell(), f.readline()
                if not line.endswith(b"\n"):  # the end, or a line still being written
                    return start, None
                ts = line_ts(line)
                if ts is not None:
                    return start, ts

        # The smallest position whose next line is at `since` or later; that line is the answer.
        low, high = 0, size
        while low < high:
            middle = (low + high) // 2
            _, ts = first_after(middle)
            if ts is None or ts >= since:
                high = middle
            else:
                low = middle + 1
        return first_after(low)[0]


class LogReader:
    """The lines appended to the events file since the last call; the first call starts KEEP_S before `now`."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.offset: int | None = None  # bytes consumed: always the end of a complete line

    def read_new(self, now: float | None = None) -> list[bytes]:
        now = time.time() if now is None else now
        try:
            if self.offset is None:
                self.offset = offset_at(self.path, now - KEEP_S)
            with self.path.open("rb") as f:
                if f.seek(0, 2) < self.offset:  # the file shrank: it was replaced, start over
                    self.offset = 0
                f.seek(self.offset)
                data = f.read()
        except FileNotFoundError:
            self.offset = None
            return []
        end = data.rfind(b"\n") + 1  # a partial last line waits for the next call
        self.offset += end
        return data[:end].splitlines()


@dataclass(frozen=True)
class Span:
    start: float
    end: float
    state: str  # PLAYING, PAUSED, UNAVAILABLE or OFF


@dataclass
class Bucket:
    start: float
    bought: int = 0  # upgrades and equipment
    minigames: int = 0
    problems: int = 0


@dataclass
class Progress:
    start: float
    end: float
    bucket_s: float = HOUR
    seconds: Counter[str] = field(default_factory=Counter)  # by state, OFF included: they add up to the period
    spans: list[Span] = field(default_factory=list)
    ascensions: list[tuple[float, float | None]] = field(default_factory=list)  # (ts, bonus taken at)
    bonus: list[tuple[float, float]] = field(default_factory=list)  # "Ascend bonus" samples (ts, percent)
    upgrades: int = 0
    equipment: int = 0
    tree_nodes: int = 0
    minigames: Counter[str] = field(default_factory=Counter)  # by name shown (MINIGAMES' values)
    boxes: int = 0
    quests: int = 0
    rages: int = 0
    rage_logged: bool = False  # any rage event at all: else the page leaves Rages out
    problems: int = 0
    problem_kinds: Counter[str] = field(default_factory=Counter)  # by event name (ANOMALIES)
    buckets: list[Bucket] = field(default_factory=list)

    @property
    def logged(self) -> bool:
        """Anything at all happened in the period (else there is nothing to compare with)."""
        return bool(self.spans or self.bonus or self.ascensions or self.problems
                    or any(b.bought or b.minigames for b in self.buckets))

    def counts(self) -> dict[str, int]:
        """The counted tiles' values, by their English names."""
        return {"Ascensions": len(self.ascensions), "Upgrades": self.upgrades, "Equipment": self.equipment,
                "Tree nodes": self.tree_nodes, "Minigames": sum(self.minigames.values()), "Silver boxes": self.boxes,
                "Quests claimed": self.quests, "Rages": self.rages, "Problems": self.problems}


def period_start(records: list[Record], now: float, period: float | None) -> float:
    """Where a period starts: `period` seconds ago, or at the last "Bot started" (else the first record)."""
    if period is not None:
        return now - period
    starts = [r.ts for r in records if r.event == "Bot started" and r.ts <= now]
    return starts[-1] if starts else (records[0].ts if records else now)


def bucket_for(length: float) -> float:
    return next((bucket for longest, bucket in BUCKETS if length <= longest + 1), LONG_BUCKET)


def local_floor(ts: float, step: float) -> float:
    """`ts` rounded down to a multiple of `step` in local time (6-hour buckets start at 00:00, 06:00, ...)."""
    offset = time.localtime(ts).tm_gmtoff
    return ts - (ts + offset) % step


def timeline(records: list[Record], now: float) -> list[Span]:
    """What every stretch of time was, from the first record to `now`. The last state lasts until `now` if the bot
    wrote something in the last SILENT_S (or it is paused, which writes nothing); else it ends at the last record."""
    spans: list[Span] = []
    state, since, last = OFF, records[0].ts if records else now, None

    def change(at: float, new: str) -> None:
        nonlocal state, since
        if at > since and state != OFF:
            spans.append(Span(since, at, state))
        state, since = new, max(at, since)

    for r in records:
        if r.ts > now:
            break
        if state == PLAYING and last is not None and r.ts - last > SILENT_S:
            change(last, OFF)  # killed or crashed while playing: the silence wasn't play
        last = r.ts
        if r.event in ("Bot started", "Resumed", "Game window found"):
            new = PLAYING
        elif r.event.startswith("Paused: "):
            new = PAUSED
        elif r.event in ("Game unavailable", "Game window lost"):
            new = UNAVAILABLE
        elif r.event in ("Bot stopped", "Bot stopped after repeated errors"):
            new = OFF
        else:
            continue
        if new != state:
            change(r.ts, new)
    if last is not None and (state != PLAYING or now - last <= SILENT_S):
        change(now, OFF)
    elif last is not None:
        change(last, OFF)
    return spans


def summarize(records: list[Record], now: float, period: float | None) -> Progress:
    """The page's numbers for the period ending `now`."""
    start = period_start(records, now, period)
    p = Progress(start=start, end=now, bucket_s=bucket_for(now - start))
    for span in timeline(records, now):
        a, b = max(span.start, start), min(span.end, now)
        if b > a:
            p.spans.append(Span(a, b, span.state))
            p.seconds[span.state] += b - a
    p.seconds[OFF] = max(now - start - sum(p.seconds.values()), 0)
    first = local_floor(start, p.bucket_s)
    p.buckets = [Bucket(first + i * p.bucket_s) for i in range(int((now - first) // p.bucket_s) + 1)]
    # "Rage used" (when the bot sees the rage bar spent, by it or by hand) where the bot logs it; else the
    # Megahorde rages it pressed R for.
    rage_events = {"Rage used"} if any(r.event == "Rage used" for r in records) else {"MegaHorde Rage"}
    p.rage_logged = any(r.event in rage_events for r in records)
    last_bonus: float | None = None
    for r in records:
        if r.ts > now:
            break
        if r.event in BONUS_EVENTS and r.percent is not None:
            last_bonus = r.percent
        if r.ts < start:
            continue
        bucket = p.buckets[min(int((r.ts - first) // p.bucket_s), len(p.buckets) - 1)]
        if r.event == "AutoUpgrade Done":
            p.upgrades += r.upgrades
            p.equipment += r.equipment
            bucket.bought += r.upgrades + r.equipment
        elif r.event == "Ascended":
            p.ascensions.append((r.ts, last_bonus))
        elif r.event in BONUS_EVENTS and r.percent is not None:
            p.bonus.append((r.ts, r.percent))
        elif r.event == "Tree node bought":
            p.tree_nodes += 1
        elif r.event in MINIGAMES:
            p.minigames[MINIGAMES[r.event]] += 1
            bucket.minigames += 1
        elif r.event == "Silver Box Collected":
            p.boxes += 1
        elif r.event == "Quest Claimed":
            p.quests += 1
        elif r.event in rage_events:
            p.rages += 1
        if r.event in ANOMALIES:
            p.problems += 1
            p.problem_kinds[r.event] += 1
            bucket.problems += 1
    return p


def previous(records: list[Record], now: float, period: float | None) -> Progress | None:
    """The period of the same length just before, for the arrows; None for "Since the bot started" or when nothing
    was logged then."""
    if period is None:
        return None
    before = summarize(records, now - period, period)
    return before if before.logged else None


def change(now: int, before: int) -> float | None:
    """The change from `before` to `now` as a fraction (0.12 for +12%); None when `before` is 0."""
    return (now - before) / before if before else None


def pace(p: Progress) -> tuple[float | None, float | None]:
    """The average time between the period's ascensions (None with fewer than 2) and the average bonus they were
    taken at (None if none was read)."""
    times = [ts for ts, _ in p.ascensions]
    every = (times[-1] - times[0]) / (len(times) - 1) if len(times) >= 2 else None
    bonuses = [pct for _, pct in p.ascensions if pct is not None]
    return every, (sum(bonuses) / len(bonuses) if bonuses else None)


def bonus_scale(p: Progress) -> float:
    """The top of the bonus chart: a round number above the period's readings, but not above 1.2 times their 95th
    percentile, so one odd reading (+151% among +8% ones, 2026-12-18) doesn't flatten the rest. Readings above it
    are drawn at the top edge and marked."""
    values = sorted([pct for _, pct in p.bonus] + [pct for _, pct in p.ascensions if pct is not None])
    if not values:
        return 10
    high = values[min(int(len(values) * 0.95), len(values) - 1)]
    top = min(values[-1], high * 1.2)
    return next(s for s in (10, 20, 25, 50, 100, 200, 250, 500, 1000, 2000, 5000, 10**4, 10**5, 10**9) if s >= top)


def duration(seconds: float) -> str:
    """"2d 07h", "7h 05m", "12m"."""
    minutes = int(seconds // 60)
    if minutes >= 48 * 60:
        return f"{minutes // 1440}d {minutes % 1440 // 60:02d}h"
    return f"{minutes // 60}h {minutes % 60:02d}m" if minutes >= 60 else f"{minutes}m"


def rate(count: int, hours: float) -> str:
    """Per hour: "46", "2.5", "0.3", "0"."""
    value = count / hours
    if value >= 10:
        return f"{value:,.0f}"
    return f"{value:.1f}".removesuffix(".0") if value >= 0.05 else "0"


def clock(ts: float) -> str:
    return time.strftime("%H:%M", time.localtime(ts))
