"""Bonus Stage 1 played by sight. Not in the original, which skips it.

Before 2026-12-18 the bot let Bonus Stage 1's timer run out: the original has no timings for it, and the jumper's
blind taps got 0 of 15 orbs (2026-10-26, 10-28). Whether its layout repeats is unknown, so it isn't scripted like
Bonus Stage 2: every tick reads one frame and decides from what is on screen.

Measured on the black box of 2026-12-18 11:48 (4 fps, client coordinates):
- Flat ground with pits: grass top at y 464, dirt 7A444A (speckled BD7A57) from y ~480 under the grass tufts, and
  480-496 along its wavy edge. Pits show the pink sky or water (with a plank across: no ground). Some pillars
  stand lower. Pits were 108-316 px wide. Bushes are drawn over the grass: only dirt counts as ground.
- Bonus spheres: cyan rim 25E2CD, in arcs of 5-7 over pits and flat stretches, between y ~128 and ~231.
- The player stays at x ~120 (its scarf 18655B / 0D9E62 and face D9A066: ~530-650 px), the lowest of those ~43 px
  above its feet. It walks ~200 px/s in the countdown and runs ~485 px/s from "Go!", faster the longer the stage
  lasts (the player's report): the speed is measured on every frame, from how far the dirt's speckles moved.
Jumps, measured in the normal run on 2026-12-18 (Up held hold_ms, ~80 fps): the feet leave the ground ~80 ms after
the key goes down, then follow near-symmetric arcs, taller the longer Up is held up to 200 ms. The stage may jump
differently: each jump's measured apex scales the table (bounded), and both are logged.
"""
import logging
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from idle_runner.game import STUCK_MS, Game
from idle_runner.log import event
from idle_runner.minigames.recorder import Recording, start_recording

log = logging.getLogger(__name__)

# --- reading a frame (client coordinates) ---
DIRT = (0x7A, 0x44, 0x4A)
SPECK = (0xBD, 0x7A, 0x57)
SCAN_TOP = 250        # ground is searched from here down; the player and the spheres fly above
STEP = 4              # px per column of the ground profile
GRASS = 16            # the grass top is this far above the highest dirt nearby (464 over 480)
DIRT_BELOW = (6, 12)  # a dirt pixel is ground when dirt shows this far below too (not the player's dark brown)
EDGE_WINDOW = 6       # columns each side for that highest dirt (the dirt's edge waves 480-496)
PIT = 10_000          # the profile's "y" of a column without ground
PLAYER_COLOURS = ((0x18, 0x65, 0x5B), (0x0D, 0x9E, 0x62), (0xD9, 0xA0, 0x66))
PLAYER_BOX = (0, 60, 400, 640)  # left, top, right, bottom searched for the player
PLAYER_MIN_PX = 120
FEET_BELOW = 43       # feet under the lowest scarf/face pixel
RIM = (0x25, 0xE2, 0xCD)
ORB_TOP, ORB_BOTTOM = 70, 470  # the orb counter's own icon is above
ORB_R = 24            # a sphere is ~48 px across (11:48: centres 52 px apart in an arc)
SPEED_ROWS = (500, 700)

# --- the player and its jumps ---
PX = 120              # the player's x when it can't be seen
BACK, FRONT = 40, 50  # its body from x - BACK to x + FRONT
BODY_H = 100          # feet to the top of the head
FOOT = 12             # the feet stand on x - FOOT .. x + FOOT
SAFE_BACK = 20        # a landing needs ground this far behind the feet too (not the very end of a platform)
WALL_DY = 24          # ground higher than the feet by more than this is a wall
LIFT_MS = 80
RUN_AFTER_LANDING_MS = 120  # a landing needs this much ground ahead: time to see it and press again


@dataclass(frozen=True)
class Jump:
    hold_ms: int
    height: float  # apex above the take-off, px
    air_ms: float  # back at the take-off height after this long


JUMPS = (Jump(10, 115, 490), Jump(60, 145, 570), Jump(120, 205, 670), Jump(200, 270, 790))
SCALE_BOUNDS = (0.75, 1.35)

