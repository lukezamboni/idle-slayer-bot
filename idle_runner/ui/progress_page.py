"""The Progress page: how the bot's runs went over the last hours, mainly overnight. The numbers come from
ui/progress.py; this draws them: a summary, the ascension bonus over time and the bot's activity per hour, with the
time the bot was paused or couldn't play shaded behind both.
"""
import time
import tkinter as tk
from pathlib import Path
from tkinter import font as tkfont
from tkinter import ttk

from idle_runner.ui.activity import EventTail
from idle_runner.ui.i18n import t
from idle_runner.ui.progress import (HOUR, PAUSED, PERIODS, PLAYING, SILENT_S, UNAVAILABLE, History, Progress,
                                     clock, duration, summarize)
from idle_runner.ui.theme import PALETTE, panel

STATS = ("Time playing", "Time paused", "Game unavailable", "Ascensions", "Upgrades", "Equipment", "Tree nodes",
         "Minigames", "Silver boxes", "Quests claimed", "Rages", "Problems")
# The charts' colours, checked with the dataviz skill's validator on the panel colour (#231A29): inside the
# lightness band, and apart for colour-blind eyes. Each row is also named, so no colour is read alone.
BONUS = PALETTE.accent  # the dashboard's colour for ascensions
ROWS = (("bought", "Upgrades and equipment bought", "#D28E05"), ("minigames", "Minigames", "#00A888"),
        ("problems", "Problems", "#EB6263"))
GRID = "#3A2E42"  # recessive: a step above the panel
SHADE = {PAUSED: "#3D2D49", UNAVAILABLE: "#5A4766"}  # the unavailable one hatched (stippled)
STATE_NAMES = {PLAYING: "Running", PAUSED: "Paused", UNAVAILABLE: "Game unavailable"}
SHOWN_ASCENSIONS = 6  # the latest, in the summary: the chart has them all
LINE_GAP_S = 10 * 60  # bonus samples further apart (a pause, the bot off) are not joined


