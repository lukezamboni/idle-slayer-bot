"""The Progress page: how the bot's runs went over the last hours or days, mainly overnight. The numbers come from
ui/progress.py; this draws them: how the period's time was spent, what the bot did (with a rate per hour of play
and a comparison with the period before), the ascension bonus over time and the bot's activity per bucket of time,
with the time the bot was paused or couldn't play shaded behind both.
"""
import time
import tkinter as tk
from pathlib import Path
from tkinter import font as tkfont
from tkinter import ttk

from idle_runner.ui.i18n import t
from idle_runner.ui.progress import (BUCKET_NAMES, COMPARED, DAY, DEFAULT_PERIOD, HOUR, OFF, PAUSED, PERIODS,
                                     PLAYING, SHORT, SILENT_S, UNAVAILABLE, History, LogReader, Progress, bonus_scale,
                                     change, clock, duration, local_floor, pace, previous, rate, summarize)
from idle_runner.ui.theme import PALETTE, panel

# The counted tiles, in order (Rages only shows once the log has a rage).
STATS = ("Ascensions", "Upgrades", "Equipment", "Tree nodes", "Minigames", "Silver boxes", "Quests claimed", "Rages",
         "Problems")
TILE_COLUMNS = 5
# The charts' colours, checked with the dataviz skill's validator on the panel colour (#231A29): inside the
# lightness band, and apart for colour-blind eyes. Each row is also named, so no colour is read alone.
BONUS = PALETTE.accent  # the dashboard's colour for ascensions
ROWS = (("bought", "Upgrades and equipment bought", "#D28E05"), ("minigames", "Minigames", "#00A888"),
        ("problems", "Problems", "#EB6263"))
GRID = "#3A2E42"  # recessive: a step above the panel
DAY_GRID = "#54445F"  # midnight, a step stronger
SHADE = {PAUSED: "#3D2D49", UNAVAILABLE: "#5A4766"}  # behind the charts; the unavailable one hatched (stippled)
# The time bar's segments (validated like the rows); "Game unavailable" hatched and "Bot off" an outline, and every
# segment named with its time in the legend under it.
TIME_PARTS = ((PLAYING, "Running", "#3FA06A"), (PAUSED, "Paused", "#9B7FD0"),
              (UNAVAILABLE, "Game unavailable", "#5A4766"), (OFF, "Bot off", PALETTE.raised))
STATE_NAMES = {PLAYING: "Running", PAUSED: "Paused", UNAVAILABLE: "Game unavailable"}
# The arrows' colours: text colours (contrast 8.1 and 6.7 on the panel), with the arrow itself saying which way.
BETTER, WORSE = "#5BC97A", PALETTE.danger_text
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
SHOWN_ASCENSIONS = 3  # the latest, in the summary: the chart has them all
DASHED_ASCENSIONS = 40  # more than this in the chart: dots only, the dashed lines would cover it
LABELLED_ASCENSIONS = 16  # more than this: no labels on the dots (hover has them)
MARKED_READINGS = 3  # off-scale readings named, the highest first (the others get their caret only)
LINE_GAP_S = 10 * 60  # bonus samples further apart (a pause, the bot off) are not joined
TICK_STEPS = (5 * 60, 10 * 60, 15 * 60, 30 * 60, HOUR, 2 * HOUR, 3 * HOUR, 4 * HOUR, 6 * HOUR, 12 * HOUR, DAY)


