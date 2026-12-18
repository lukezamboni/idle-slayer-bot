"""The Progress page's numbers: how the bot's runs went over a period, mainly overnight, read from the same
`logs/events.jsonl` as the dashboard (no Tk here, so it is testable).

`History` keeps the events that matter here, compacted, as `EventTail` delivers them; `summarize` turns them into a
`Progress` for a period: time playing, paused and with the game unavailable, what the bot did, the ascension bonus
samples and per-hour activity for the charts.
"""
import time
from collections import Counter
from dataclasses import dataclass, field

from idle_runner.blackbox import ANOMALIES
from idle_runner.ui.activity import MINIGAMES

# The periods the page offers, in English (the page shows them through i18n.t), and their length in seconds.
# None: since the last "Bot started".
PERIODS: dict[str, float | None] = {"Last 8 hours": 8 * 3600, "Last 24 hours": 24 * 3600,
                                    "Since the bot started": None}
HOUR = 3600.0
# While playing the bot writes something every few minutes (claims, purchases, the ascension bonus every 2.5
# minutes); a longer silence is a bot that was killed or crashed without "Bot stopped", not time spent playing.
SILENT_S = 15 * 60
# What a stretch of time was. OFF (the bot wasn't running, or wrote nothing for SILENT_S while playing) isn't kept.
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
    kept = name in STATE_EVENTS or name in COUNTED or name.startswith("Paused: ")
    if not kept or not isinstance(ts, (int, float)):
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
            kept = compact(record)
            ts = record.get("ts")
            if kept is None and isinstance(ts, (int, float)) and (
                    not self.records or ts - self.records[-1].ts >= BEAT_S):
                kept = Record(float(ts), BEAT)
            if kept is not None:
                self.records.append(kept)
        return len(self.records) - before

    def prune(self, now: float) -> None:
        """Forget what no period shows any more: before the longest period and before the last "Bot started"."""
        longest = max(p for p in PERIODS.values() if p is not None)
        starts = [r.ts for r in self.records if r.event == "Bot started"]
        keep = min(now - longest, starts[-1] if starts else now)
        first = next((i for i, r in enumerate(self.records) if r.ts >= keep), len(self.records))
        # The state at `keep` comes from the record before it: keep that one too.
        state = next((i for i in range(first - 1, -1, -1) if self.records[i].event in STATE_EVENTS
                      or self.records[i].event.startswith("Paused: ")), first)
        del self.records[:min(first, state)]


@dataclass(frozen=True)
class Span:
    start: float
    end: float
    state: str  # PLAYING, PAUSED, UNAVAILABLE or OFF


@dataclass
class Hour:
    start: float
    bought: int = 0  # upgrades and equipment
    minigames: int = 0
    problems: int = 0


@dataclass
class Progress:
    start: float
    end: float
    seconds: Counter[str] = field(default_factory=Counter)  # by state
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
    hours: list[Hour] = field(default_factory=list)


def period_start(records: list[Record], now: float, period: float | None) -> float:
    """Where a period starts: `period` seconds ago, or at the last "Bot started" (else the first record)."""
    if period is not None:
        return now - period
    starts = [r.ts for r in records if r.event == "Bot started"]
    return starts[-1] if starts else (records[0].ts if records else now)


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
    p = Progress(start=start, end=now)
    for span in timeline(records, now):
        a, b = max(span.start, start), min(span.end, now)
        if b > a:
            p.spans.append(Span(a, b, span.state))
            p.seconds[span.state] += b - a
    first_hour = start - start % HOUR
    p.hours = [Hour(first_hour + i * HOUR) for i in range(int((now - first_hour) // HOUR) + 1)]
    # "Rage used" (when the bot sees the rage bar spent, by it or by hand) where the bot logs it; else the
    # Megahorde rages it pressed R for.
    rage_events = {"Rage used"} if any(r.event == "Rage used" for r in records) else {"MegaHorde Rage"}
    p.rage_logged = any(r.event in rage_events for r in records)
    last_bonus: float | None = None
    for r in records:
        if r.event in BONUS_EVENTS and r.percent is not None:
            last_bonus = r.percent
        if not start <= r.ts <= now:
            continue
        hour = p.hours[min(int((r.ts - first_hour) // HOUR), len(p.hours) - 1)]
        if r.event == "AutoUpgrade Done":
            p.upgrades += r.upgrades
            p.equipment += r.equipment
            hour.bought += r.upgrades + r.equipment
        elif r.event == "Ascended":
            p.ascensions.append((r.ts, last_bonus))
        elif r.event in BONUS_EVENTS and r.percent is not None:
            p.bonus.append((r.ts, r.percent))
        elif r.event == "Tree node bought":
            p.tree_nodes += 1
        elif r.event in MINIGAMES:
            p.minigames[MINIGAMES[r.event]] += 1
            hour.minigames += 1
        elif r.event == "Silver Box Collected":
            p.boxes += 1
        elif r.event == "Quest Claimed":
            p.quests += 1
        elif r.event in rage_events:
            p.rages += 1
        if r.event in ANOMALIES:
            p.problems += 1
            hour.problems += 1
    return p


def duration(seconds: float) -> str:
    """"7h 05m", "12m"."""
    minutes = int(seconds // 60)
    return f"{minutes // 60}h {minutes % 60:02d}m" if minutes >= 60 else f"{minutes}m"


def clock(ts: float) -> str:
    return time.strftime("%H:%M", time.localtime(ts))
