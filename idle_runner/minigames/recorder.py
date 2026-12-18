"""Recordings of the bonus stages the bot plays by sight: the frames it looked at and the decisions it made.
Not in the original.

Bonus Stage 1 is played by reading each frame (minigames/bs1.py). Whether its platforms are the same in every
run is still open (2026-12-18), and a played stage is the only way to see what the bot saw when a jump went
wrong. So every run keeps a folder under recordings/: frames/ (every RECORD_EVERY_MS, half size),
frames.jsonl ({"t": ms, "frame": "000012.png"}) and decisions.jsonl (one line per jump and per status
look), with times in ms from the start of the stage. Only the latest KEEP folders stay.

The frames are the ones the player grabbed anyway (no second capture fighting it for the screen), written by a
thread so a slow disk never delays a jump.
"""
import json
import queue
import shutil
import threading
from datetime import datetime
from pathlib import Path

import numpy as np

from idle_runner.png import write_png

RECORD_EVERY_MS = 100  # 10 fps: enough to compare layouts and to follow each jump
SCALE = 2
KEEP = 10  # recordings kept (each ~30-60 MB)
QUEUED_FRAMES = 30  # frames waiting for the writer; beyond it a frame is dropped (and counted)


class Recording:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        (folder / "frames").mkdir(parents=True, exist_ok=True)
        self._frames = (folder / "frames.jsonl").open("a", encoding="utf-8")
        self._decisions = (folder / "decisions.jsonl").open("a", encoding="utf-8")
        self.frames = 0
        self.dropped = 0
        self.last_frame_ms = -1e9
        self._queue: queue.Queue[tuple[str, np.ndarray] | None] = queue.Queue(QUEUED_FRAMES)
        self._writer = threading.Thread(target=self._write_loop, name="recording-writer", daemon=True)
        self._writer.start()

    def frame(self, t_ms: float, img: np.ndarray) -> None:
        """Keep `img` (the client area) if RECORD_EVERY_MS passed since the last one kept."""
        if t_ms - self.last_frame_ms < RECORD_EVERY_MS:
            return
        self.last_frame_ms = t_ms
        name = f"{self.frames + self.dropped:06d}.png"
        try:
            self._queue.put_nowait((name, img[::SCALE, ::SCALE].copy()))
        except queue.Full:
            self.dropped += 1
            return
        self.frames += 1
        self._frames.write(json.dumps({"t": round(t_ms, 1), "frame": name}) + "\n")

    def decision(self, t_ms: float, **fields: object) -> None:
        self._decisions.write(json.dumps({"t": round(t_ms, 1), **fields}) + "\n")

    def close(self) -> dict:
        self._queue.put(None)
        self._writer.join()
        self._frames.close()
        self._decisions.close()
        return {"frames": self.frames, "dropped_frames": self.dropped}

    def _write_loop(self) -> None:
        while (item := self._queue.get()) is not None:
            name, img = item
            write_png(self.folder / "frames" / name, img, level=1)


def start_recording(root: Path | None, name: str, keep: int = KEEP) -> Recording | None:
    """A new recording folder root/name-YYYYmmdd-HHMMSS, after removing all but the newest keep-1 of the same name;
    None without a root."""
    if root is None:
        return None
    root.mkdir(parents=True, exist_ok=True)
    old = sorted(p for p in root.glob(f"{name}-*") if p.is_dir())
    for folder in old[:max(len(old) - (keep - 1), 0)]:
        shutil.rmtree(folder, ignore_errors=True)
    return Recording(root / f"{name}-{datetime.now():%Y%m%d-%H%M%S}")