class ProgressPage(ttk.Frame):
    def __init__(self, parent: tk.Misc, events: Path) -> None:
        super().__init__(parent)
        self.history = History()
        self.reader = LogReader(events)  # the last weeks of the file: the hours before this window opened count
        self.period = tk.StringVar(value=DEFAULT_PERIOD)
        self.drawn_at = 0.0
        self.progress: Progress | None = None
        self.before: Progress | None = None
        self.clock = time.time  # tests set their own

        bar = ttk.Frame(self)
        bar.pack(fill="x", pady=(0, 10))
        self.buttons: dict[str, ttk.Button] = {}
        for name in PERIODS:
            button = ttk.Button(bar, text=t(SHORT[name]), style="Segment.TButton", takefocus=True,
                                width=-len(t(SHORT[name])), command=lambda name=name: self.choose(name))
            button.pack(side="left", padx=(0, 2))
            self.buttons[name] = button
        self.range_label = ttk.Label(bar, text="", style="Muted.TLabel")
        self.range_label.pack(side="right")

        summary = panel(self)
        summary.outer.pack(fill="x", pady=(0, 12))
        self.time_bar = TimeBar(summary)
        self.time_bar.pack(fill="x")
        self.grid_frame = ttk.Frame(summary, style="Panel.TFrame")
        self.grid_frame.pack(fill="x", pady=(8, 0))
        for column in range(TILE_COLUMNS):  # equal columns: the Spanish names are longer
            self.grid_frame.columnconfigure(column, weight=1, uniform="stat")
        self.values: dict[str, ttk.Label] = {}
        self.rates: dict[str, ttk.Label] = {}
        self.deltas: dict[str, ttk.Label] = {}
        self.cells: dict[str, ttk.Frame] = {}
        for name in STATS:
            cell = ttk.Frame(self.grid_frame, style="Panel.TFrame")
            self.cells[name] = cell
            top = ttk.Frame(cell, style="Panel.TFrame")
            top.pack(anchor="w")
            self.values[name] = ttk.Label(top, text="–", style="TileStat.Panel.TLabel")
            self.values[name].pack(side="left")
            self.deltas[name] = ttk.Label(top, text="", style="Muted.Panel.TLabel")
            self.deltas[name].pack(side="left", padx=(6, 0), anchor="s", pady=(0, 2))
            ttk.Label(cell, text=t(name), style="Panel.TLabel").pack(anchor="w")
            self.rates[name] = ttk.Label(cell, text="", style="Muted.Panel.TLabel")
            self.rates[name].pack(anchor="w")
        self.caption = ttk.Label(summary, text="", style="Muted.Panel.TLabel")
        self.caption.pack(anchor="w", pady=(0, 4))
        self.ascended_label = self.line(summary)
        self.minigames_label = self.line(summary)
        self.problems_label = self.line(summary)

        charts = panel(self)  # the chart names its own rows
        charts.outer.pack(fill="both", expand=True)
        self.chart = Chart(charts)
        self.chart.pack(fill="both", expand=True)
        self.show_choice()

    @staticmethod
    def line(parent: tk.Misc) -> ttk.Label:
        label = ttk.Label(parent, text="", style="Panel.TLabel")
        label.pack(anchor="w", fill="x", pady=(1, 0))
        return label

    def fit(self, start: str, items: list[str], more: str = "") -> str:
        """`start` and as many of `items` as fit on one line of the summary (`more` names the rest: {count})."""
        font = tkfont.nametofont("TkDefaultFont")
        width = self.grid_frame.winfo_width()
        width = width - 8 if width > 1 else 680
        text = start + items[0] if items else start
        for i in range(1, len(items)):
            longer = text + "  ·  " + items[i]
            rest = "  ·  " + t(more, count=len(items) - i - 1) if more and i < len(items) - 1 else ""
            if font.measure(longer + rest) > width:
                return text + ("  ·  " + t(more, count=len(items) - i) if more else "")
            text = longer
        return text

    def choose(self, name: str) -> None:
        self.period.set(name)
        self.show_choice()
        self.refresh()

    def show_choice(self) -> None:
        for name, button in self.buttons.items():
            button.configure(style="Current.Segment.TButton" if name == self.period.get() else "Segment.TButton")

    def follow(self, events: Path) -> None:
        """Read another events file (the log folder changed in Settings)."""
        if events != self.reader.path:
            self.reader = LogReader(events)
            self.history = History()
            self.drawn_at = 0.0

    def update_from_log(self, visible: bool, now: float | None = None) -> None:
        """Take in what the bot wrote since the last call; redraw if the page is shown and anything changed, or
        once a minute as the period moves on."""
        now = self.clock() if now is None else now
        added = self.history.add_lines(self.reader.read_new(now))
        if visible and (added or now - self.drawn_at >= 60):
            self.refresh(now)

    def refresh(self, now: float | None = None) -> None:
        now = self.clock() if now is None else now
        self.drawn_at = now
        self.history.prune(now)
        name = self.period.get()
        records = self.history.records
        p = self.progress = summarize(records, now, PERIODS[name])
        before = self.before = previous(records, now, PERIODS[name])
        self.range_label.configure(text=f"{t(name)} · " + t("{start} to {end}", start=when(p.start, now),
                                                              end=clock(p.end)))
        self.time_bar.draw(p)
        self.show_counts(p, before)
        self.show_lines(p, now)
        self.chart.draw(p)

    def show_counts(self, p: Progress, before: Progress | None) -> None:
        counts = p.counts()
        played = p.seconds[PLAYING] / HOUR
        shown = [name for name in STATS if name != "Rages" or p.rage_logged]
        for name in STATS:
            self.cells[name].grid_remove()
        for i, name in enumerate(shown):
            self.cells[name].grid(row=i // TILE_COLUMNS, column=i % TILE_COLUMNS, sticky="nw", padx=(0, 12),
                                  pady=(0, 4))
        for name, value in counts.items():
            self.values[name].configure(text=f"{value:,}")
            self.rates[name].configure(text=t("{rate}/h", rate=rate(value, played)) if played >= 1 / 6 else "")
            text, colour = arrow(name, value, before.counts()[name] if before else None)
            self.deltas[name].configure(text=text, foreground=colour)
        self.values["Problems"].configure(foreground=PALETTE.danger_text if p.problems else PALETTE.gold)
        compared = COMPARED.get(self.period.get())
        parts = [t("/h: per hour the bot played")] if played >= 1 / 6 else []
        if compared:
            parts.append(t(compared) if before else t("nothing logged before to compare with"))
        self.caption.configure(text="  ·  ".join(parts))

    def show_lines(self, p: Progress, now: float) -> None:
        if p.ascensions:
            every, bonus = pace(p)
            parts = [t("Ascended {count}×", count=len(p.ascensions))]
            if every is not None:
                parts.append(t("every ~{every}", every=duration(every)))
            if bonus is not None and len(p.ascensions) > 1:
                parts.append(t("at +{bonus}% on average", bonus=number(bonus)))
            latest = [f"{when(ts, now)} " + ("+?%" if pct is None else f"+{number(pct)}%")
                      for ts, pct in reversed(p.ascensions[-SHOWN_ASCENSIONS:])]
            self.ascended_label.configure(text=self.fit(", ".join(parts) + ".  " + t("Latest: {list}", list=""),
                                                        latest))
        else:
            self.ascended_label.configure(text=t("No ascensions in this period."))
        games = "  ·  ".join(f"{t(name)} ×{n}" for name, n in p.minigames.most_common())
        self.minigames_label.configure(text=t("Minigames: {list}", list=games) if games else "")
        kinds = [f"{t(name)} ×{n}" for name, n in p.problem_kinds.most_common()]
        self.problems_label.configure(text=self.fit(t("Problems: {list}", list=""), kinds, "{count} more kinds")
                                      if kinds else "")
        for label in (self.ascended_label, self.minigames_label, self.problems_label):  # no empty lines
            label.pack_forget()
            if label.cget("text"):
                label.pack(anchor="w", fill="x", pady=(1, 0))