class ProgressPage(ttk.Frame):
    def __init__(self, parent: tk.Misc, events: Path) -> None:
        super().__init__(parent)
        self.history = History()
        self.tail = EventTail(events)  # from the start of the file: the hours before this window opened count
        self.period = tk.StringVar(value=next(iter(PERIODS)))
        self.drawn_at = 0.0
        self.progress: Progress | None = None

        bar = ttk.Frame(self)
        bar.pack(fill="x", pady=(0, 10))
        for name in PERIODS:
            ttk.Radiobutton(bar, text=t(name), value=name, variable=self.period, command=self.refresh).pack(
                side="left", padx=(0, 12))
        self.range_label = ttk.Label(bar, text="", style="Muted.TLabel")
        self.range_label.pack(side="right")

        summary = panel(self, t("Summary"))
        summary.outer.pack(fill="x", pady=(0, 14))
        grid = ttk.Frame(summary, style="Panel.TFrame")
        grid.pack(fill="x", pady=(8, 0))
        self.values: dict[str, ttk.Label] = {}
        self.cells: dict[str, ttk.Frame] = {}
        for column in range(6):  # equal columns: the Spanish names are longer
            grid.columnconfigure(column, weight=1, uniform="stat")
        for i, name in enumerate(STATS):
            cell = ttk.Frame(grid, style="Panel.TFrame")
            cell.grid(row=i // 6, column=i % 6, sticky="nw", padx=(0, 12), pady=(0, 8))
            self.cells[name] = cell
            self.values[name] = ttk.Label(cell, text="–", style="SmallStat.Panel.TLabel")
            self.values[name].pack(anchor="w")
            ttk.Label(cell, text=t(name), style="Muted.Panel.TLabel", wraplength=100).pack(anchor="w")
        self.ascended_label = ttk.Label(summary, text="", style="Panel.TLabel", wraplength=680, justify="left")
        self.ascended_label.pack(anchor="w", pady=(4, 0))
        self.minigames_label = ttk.Label(summary, text="", style="Panel.TLabel", wraplength=680, justify="left")
        self.minigames_label.pack(anchor="w", pady=(2, 0))

        charts = panel(self)  # the chart names its own rows
        charts.outer.pack(fill="both", expand=True)
        self.chart = Chart(charts)
        self.chart.pack(fill="both", expand=True)

    def follow(self, events: Path) -> None:
        """Read another events file (the log folder changed in Settings)."""
        if events != self.tail.path:
            self.tail = EventTail(events)
            self.history = History()
            self.drawn_at = 0.0

    def update_from_log(self, visible: bool, now: float | None = None) -> None:
        """Take in what the bot wrote since the last call; redraw if the page is shown and anything changed, or
        once a minute as the period moves on."""
        now = time.time() if now is None else now
        added = self.history.add(self.tail.read_new())
        if visible and (added or now - self.drawn_at >= 60):
            self.refresh(now)

    def refresh(self, now: float | None = None) -> None:
        now = time.time() if now is None else now
        self.drawn_at = now
        self.history.prune(now)
        p = self.progress = summarize(self.history.records, now, PERIODS[self.period.get()])
        self.range_label.configure(text=t("{start} to {end}", start=when(p.start, now), end=clock(p.end)))
        values = {"Time playing": duration(p.seconds[PLAYING]), "Time paused": duration(p.seconds[PAUSED]),
                  "Game unavailable": duration(p.seconds[UNAVAILABLE]), "Ascensions": len(p.ascensions),
                  "Upgrades": p.upgrades, "Equipment": p.equipment, "Tree nodes": p.tree_nodes,
                  "Minigames": sum(p.minigames.values()),
                  "Silver boxes": p.boxes, "Quests claimed": p.quests, "Rages": p.rages, "Problems": p.problems}
        for name, value in values.items():
            self.values[name].configure(text=str(value))
        self.values["Problems"].configure(foreground=PALETTE.danger_text if p.problems else PALETTE.gold)
        if p.rage_logged:
            self.cells["Rages"].grid()
        else:
            self.cells["Rages"].grid_remove()
        if p.ascensions:
            taken = "  ·  ".join(f"{clock(ts)} " + ("+?%" if pct is None else f"+{pct:g}%")
                                 for ts, pct in p.ascensions[-SHOWN_ASCENSIONS:])
            text = t("Ascended at: {list}", list=taken)
            if len(p.ascensions) > SHOWN_ASCENSIONS:
                text += "  " + t("(and {count} before)", count=len(p.ascensions) - SHOWN_ASCENSIONS)
            self.ascended_label.configure(text=text)
        else:
            self.ascended_label.configure(text=t("No ascensions in this period."))
        games = "  ·  ".join(f"{t(name)} ×{n}" for name, n in p.minigames.most_common())
        self.minigames_label.configure(text=t("Minigames: {list}", list=games) if games else "")
        self.chart.draw(p)


def when(ts: float, now: float) -> str:
    """The time, and the day if it isn't today: "13:05", "yesterday 13:05", "16/12 13:05"."""
    day, today = time.localtime(ts), time.localtime(now)
    if day[:3] == today[:3]:
        return clock(ts)
    if day[:3] == time.localtime(now - 86400)[:3]:
        return t("yesterday {time}", time=clock(ts))
    return time.strftime("%d/%m %H:%M", day)


class Chart(tk.Canvas):
    """The bonus line over per-hour activity rows, sharing one time axis; hover shows the values at a time."""

    def __init__(self, parent: tk.Misc) -> None:
        super().__init__(parent, width=740, height=330, bg=PALETTE.surface, highlightthickness=0, bd=0)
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
        if not p.spans and not p.bonus and not any(h.bought or h.minigames or h.problems for h in p.hours):
            self.create_text(width / 2, height / 2, text=t("Nothing logged in this period."), fill=PALETTE.muted,
                             font=self.font)
            return
        # Rows, top to bottom: the bonus (half the height), then the three activity rows, then the time labels.
        axis = height - line - 4
        top = line + 6
        row_h = (axis - top) * 0.5 / 3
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
        hours = (p.end - p.start) / HOUR
        step = next((s for s in (1, 2, 3, 4, 6, 12, 24) if (self.x1 - self.x0) / max(hours, 1) * s >= 64), 24)
        first = p.start - p.start % HOUR + HOUR
        tick = first
        while tick < p.end:
            if time.localtime(tick).tm_hour % step == 0:
                x = self.x(tick)
                self.create_line(x, top, x, bottom, fill=GRID)
                self.create_text(x, bottom + 3, text=clock(tick), anchor="n", fill=PALETTE.muted, font=self.font)
            tick += HOUR

    def draw_bonus(self, p: Progress, top: float) -> None:
        y_top, y_bottom = self.bonus_area
        self.create_text(self.x0, top + 2, text=t("Ascension bonus"), anchor="sw", fill=PALETTE.text, font="Strong")
        highest = max([pct for _, pct in p.bonus] + [pct or 0 for _, pct in p.ascensions] + [10])
        scale = next(s for s in (10, 20, 25, 50, 100, 200, 500, 1000, 10**9) if s >= highest)
        self.bonus_scale = scale
        for value in (0, scale / 2, scale):
            y = y_bottom - value / scale * (y_bottom - y_top)
            self.create_line(self.x0, y, self.x1, y, fill=GRID)
            self.create_text(self.x0 - 6, y, text=f"+{value:g}%", anchor="e", fill=PALETTE.muted, font=self.font)

        def y_of(pct: float) -> float:
            return y_bottom - pct / scale * (y_bottom - y_top)

        run: list[float] = []
        last_ts = None
        for ts, pct in p.bonus:
            if last_ts is not None and ts - last_ts > LINE_GAP_S and len(run) >= 4:
                self.create_line(*run, fill=BONUS, width=2, capstyle="round", joinstyle="round")
                run = []
            elif last_ts is not None and ts - last_ts > LINE_GAP_S:
                run = []
            run += [self.x(ts), y_of(pct)]
            last_ts = ts
        if len(run) >= 4:
            self.create_line(*run, fill=BONUS, width=2, capstyle="round", joinstyle="round")
        labelled = -1e9
        for ts, pct in p.ascensions:  # a dashed line down the chart, a ringed dot at the bonus it was taken at
            x = self.x(ts)
            self.create_line(x, y_top, x, y_bottom, fill=PALETTE.muted, dash=(2, 3))
            if pct is not None:
                y = y_of(pct)
                self.create_oval(x - 5, y - 5, x + 5, y + 5, fill=BONUS, outline=PALETTE.surface, width=2)
                if x - labelled > 48:  # a label where it fits
                    self.create_text(x, y - 8, text=f"+{pct:g}%", anchor="s", fill=PALETTE.text, font=self.font)
                    labelled = x

    def draw_row(self, p: Progress, key: str, name: str, colour: str, bar_top: float, base: float) -> None:
        peak = max((getattr(h, key) for h in p.hours), default=0)
        self.create_text(self.x0, bar_top - 2, text=f"{t(name)} {t('per hour')}", anchor="sw", fill=PALETTE.text,
                         font=self.font)
        self.create_line(self.x0, base, self.x1, base, fill=GRID)
        if not peak:
            self.create_text(self.x1, bar_top - 2, text=t("none"), anchor="se", fill=PALETTE.muted, font=self.font)
            return
        labelled = False
        for hour in p.hours:
            value = getattr(hour, key)
            if not value:
                continue
            a, b = self.x(max(hour.start, p.start)), self.x(min(hour.start + HOUR, p.end))
            y = base - max(value / peak * (base - bar_top), 2)
            self.create_rectangle(a + 1, y, max(b - 1, a + 2), base, fill=colour, width=0)  # 2px gap between hours
            if value == peak and not labelled:  # the peak hour only: no number on every bar
                self.create_text((a + b) / 2, y - 1, text=str(value), anchor="s", fill=PALETTE.text, font=self.font)
                labelled = True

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
        lines = [clock(ts)]
        state = next((s.state for s in p.spans if s.start <= ts < s.end), None)
        lines.append(t(STATE_NAMES[state]) if state else t("Bot off"))
        near = [(abs(sample_ts - ts), pct) for sample_ts, pct in p.bonus if abs(sample_ts - ts) <= SILENT_S / 3]
        if near:
            lines.append(t("Bonus +{percent}%", percent=f"{min(near)[1]:g}"))
        hour = next((h for h in p.hours if h.start <= ts < h.start + HOUR), None)
        if hour:
            lines.append(t("{start} to {end}", start=clock(hour.start), end=clock(hour.start + HOUR)) + ":")
            for key, name, _, _, _ in self.rows:
                lines.append(f"  {t(name)}: {getattr(hour, key)}")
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