# --- deciding ---
DT_MS = 10            # simulation step
MIN_PLAN_SPEED = 150  # px/s: never plan slower (the countdown walk)
MAX_SPEED = 2000
SPEED_SMOOTHING = 0.35
EDGE_MARGIN_MS = 40   # look this much past the next tick + lift-off for the end of the ground
ORB_WAIT_MS = 1200    # a jump for spheres waits up to this long for a better moment (an arc is ~310 px, 0.6 s)
ORB_STEP_MS = 40
STRICT = 14           # px: the pickup box shrunk this much each way for the `centred` count
LOOKAHEAD_MS = 1500   # a pit closer than this counts for "last chance" jumps
FALL_FEET = 620       # feet lower than this: fallen into a pit
MISSING_FALL_MS = 400 # the player unseen this long after a jump: fallen (it respawns)
RESPAWN_MS = 2500     # unseen this long after a fall (11:48: ~2 s each time), play on from the ground alone
STATUS_EVERY_MS = 500


# --- reading a frame ---

def _is(img: np.ndarray, colour: tuple[int, int, int]) -> np.ndarray:
    """Pixels of exactly that colour (the game's pixel art: on the 11:48 frames the dirt, its speckles and the
    spheres' rim match exactly, 224,703 / 19,503 / 2,385 px, as many as with a tolerance of 30)."""
    r, g, b = colour
    return (img[..., 0] == r) & (img[..., 1] == g) & (img[..., 2] == b)


def surfaces(img: np.ndarray) -> np.ndarray:
    """The ground's top y for each STEP-px column (index = x // STEP), PIT where there is none."""
    sub = img[SCAN_TOP:, ::STEP]
    dirt = _is(sub, DIRT) | _is(sub, SPECK)
    a, b = DIRT_BELOW
    ground = dirt[:-b] & dirt[a:a - b] & dirt[b:]
    top = np.where(ground.any(axis=0), ground.argmax(axis=0) + SCAN_TOP, PIT)
    padded = np.pad(top, EDGE_WINDOW, constant_values=PIT)
    highest = sliding_window_view(padded, 2 * EDGE_WINDOW + 1).min(axis=1)
    return np.where(top >= PIT, PIT, highest - GRASS).astype(np.int32)


@dataclass(frozen=True)
class Player:
    x: float
    feet: float
    pixels: int


def find_player(img: np.ndarray) -> Player | None:
    left, top, right, bottom = PLAYER_BOX
    sub = img[top:bottom, left:right]
    mask = _is(sub, PLAYER_COLOURS[0]) | _is(sub, PLAYER_COLOURS[1]) | _is(sub, PLAYER_COLOURS[2])
    ys, xs = np.nonzero(mask)
    if len(xs) < PLAYER_MIN_PX:
        return None
    return Player(float(xs.mean()) + left, float(ys.max()) + top + FEET_BELOW, len(xs))


def find_orbs(img: np.ndarray) -> list[tuple[float, float]]:
    """Centres of the bonus spheres on screen (by their cyan rim). The topmost rim pixel left is a sphere's top: its
    sphere is the rim within ORB_R each side of it and 2 * ORB_R below."""
    rim = _is(img[ORB_TOP:ORB_BOTTOM], RIM)
    ys, xs = np.nonzero(rim)  # row by row: the first is the highest
    points = np.column_stack((xs, ys + ORB_TOP)).astype(np.float32)
    orbs: list[tuple[float, float]] = []
    while len(points) >= 8:
        dx, dy = points[:, 0] - points[0, 0], points[:, 1] - points[0, 1]
        near = (np.abs(dx) <= ORB_R + 2) & (dy >= 0) & (dy <= 2 * ORB_R + 2)
        group = points[near]
        if len(group) >= 8:
            orbs.append((float(group[:, 0].mean()), float(group[:, 1].mean())))
        points = points[~near]
    return orbs


def speckles(img: np.ndarray) -> np.ndarray:
    """Speckle pixels per column of the dirt band: what the speed is measured on."""
    top, bottom = SPEED_ROWS
    return _is(img[top:bottom:2], SPECK).sum(axis=0).astype(np.float32)