def arrow(name: str, now: int, before: int | None) -> tuple[str, str]:
    """The arrow beside a count and its colour: up is better for everything but problems."""
    if before is None:
        return "", PALETTE.muted
    if now == before:
        return ("=" if now else ""), PALETTE.muted
    good = (now < before) if name == "Problems" else (now > before)
    fraction = change(now, before)
    text = ("▲ " if now > before else "▼ ") + (t("new") if fraction is None else f"{abs(fraction):.0%}")
    return text, BETTER if good else WORSE


def number(value: float) -> str:
    return f"{value:.1f}".removesuffix(".0")


def when(ts: float, now: float) -> str:
    """The time, and the day if it isn't today: "13:05", "yesterday 13:05", "16/12 13:05"."""
    day, today = time.localtime(ts), time.localtime(now)
    if day[:3] == today[:3]:
        return clock(ts)
    if day[:3] == time.localtime(now - 86400)[:3]:
        return t("yesterday {time}", time=clock(ts))
    return time.strftime("%d/%m %H:%M", day)


def day_name(ts: float) -> str:
    """"Wed 18"."""
    day = time.localtime(ts)
    return f"{t(WEEKDAYS[day.tm_wday])} {day.tm_mday}"


class TimeBar(tk.Canvas):
    """How the period's time was spent: one bar split by state, and a legend naming each part with its time."""

    def __init__(self, parent: tk.Misc) -> None:
        super().__init__(parent, height=46, bg=PALETTE.surface, highlightthickness=0, bd=0)
        self.font = tkfont.nametofont("TkDefaultFont")
        self.parts: dict[str, str] = {}  # state: its legend text (for tests)
        self.progress: Progress | None = None
        self.bind("<Configure>", lambda e: self.progress and self.draw(self.progress))

    def draw(self, p: Progress) -> None:
        self.progress = p
        self.delete("all")
        width = self.winfo_width() if self.winfo_width() > 1 else 700
        total = max(sum(p.seconds.values()), 1)
        x = 0.0
        shown = [(state, name, colour) for state, name, colour in TIME_PARTS if p.seconds[state] >= 30]
        for i, (state, _, colour) in enumerate(shown):
            w = p.seconds[state] / total * width
            right = width if i == len(shown) - 1 else x + w - 2  # a 2px gap between parts
            kwargs = {"stipple": "gray50"} if state == UNAVAILABLE else {}
            outline = PALETTE.muted if state == OFF else ""
            if right - x >= 1:
                self.create_rectangle(x, 0, right, 14, fill=colour, outline=outline, **kwargs)
            x += w
        self.parts = {}
        line = self.font.metrics("linespace")
        lx, ly = 0, 22
        for state, name, colour in TIME_PARTS:
            if state != PLAYING and p.seconds[state] < 30:
                continue
            text = f"{t(name)} {duration(p.seconds[state])} · {p.seconds[state] / total:.0%}"
            self.parts[state] = text
            item_w = self.font.measure(text) + 22
            if lx and lx + item_w > width:
                lx, ly = 0, ly + line + 4
            mid = ly + line / 2
            kwargs = {"stipple": "gray50"} if state == UNAVAILABLE else {}
            self.create_rectangle(lx, mid - 5, lx + 10, mid + 5, fill=colour,
                                  outline=PALETTE.muted if state == OFF else "", **kwargs)
            self.create_text(lx + 16, ly, text=text, anchor="nw", fill=PALETTE.text, font=self.font)
            lx += item_w + 14
        height = ly + line + 2
        if int(self.cget("height")) != height:
            self.configure(height=height)


class Chart(tk.Canvas):
    """The bonus line over activity rows, sharing one time axis; hover shows the values at a time."""

    def __init__(self, parent: tk.Misc) -> None:
        super().__init__(parent, width=740, height=300, bg=PALETTE.surface, highlightthickness=0, bd=0)
        self.progress: Progress | None = None
        self.rows: list[tuple[str, str, str, float, float]] = []  # (key, name, colour, bar top, baseline)
        self.font = tkfont.nametofont("TkDefaultFont")
        self.x0 = self.x1 = 0.0
        self.bind("<Configure>", lambda e: self.progress and self.draw(self.progress))
        self.bind("<Motion>", self.hover)
        self.bind("<Leave>", lambda e: self.delete("hover"))

    def area(self) -> tuple[int, int]:  # a canvas not shown yet (tests, a hidden page) has its asked size
        width, height = self.winfo_width(), self.winfo_height()
        return (width, height) if width > 1 else (int(self.cget("width")), int(self.cget("height")))

    def x(self, ts: float) -> float:
        p = self.progress
        assert p is not None
        return self.x0 + (ts - p.start) / max(p.end - p.start, 1) * (self.x1 - self.x0)

    def draw(self, p: Progress) -> None:
        self.progress = p
        self.rows = []
        self.delete("all")
        width, height = self.area()
        line = self.font.metrics("linespace")
        self.x0, self.x1 = 44.0, width - 12.0
        if not p.spans and not p.bonus and not any(b.bought or b.minigames or b.problems for b in p.buckets):
            self.create_text(width / 2, height / 2, text=t("Nothing logged in this period."), fill=PALETTE.muted,
                             font=self.font)
            return
        # Rows, top to bottom: the bonus (half the height), then the three activity rows, then the time labels.
        axis = height - line - 4
        top = line + 6
        row_h = (axis - top) * 0.45 / 3
        bonus_bottom = axis - 3 * row_h - 10
        y = bonus_bottom + 10
        for key, name, colour in ROWS:
            self.rows.append((key, name, colour, y + line + 2, y + row_h - 4))
            y += row_h
        self.bonus_area = (top + line + 4, bonus_bottom)

        for span in p.spans:  # behind everything
            if span.state in SHADE:
                kwargs = {"stipple": "gray50"} if span.state == UNAVAILABLE else {}
                self.create_rectangle(self.x(span.start), top + line, self.x(span.end), axis, fill=SHADE[span.state],
                                      width=0, **kwargs)
        self.draw_time_axis(p, top + line, axis)
        self.draw_bonus(p, top)
        for key, name, colour, bar_top, base in self.rows:
            self.draw_row(p, key, name, colour, bar_top, base)
        self.draw_legend(width, top - line - 2)

    def draw_time_axis(self, p: Progress, top: float, bottom: float) -> None:
        """Ticks a round step apart (at least ~60 px), on local time; midnight named by its day."""
        length = max(p.end - p.start, 1)
        per_s = (self.x1 - self.x0) / length
        gap = max(self.font.measure("Wed 18"), self.font.measure("00:00")) + 18
        step = next((s for s in TICK_STEPS if s * per_s >= gap), DAY)
        tick = local_floor(p.start, step) + step
        width, _ = self.area()
        while tick < p.end:
            x = self.x(tick)
            midnight = time.localtime(tick)[3:5] == (0, 0)
            label = day_name(tick) if midnight else clock(tick)
            self.create_line(x, top, x, bottom, fill=DAY_GRID if midnight else GRID)
            if x + self.font.measure(label) / 2 <= width - 2:  # a label cut by the edge is left out
                self.create_text(x, bottom + 3, text=label, anchor="n", fill=PALETTE.text if midnight else PALETTE.muted,
                                 font=self.font)
            tick = local_floor(tick + step + HOUR, step) if step >= DAY else tick + step  # DST: back on midnight

    def draw_bonus(self, p: Progress, top: float) -> None:
        y_top, y_bottom = self.bonus_area
        self.create_text(self.x0, top + 2, text=t("Ascension bonus"), anchor="sw", fill=PALETTE.text, font="Strong")
        scale = self.bonus_scale = bonus_scale(p)
        for value in (0, scale / 2, scale):
            y = y_bottom - value / scale * (y_bottom - y_top)
            self.create_line(self.x0, y, self.x1, y, fill=GRID)
            self.create_text(self.x0 - 6, y, text=f"+{value:g}%", anchor="e", fill=PALETTE.muted, font=self.font)

        def y_of(pct: float) -> float:
            return y_bottom - min(pct, scale) / scale * (y_bottom - y_top)

        run: list[float] = []
        last_ts = None
        for ts, pct in p.bonus:
            if last_ts is not None and ts - last_ts > LINE_GAP_S:
                if len(run) >= 4:
                    self.create_line(*run, fill=BONUS, width=2, capstyle="round", joinstyle="round")
                run = []
            run += [self.x(ts), y_of(pct)]
            last_ts = ts
        if len(run) >= 4:
            self.create_line(*run, fill=BONUS, width=2, capstyle="round", joinstyle="round")
        # Readings above the scale: a caret at the top edge; the highest few, far enough apart, named.
        over = sorted(((pct, self.x(ts)) for ts, pct in p.bonus if pct > scale), reverse=True)
        for _, x in over:
            self.create_polygon(x - 5, y_top + 1, x + 5, y_top + 1, x, y_top - 5, fill=BONUS, outline="")
        named: list[tuple[float, float]] = []  # (left, right) of each name, drawn last on a backing
        names: list[tuple[float, str]] = []
        for pct, x in over:
            text = f"+{number(pct)}%"
            left, right = x + 7, x + 7 + self.font.measure(text)
            if len(named) < MARKED_READINGS and right < self.x1 and all(right + 8 < a or left > b + 8
                                                                      for a, b in named):
                named.append((left, right))
                names.append((left, text))
        labelled = -1e9 if len(p.ascensions) <= LABELLED_ASCENSIONS else 1e9
        dashed = len(p.ascensions) <= DASHED_ASCENSIONS
        for ts, pct in p.ascensions:  # a dashed line down the chart, a ringed dot at the bonus it was taken at
            x = self.x(ts)
            if dashed:
                self.create_line(x, y_top, x, y_bottom, fill=PALETTE.muted, dash=(2, 3))
            if pct is not None:
                y = y_of(pct)
                self.create_oval(x - 5, y - 5, x + 5, y + 5, fill=BONUS, outline=PALETTE.surface, width=2)
                if x - labelled > 52 and pct <= scale and y - 8 - self.font.metrics("linespace") > y_top - 4 and all(
                        x + 26 < a or x - 26 > b for a, b in named):  # where it fits (off-scale: its caret)
                    self.create_text(x, y - 8, text=f"+{number(pct)}%", anchor="s", fill=PALETTE.text,
                                     font=self.font)
                    labelled = x
        for left, text in names:
            item = self.create_text(left, y_top - 2, text=text, anchor="w", fill=PALETTE.text, font=self.font)
            backing = self.create_rectangle(*self.bbox(item), fill=PALETTE.surface, width=0)
            self.tag_raise(item, backing)

    def draw_row(self, p: Progress, key: str, name: str, colour: str, bar_top: float, base: float) -> None:
        peak = max((getattr(b, key) for b in p.buckets), default=0)
        self.create_text(self.x0, bar_top - 2, text=f"{t(name)} {t(BUCKET_NAMES[p.bucket_s])}", anchor="sw",
                         fill=PALETTE.text, font=self.font)
        self.create_line(self.x0, base, self.x1, base, fill=GRID)
        self.create_text(self.x1, bar_top - 2, text=t("peak {value}", value=f"{peak:,}") if peak else t("none"),
                         anchor="se", fill=PALETTE.muted, font=self.font)
        for bucket in p.buckets:
            value = getattr(bucket, key)
            if not value:
                continue
            a, b = self.x(max(bucket.start, p.start)), self.x(min(bucket.start + p.bucket_s, p.end))
            y = base - max(value / peak * (base - bar_top), 2)
            self.create_rectangle(a + 1, y, max(b - 1, a + 2), base, fill=colour, width=0)  # 2px gap between bars

    def draw_legend(self, width: int, y: float) -> None:
        x = width - 12
        for text, draw in ((t("Ascension"), "dot"), (t("Game unavailable"), UNAVAILABLE), (t("Paused"), PAUSED)):
            item = self.create_text(x, y + 1, text=text, anchor="ne", fill=PALETTE.text, font=self.font)
            left = self.bbox(item)[0]
            mid = y + self.font.metrics("linespace") / 2 + 1
            if draw == "dot":
                self.create_oval(left - 16, mid - 5, left - 6, mid + 5, fill=BONUS, outline=PALETTE.surface, width=2)
            else:
                kwargs = {"stipple": "gray50"} if draw == UNAVAILABLE else {}
                self.create_rectangle(left - 18, mid - 6, left - 6, mid + 6, fill=SHADE[draw], outline=PALETTE.muted,
                                      **kwargs)
            x = left - 30

    def hover(self, event: tk.Event) -> None:
        self.delete("hover")
        p = self.progress
        if p is None or not self.rows or not self.x0 <= event.x <= self.x1:
            return
        ts = p.start + (event.x - self.x0) / (self.x1 - self.x0) * (p.end - p.start)
        lines = [when(ts, p.end)]
        state = next((s.state for s in p.spans if s.start <= ts < s.end), None)
        lines.append(t(STATE_NAMES[state]) if state else t("Bot off"))
        near = [(abs(sample_ts - ts), pct) for sample_ts, pct in p.bonus if abs(sample_ts - ts) <= SILENT_S / 3]
        if near:
            lines.append(t("Bonus +{percent}%", percent=number(min(near)[1])))
        bucket = next((b for b in p.buckets if b.start <= ts < b.start + p.bucket_s), None)
        if bucket:
            lines.append(t("{start} to {end}", start=when(max(bucket.start, p.start), p.end),
                           end=clock(min(bucket.start + p.bucket_s, p.end))) + ":")
            for key, name, _, _, _ in self.rows:
                lines.append(f"  {t(name)}: {getattr(bucket, key):,}")
        _, height = self.area()
        self.create_line(event.x, self.bonus_area[0], event.x, self.rows[-1][4], fill=PALETTE.text, tags="hover")
        text = self.create_text(0, 0, text="\n".join(lines), anchor="nw", fill=PALETTE.text, font=self.font,
                                tags="hover")
        x1, y1, x2, y2 = self.bbox(text)
        w, h = x2 - x1 + 16, y2 - y1 + 12
        left = event.x + 14 if event.x + 14 + w < self.x1 else event.x - 14 - w
        top = min(max(event.y - h / 2, 0), height - h)
        self.coords(text, left + 8, top + 6)
        box = self.create_rectangle(left, top, left + w, top + h, fill=PALETTE.bg, outline=PALETTE.frame, tags="hover")
        self.tag_raise(text, box)