class Speed:
    """The ground's speed in px/s, from how far the speckles moved since the previous frame (smoothed). A frame
    identical to the previous one (the game hadn't redrawn yet) or without ground leaves it as it was."""

    def __init__(self, start: float = 200.0) -> None:
        self.value = start
        self.low = self.high = 0.0
        self._prev: tuple[float, np.ndarray] | None = None

    def update(self, t_ms: float, img: np.ndarray) -> float:
        signal = speckles(img)
        if self._prev is not None:
            prev_t, prev = self._prev
            dt = (t_ms - prev_t) / 1000
            if np.array_equal(signal, prev) or dt <= 0:
                return self.value  # a stale frame: wait for a newer one against the same previous
            if prev.sum() > 50 and signal.sum() > 50:
                shift = best_shift(prev, signal, min(int(MAX_SPEED * dt) + 10, len(signal) // 2))
                measured = shift / dt
                if measured > 1.6 * self.value + 150 and self.value > 300:
                    self._prev = (t_ms, signal)
                    return self.value  # one wild shift (a respawn, a banner over the dirt): not the speed
                self.value += SPEED_SMOOTHING * (measured - self.value)
                self.low = min(self.low or self.value, self.value)
                self.high = max(self.high, self.value)
        self._prev = (t_ms, signal)
        return self.value


def best_shift(prev: np.ndarray, now: np.ndarray, max_shift: int) -> float:
    """How many px `now` moved left from `prev` (sub-pixel, by a parabola through the best three)."""
    n = len(now)
    scores = np.array([float(np.dot(prev[s:], now[:n - s])) / (n - s) for s in range(max_shift + 1)])
    s = int(scores.argmax())
    if 0 < s < max_shift:
        a, b, c = scores[s - 1], scores[s], scores[s + 1]
        if a - 2 * b + c < 0:
            return s + 0.5 * (a - c) / (a - 2 * b + c)
    return float(s)


# --- simulating a run or a jump over the profile ---

@dataclass
class Physics:
    height: float = 1.0
    time: float = 1.0
    measured: int = 0

    def arc(self, jump: Jump) -> tuple[float, float]:
        return jump.height * self.height, jump.air_ms * self.time

    def learn(self, jump: Jump, apex_px: float, apex_ms: float) -> None:
        """Move the scales halfway to what this jump showed (its apex height and time), within SCALE_BOUNDS."""
        lo, hi = SCALE_BOUNDS
        h_seen, t_seen = apex_px / jump.height, apex_ms / (jump.air_ms / 2)
        self.height = float(np.clip(self.height + 0.5 * (h_seen - self.height), lo, hi))
        self.time = float(np.clip(self.time + 0.5 * (t_seen - self.time), lo, hi))
        self.measured += 1


@dataclass
class Outcome:
    ok: bool
    orbs: int
    end_ms: float  # when it lands, fails or the horizon ends
    reason: str    # "landed", "pit", "wall", "fell", "running"
    centred: int = 0  # spheres caught with a pickup box STRICT px smaller each way: the tie-break for timing


class Scene:
    """One frame's ground and spheres, with the window minimums the simulations look up."""

    def __init__(self, profile: np.ndarray, orbs: list[tuple[float, float]], extend: int = 400) -> None:
        self.profile = np.concatenate([profile, np.full(extend, profile[-1])])  # beyond the edge: as at the edge
        self.feet_min = self._window_min(2 * FOOT)
        self.body_min = self._window_min(BACK + FRONT)
        self.orbs = np.array(orbs, dtype=np.float32).reshape(-1, 2)

    def _window_min(self, width: int) -> np.ndarray:
        columns = width // STEP + 1
        padded = np.concatenate([self.profile, np.full(columns, self.profile[-1])])
        return sliding_window_view(padded, columns).min(axis=1)[:len(self.profile)]

    def _at(self, table: np.ndarray, x: np.ndarray) -> np.ndarray:
        return table[np.clip((x // STEP).astype(np.int64), 0, len(table) - 1)]

    def ground_under(self, x: float) -> int:
        return int(self._at(self.feet_min, np.array([x - FOOT]))[0])

    def simulate(self, px: float, feet: float, v: float, jump: Jump | None, delay_ms: float, physics: Physics,
                 horizon_ms: float = 0) -> Outcome:
        """Run on for delay_ms, press Up for `jump` (LIFT_MS later the feet leave), and follow it to its landing;
        `jump` None runs on for horizon_ms. The ground moves left at v px/s; the player stays at px."""
        if jump is None:
            height = air = 0.0
            end = horizon_ms
        else:
            height, air = physics.arc(jump)
            end = delay_ms + LIFT_MS + 2.2 * air
        t = np.arange(0, end + DT_MS, DT_MS, dtype=np.float64)
        moved = v * t / 1000
        under = self._at(self.feet_min, px - FOOT + moved)
        centre = self._at(self.profile, px + moved)  # running, the feet's middle must stay over ground
        body = self._at(self.body_min, px - BACK + moved)
        lift = delay_ms + LIFT_MS
        running = t < lift if jump is not None else np.ones(len(t), dtype=bool)
        tau = t - lift
        y = np.where(running, feet, feet - 4 * height * tau * (air - tau) / max(air * air, 1))
        events = []  # (index, ok, reason)
        if (stop := running & ((centre >= PIT) | (centre > feet + WALL_DY))).any():
            events.append((int(stop.argmax()), False, "pit"))
        if (blocked := body < y - WALL_DY).any():
            events.append((int(blocked.argmax()), False, "wall"))
        if jump is not None:
            falling = ~running & (tau > air / 2)
            reached = falling & (under < PIT) & (y >= under)
            if reached.any():
                i = int(reached.argmax())
                came_from_above = y[i - 1] <= under[i] + 6
                behind = self._at(self.profile, np.array([px - SAFE_BACK + moved[i]]))[0]
                ahead = self._at(self.profile, px + moved[i] + v * np.arange(0, RUN_AFTER_LANDING_MS + 1, 20) / 1000)
                room = bool((ahead < PIT).all())
                reason = "landed" if came_from_above and room else "short" if came_from_above else "wall"
                events.append((i, came_from_above and behind < PIT and room, reason))
            if (fell := ~running & (y > FALL_FEET + 100)).any():
                events.append((int(fell.argmax()), False, "fell"))
        if events:
            i, ok, reason = min(events, key=lambda e: e[0])
        else:
            i, ok, reason = len(t) - 1, jump is None, "running" if jump is None else "fell"
        return Outcome(ok, self._orbs(px, y[:i + 1], moved[:i + 1]), float(t[i]), reason,
                       self._orbs(px, y[:i + 1], moved[:i + 1], STRICT))

    def _orbs(self, px: float, y: np.ndarray, moved: np.ndarray, shrink: float = 0) -> int:
        if not len(self.orbs) or not len(y):
            return 0
        ox = self.orbs[:, 0:1] - moved[None, :]
        oy = self.orbs[:, 1:2]
        reach = ORB_R - shrink
        inside_x = (ox >= px - BACK - reach) & (ox <= px + FRONT + reach)
        inside_y = (oy >= y[None, :] - BODY_H - reach) & (oy <= y[None, :] + reach)
        return int((inside_x & inside_y).any(axis=1).sum())


def most_orbs_later(scene: Scene, px: float, feet: float, v: float, tick_ms: float, physics: Physics,
                    beat: tuple[int, int]) -> tuple[int, int]:
    """The best (spheres, centred) a safe jump pressed later (up to ORB_WAIT_MS) would get; stops once one beats
    `beat`. Among the moments catching as many spheres, the one with the most `centred` is the arc's middle: the
    real pickup box is only estimated, so the jump aims where a smaller one would still catch them.

    Live 2026-12-18 16:35, each arc: comparing with one tick later only, the bot jumped as soon as a jump caught
    the arc's first sphere (1 of 7, "no fewer a tick later") and got 5; its own model gave all 7 for the same jump
    pressed ~650 ms later, and safe. Running on must stay safe until then (simulate checks it)."""
    most = (0, 0)
    for delay in np.arange(max(tick_ms, ORB_STEP_MS), ORB_WAIT_MS, ORB_STEP_MS):
        for jump in JUMPS:
            outcome = scene.simulate(px, feet, v, jump, float(delay), physics)
            if outcome.ok:
                most = max(most, (outcome.orbs, outcome.centred))
        if most > beat:
            break
    return most


@dataclass(frozen=True)
class Decision:
    jump: Jump | None
    reason: str
    orbs: int = 0


def decide(scene: Scene, px: float, feet: float, v: float, tick_ms: float, physics: Physics) -> Decision:
    """Whether to jump now, and which jump.

    - The ground ends (or a wall comes) before the next look plus lift-off: jump now, the safe jump catching the
      most spheres (the shortest of those), else the longest.
    - A safe jump now catches spheres the run wouldn't, and no fewer than any safe jump pressed later
      (most_orbs_later): jump (its arc lines up best now).
    - A pit is coming, a safe jump exists now and none will a tick later: jump ("last chance").
    """
    v = max(v, MIN_PLAN_SPEED)
    now = [(jump, scene.simulate(px, feet, v, jump, 0, physics)) for jump in JUMPS]
    safe = [(j, o) for j, o in now if o.ok]
    best = max(safe, key=lambda jo: (jo[1].orbs, jo[1].centred, -jo[0].hold_ms)) if safe else None
    run = scene.simulate(px, feet, v, None, 0, physics, horizon_ms=tick_ms + LIFT_MS + EDGE_MARGIN_MS)
    if not run.ok:
        if best:
            return Decision(best[0], "edge", best[1].orbs)
        return Decision(JUMPS[-1], f"no safe jump ({run.reason})")
    if best and best[1].orbs:
        running = scene.simulate(px, feet, v, None, 0, physics, horizon_ms=best[1].end_ms)
        score = (best[1].orbs, best[1].centred)
        if best[1].orbs > running.orbs and score >= most_orbs_later(scene, px, feet, v, tick_ms, physics, score):
            return Decision(best[0], "orbs", best[1].orbs)
    ahead = scene.simulate(px, feet, v, None, 0, physics, horizon_ms=LOOKAHEAD_MS)
    clearing = [(j, o) for j, o in safe if o.end_ms > ahead.end_ms]  # over the pit, not short of it
    if not ahead.ok and clearing:
        later = [scene.simulate(px, feet, v, j, tick_ms, physics) for j in JUMPS]
        if not any(o.ok and o.end_ms > ahead.end_ms - tick_ms for o in later):
            j, o = max(clearing, key=lambda jo: (jo[1].orbs, -jo[0].hold_ms))
            return Decision(j, "last chance", o.orbs)
    return Decision(None, "run")


# --- playing ---

@dataclass
class Flight:
    jump: Jump
    pressed_ms: float
    feet: float
    land_ms: float  # predicted, from the press
    samples: list[tuple[float, float]] = field(default_factory=list)  # (ms after lift-off, feet)


@dataclass
class Stats:
    jumps: int = 0
    falls: int = 0
    reasons: dict[str, int] = field(default_factory=dict)


def play_bs1(game: Game, recordings: Path | None = None) -> str:
    """Play Bonus Stage 1 from just after the swipe until its fail screen (closed, after one Second Wind) or the
    run is back; returns how it ended."""
    from idle_runner.minigames.bonus_stage import RUN_SHOP, stage_fail, take_second_wind  # (circular)

    event("BonusStage1 by sight")
    w, h = game.size
    begin = game.now()
    recording = start_recording(recordings, "bonus-stage-1")
    speed, physics, stats = Speed(), Physics(), Stats()
    flight: Flight | None = None
    last_tick = begin
    tick_ms = 30.0
    seen_ms = begin
    fallen = False
    fallen_at = 0.0
    retried = False
    last_status = -1e9
    end = "time"
    try:
        while True:
            now = game.now()
            if now - begin > 3 * STUCK_MS:
                game.stuck("bonus_stage.bs1")
                break
            tick_ms += 0.2 * (min(now - last_tick, 200) - tick_ms)
            last_tick = now
            img = game.grab(game.ox, game.oy, game.ox + w - 1, game.oy + h - 1)
            t = now - begin
            if recording:
                recording.frame(t, img)
            fail_x, fail_y = 716 - game.ox, 600 - game.oy
            if (img[fail_y, fail_x] == (0xAF, 0x00, 0x00)).all():
                if not retried and take_second_wind(game, "BonusStage1"):
                    retried, flight = True, None
                    continue
                stage_fail(game, 1)
                end = "failed"
                break
            shop_x, shop_y = RUN_SHOP[0] - game.ox, RUN_SHOP[1] - game.oy
            if (img[shop_y, shop_x] == (0x98, 0x98, 0x98)).all():
                end = "over"
                break
            v = speed.update(now, img)
            scene = Scene(surfaces(img), find_orbs(img))
            player = find_player(img)
            if player is not None:
                seen_ms = now
            px = player.x if player else PX
            feet = player.feet if player else float(scene.ground_under(px))
            if flight is not None:
                since = now - flight.pressed_ms - LIFT_MS
                if player is not None:
                    flight.samples.append((since, player.feet))
                on_ground = player is not None and abs(player.feet - scene.ground_under(px)) <= 12
                due = now >= flight.pressed_ms + flight.land_ms - tick_ms  # the predicted landing (unseen player)
                down = (on_ground and since > 150) or (player is None and due) or (
                    now >= flight.pressed_ms + flight.land_ms + 300)
                lost = player is None and now - seen_ms > MISSING_FALL_MS
                if (player is not None and player.feet > FALL_FEET) or lost:
                    stats.falls += 1
                    fallen, fallen_at, flight = True, now, None
                    event("BonusStage1 fall", t=round(t), speed=round(v))
                    game.save_frame("bs1-fall")
                elif down:
                    _learn(flight, physics)
                    flight = None
                game.sleep(1)  # a new frame next time (with whole-frame reads, sleeping forgets the last one)
                continue
            if not fallen and player is not None and player.feet > FALL_FEET:  # ran into a pit
                stats.falls += 1
                fallen, fallen_at = True, now
                event("BonusStage1 fall", t=round(t), speed=round(v))
                game.save_frame("bs1-fall")
            if fallen:  # until it stands on the ground again after respawning
                standing = player is not None and abs(player.feet - scene.ground_under(px)) <= 12
                if not standing and not (player is None and now - fallen_at > RESPAWN_MS):
                    game.sleep(1)
                    continue
                fallen = False
            if feet >= PIT:
                game.sleep(1)
                continue
            decision = decide(scene, px, feet, v, tick_ms, physics)
            if recording and (decision.jump or t - last_status >= STATUS_EVERY_MS):
                last_status = t
                recording.decision(t, speed=round(v), px=round(px), feet=round(feet), seen=player is not None,
                                   orbs_on_screen=len(scene.orbs), reason=decision.reason,
                                   hold_ms=decision.jump.hold_ms if decision.jump else None,
                                   orbs=decision.orbs)
            if decision.jump is None:
                game.sleep(1)
                continue
            jump = decision.jump
            height, air = physics.arc(jump)
            pressed = game.now()
            game.hold(jump.hold_ms, 0)
            flight = Flight(jump, pressed, feet, LIFT_MS + air)
            stats.jumps += 1
            stats.reasons[decision.reason] = stats.reasons.get(decision.reason, 0) + 1
    finally:
        saved = recording.close() if recording else {}
    event("BonusStage1 played", end=end, jumps=stats.jumps, falls=stats.falls, reasons=stats.reasons,
          speed_min=round(speed.low), speed_max=round(speed.high), jump_height_scale=round(physics.height, 2),
          jump_time_scale=round(physics.time, 2), jumps_measured=physics.measured,
          recording=recording.folder.name if recording else None, **saved)
    return end


def _learn(flight: Flight, physics: Physics) -> None:
    """A jump's apex (its highest feet, if it came down again by 30 px) against the table."""
    if len(flight.samples) < 5:
        return
    times = np.array([s for s, _ in flight.samples])
    feet = np.array([f for _, f in flight.samples])
    i = int(feet.argmin())
    if 0 < i < len(feet) - 1 and feet[i:].max() - feet[i] >= 30 and times[i] > 0:
        physics.learn(flight.jump, flight.feet - feet[i], float(times[i]))
        log.debug("bs1 jump %d ms: apex %.0f px at %.0f ms -> scales %.2f/%.2f", flight.jump.hold_ms,
                  flight.feet - feet[i], times[i], physics.height, physics.time)
