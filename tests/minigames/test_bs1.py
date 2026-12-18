import json
from pathlib import Path

import numpy as np
import pytest

from idle_runner.minigames import bs1
from idle_runner.minigames.bs1 import (JUMPS, LIFT_MS, PIT, PX, Physics, Scene, Speed, decide, find_orbs,
                                       find_player, play_bs1, surfaces)
from tests.fakes import OFFSET, FakeBackend

GROUND = 464
SKY = (0xFF, 0xAA, 0xF3)
GRASS_COLOUR = (0x3F, 0xC7, 0x78)
RNG = np.random.default_rng(7)
SPECKS = RNG.random((260, 4096)) < 0.03  # the dirt's speckles, in world x (repeats every 4096 px)


def blank() -> np.ndarray:
    img = np.empty((720, 1280, 3), dtype=np.uint8)
    img[:] = SKY
    return img


def draw_ground(img: np.ndarray, left: int, right: int, top: int = GROUND, world: int = 0) -> None:
    """A platform in screen x: grass from `top`, dirt from top + 16 (its edge waving 0-16 px lower), speckled by
    world position (`world` is the scroll)."""
    left, right = max(left, 0), min(right, img.shape[1] - 1)
    if left > right:
        return
    xs = np.arange(left, right + 1)
    rows = np.arange(top, 720)[:, None]
    wave = ((xs + world) // 6) % 3 * 8  # the dirt's wavy top edge (480-496 on the real ground), moving with it
    dirt = rows >= top + 16 + wave[None, :]
    specks = SPECKS[np.minimum(rows - top, SPECKS.shape[0] - 1), ((xs + world) % SPECKS.shape[1])[None, :]]
    region = img[top:, left:right + 1]
    region[~dirt] = GRASS_COLOUR
    region[dirt] = bs1.DIRT
    region[dirt & specks & (rows >= top + 16 + 16)] = bs1.SPECK


def draw_player(img: np.ndarray, feet: float, x: int = PX) -> None:
    feet = int(round(feet))
    img[feet - 75:feet - 55, x - 20:x + 20] = bs1.PLAYER_COLOURS[0]
    img[feet - 60:feet - 42, x:x + 16] = bs1.PLAYER_COLOURS[2]  # lowest row feet - 43


def draw_orb(img: np.ndarray, x: float, y: float) -> None:
    x0, y0 = int(round(x)) - 12, int(round(y)) - 12
    yy, xx = np.ogrid[y0:y0 + 25, x0:x0 + 25]
    d2 = (xx - x) ** 2 + (yy - y) ** 2
    box = img[max(y0, 0):y0 + 25, max(x0, 0):x0 + 25]
    d2 = d2[max(-y0, 0):max(-y0, 0) + box.shape[0], max(-x0, 0):max(-x0, 0) + box.shape[1]]
    box[d2 <= 12 ** 2] = bs1.RIM
    box[d2 <= 9 ** 2] = (0x0D, 0x20, 0x30)


def scene_of(platforms, orbs=()) -> Scene:
    img = blank()
    for left, right, *top in platforms:
        draw_ground(img, left, right, *(top or [GROUND]))
    for x, y in orbs:
        draw_orb(img, x, y)
    return Scene(surfaces(img), find_orbs(img))


# --- reading the screen ---

def test_the_profile_finds_the_grass_top_over_wavy_dirt_and_the_pits() -> None:
    img = blank()
    draw_ground(img, 0, 599)
    draw_ground(img, 800, 999, top=500)  # a lower pillar
    draw_ground(img, 1150, 1279)
    profile = surfaces(img)

    assert set(profile[0:148].tolist()) == {GROUND}
    assert (profile[152:198] == PIT).all()
    assert set(profile[202:248].tolist()) == {500}
    assert (profile[252:286] == PIT).all() and profile[-1] == GROUND


def test_the_player_is_not_ground() -> None:
    """The player's dark browns are near the dirt's colour: ground needs dirt below it too."""
    img = blank()
    draw_ground(img, 0, 1279)
    img[300:310, 100:140] = bs1.DIRT  # a dirt-coloured strip in the air, like the player's hair
    assert set(surfaces(img).tolist()) == {GROUND}


def test_the_player_and_the_spheres_are_found() -> None:
    img = blank()
    draw_ground(img, 0, 1279)
    draw_player(img, GROUND, x=130)
    for x in (600, 640, 680):
        draw_orb(img, x, 200)
    player = find_player(img)

    assert player is not None and abs(player.feet - GROUND) <= 1 and 120 <= player.x <= 140
    assert sorted(round(x) for x, _ in find_orbs(img)) == [600, 640, 680]


def test_the_player_is_found_on_a_real_frame() -> None:
    img = bs1_frame()
    player = find_player(img)
    profile = surfaces(img)

    assert player is not None and abs(player.feet - GROUND) <= 8 and 100 <= player.x <= 140
    assert abs(int(np.median(profile[profile < PIT])) - GROUND) <= 2  # the grass top, under the bushes too
    assert len(find_orbs(img)) >= 5  # an arc of spheres over the next pit


def bs1_frame() -> np.ndarray:
    from tests.fakes import read_png
    return read_png(Path(__file__).parents[1] / "fixtures" / "bonus_stage" / "playing-bs1.png")


@pytest.mark.parametrize("v", [200, 485, 750])
def test_the_speed_follows_the_speckles(v: float) -> None:
    speed = Speed()
    for i in range(12):
        t = i * 20.0
        img = blank()
        draw_ground(img, 0, 1279, world=round(v * t / 1000))
        speed.update(t, img)
    assert abs(speed.value - v) < 0.05 * v


def test_the_speed_keeps_up_as_the_stage_speeds_up_and_ignores_stale_frames() -> None:
    speed, world, t = Speed(start=480), 0.0, 0.0
    for i in range(150):
        dt = 20.0
        v = 480 + 2 * i
        t += dt
        world += v * dt / 1000
        img = blank()
        draw_ground(img, 0, 1279, world=round(world))
        speed.update(t, img)
        if i % 10 == 0:
            speed.update(t + 5, img)  # the same picture again: the game hadn't redrawn
    assert abs(speed.value - (480 + 2 * 149)) < 40


# --- deciding ---

def test_no_jump_on_flat_ground_without_spheres() -> None:
    scene = scene_of([(0, 1279)])
    assert decide(scene, PX, GROUND, 485, 20, Physics()).jump is None


def test_a_pit_ahead_is_not_jumped_before_its_edge() -> None:
    scene = scene_of([(0, 699), (900, 1279)])
    assert decide(scene, PX, GROUND, 485, 20, Physics()).jump is None


@pytest.mark.parametrize("v", [480, 700])
def test_jumps_at_the_edge_of_a_wide_pit_with_a_jump_that_clears_it(v: float) -> None:
    gap = (180, 496)  # 316 px, its edge within the next look and lift-off
    scene = scene_of([(0, gap[0] - 1), (gap[1], 1279)])
    physics = Physics()
    decision = decide(scene, PX, GROUND, v, 20, physics)

    assert decision.jump is not None and decision.reason in ("edge", "last chance")
    outcome = scene.simulate(PX, GROUND, v, decision.jump, 0, physics)
    assert outcome.ok and outcome.reason == "landed"


def test_a_narrow_pit_takes_a_short_jump() -> None:
    scene = scene_of([(0, 159), (268, 1279)])  # 108 px, right in front
    decision = decide(scene, PX, GROUND, 485, 20, Physics())
    assert decision.jump is not None and decision.jump.hold_ms <= 60


def test_jumps_for_an_arc_of_spheres_over_flat_ground_when_it_lines_up() -> None:
    physics = Physics()
    jump = JUMPS[2]
    v = 485
    height, air = physics.arc(jump)
    # spheres along the arc of that jump made now, at the body's middle
    orbs = []
    for tau in np.linspace(0.2, 0.8, 6) * air:
        x = PX + 5 + v * (LIFT_MS + tau) / 1000
        orbs.append((x, GROUND - 50 - 4 * height * tau * (air - tau) / air ** 2))
    scene = scene_of([(0, 1279)], orbs)
    decision = decide(scene, PX, GROUND, v, 20, physics)
    assert decision.jump is not None and decision.reason == "orbs" and decision.orbs >= 5


def test_lands_on_a_lower_pillar_rather_than_in_the_pit_after_it() -> None:
    scene = scene_of([(0, 179), (300, 540, 500), (700, 1279)])
    decision = decide(scene, PX, GROUND, 485, 20, Physics())
    assert decision.jump is not None
    outcome = scene.simulate(PX, GROUND, 485, decision.jump, 0, Physics())
    assert outcome.ok and outcome.end_ms < 1000


def test_the_physics_scales_learn_within_bounds() -> None:
    physics = Physics()
    for _ in range(10):
        physics.learn(JUMPS[0], apex_px=2 * JUMPS[0].height, apex_ms=JUMPS[0].air_ms / 2)
    assert physics.height == bs1.SCALE_BOUNDS[1] and abs(physics.time - 1) < 1e-6 and physics.measured == 10


# --- the whole stage, in a simulated game ---

class StageSim(FakeBackend):
    """A Bonus Stage 1 the bot plays against: platforms and spheres in world x, the ground scrolling at a speed
    that ramps up, the player at PX jumping by the measured table (LIFT_MS after Up, its height by how long Up was
    held), falling into pits (and respawning past them), and frames drawn from all that on every grab."""

    GRAB_MS = 20  # a whole-client grab (~13 ms) and the bot's reading of it (~8 ms)

    def __init__(self, platforms, orbs, v0: float, v1: float, ramp_ms: float, physics_scale: float = 1.0) -> None:
        super().__init__()
        self.platforms = platforms
        self.orbs = list(orbs)
        self.collected = 0
        self.v0, self.v1, self.ramp_ms = v0, v1, ramp_ms
        self.scale = physics_scale
        self.world = 0.0
        self.sim_t = 0.0
        self.feet = float(GROUND)
        self.state = "ground"  # ground | air | dead
        self.jump: tuple[float, float, float] | None = None  # lift-off time, height, air
        self.dead_until = 0.0
        self.press: float | None = None
        self.release: float | None = None
        self.falls = self.walls = 0
        self.end = platforms[-1][1] - 1280
        # the level drawn once, in world x from WORLD0 (frames are slices of it)
        self.world0 = min(left for left, _, _ in platforms)
        width = max(right for _, right, _ in platforms) - self.world0 + 1
        self.texture = np.empty((720, width, 3), dtype=np.uint8)
        self.texture[:] = SKY
        for left, right, top in platforms:
            draw_ground(self.texture, left - self.world0, right - self.world0, top, self.world0)

    def speed(self, t: float) -> float:
        return self.v0 + (self.v1 - self.v0) * min(t / self.ramp_ms, 1)

    def key(self, name: str, down: bool) -> None:
        super().key(name, down)
        if name == "Up" and down and self.state == "ground":
            self.press, self.release = self.t, None
        elif name == "Up" and not down and self.press is not None and self.release is None:
            self.release = self.t

    def top_under(self, x: float, half: float) -> float | None:
        tops = [top for left, right, top in self.platforms if left <= x + half and right >= x - half]
        return min(tops) if tops else None

    def advance(self) -> None:
        while self.sim_t + 5 <= self.t:
            self.sim_t += 5
            t = self.sim_t
            self.world += self.speed(t) * 5 / 1000
            x = self.world + PX
            if self.state == "dead":
                if t >= self.dead_until:
                    nxt = min((left for left, _, _ in self.platforms if left > x - 200), default=None)
                    if nxt is not None:
                        self.world = nxt + 60 - PX
                    self.state, self.feet = "ground", float(GROUND)
                continue
            under = self.top_under(x, 12)
            wall = self.top_under(x + 20, 30)
            if self.state == "ground":
                if wall is not None and wall < self.feet - 24:
                    self.walls += 1
                    self.die(t)
                    continue
                if under is None or under > self.feet + 24:
                    self.jump, self.state = (t, 0.0, 1.0), "air"  # walked off: falls
                    self.fall_from = self.feet
                    continue
                if self.press is not None and self.release is not None and t >= self.press + LIFT_MS:
                    hold = self.release - self.press
                    holds = [j.hold_ms for j in JUMPS]
                    height = np.interp(hold, holds, [j.height for j in JUMPS]) * self.scale
                    air = np.interp(hold, holds, [j.air_ms for j in JUMPS]) * self.scale
                    self.jump, self.state, self.fall_from = (t, height, air), "air", self.feet
                    self.press = None
            elif self.state == "air":
                lift, height, air = self.jump
                tau = t - lift
                if height:
                    y = self.fall_from - 4 * height * tau * (air - tau) / air ** 2
                else:  # walked off an edge: gravity like a jump's way down
                    y = self.fall_from + 4 * 270 * (tau / 790) ** 2
                descending = tau > air / 2 if height else True
                if descending and under is not None and self.feet <= under <= y:
                    self.state, self.feet = "ground", float(under)
                    continue
                if wall is not None and wall < y - 24:
                    self.walls += 1
                    self.die(t)
                    continue
                self.feet = y
                if y > 760:
                    self.falls += 1
                    self.die(t)
                    continue
            self.collect(x)

    def die(self, t: float) -> None:
        self.state, self.dead_until, self.press = "dead", t + 1500, None

    def collect(self, x: float) -> None:
        keep = []
        for ox, oy in self.orbs:
            if x - 40 - 12 <= ox <= x + 50 + 12 and self.feet - 100 - 12 <= oy <= self.feet + 12:
                self.collected += 1
            else:
                keep.append((ox, oy))
        self.orbs = keep

    def grab(self, x: int, y: int, w: int, h: int) -> np.ndarray:
        self.t += self.GRAB_MS
        self.advance()
        world = round(self.world)
        start = world - self.world0
        img = blank()
        part = self.texture[:, max(start, 0):max(start + 1280, 0)]
        img[:, max(-start, 0):max(-start, 0) + part.shape[1]] = part
        for ox, oy in self.orbs:
            if -20 <= ox - world <= 1300:
                draw_orb(img, ox - world, oy)
        if self.state != "dead" and self.feet < 700:
            draw_player(img, self.feet)
        if self.world >= self.end:
            img[604 - OFFSET[1], 1130 - OFFSET[0]] = (0x98, 0x98, 0x98)  # the run is back
        return img[y:y + h, x:x + w]


def arc(centre: float) -> list[tuple[float, float]]:
    """An arc as recorded live 2026-12-18 16:35 (all three alike): 7 spheres 52 px apart centred over a 208 px pit,
    the middle five ~298 px above the ground (centres y 162-170 over 466), the two ends ~248 (y 214-222)."""
    return [(centre + k * 52, GROUND - (248 if abs(k) == 3 else 298)) for k in range(-3, 4)]


def stage_level(pits: int = 14) -> tuple[list[tuple[int, int, int]], list[tuple[float, float]]]:
    """Pits of 108-316 px (the measured range), one lower pillar, spheres in arcs over some pits and over a flat
    stretch."""
    widths = [108, 160, 211, 316, 140, 250, 180, 300, 120, 280, 200, 230, 316, 150][:pits]
    platforms, orbs = [], []
    x = 1400
    platforms.append((-200, x, GROUND))
    for i, gap in enumerate(widths):
        start = x + gap
        length = 700 + (i * 137) % 400
        top = 500 if i == 6 else GROUND
        platforms.append((start, start + length, top))
        if i % 3 == 0:  # an arc over the pit
            orbs += arc(x + gap / 2)
        if i == 4:  # an arc over the flat ground after this pit
            orbs += arc(start + 350)
        x = start + length
    platforms.append((x + 200, x + 4000, GROUND))
    return platforms, orbs


def test_an_arc_is_jumped_for_at_its_best_moment_not_at_its_first_sphere() -> None:
    """Live 2026-12-18 16:35: each arc was jumped for when a jump caught its first sphere (1 of 7), and 5 of 7 were
    collected. Approaching the arc, the bot now runs on until the jump catching the most comes."""
    v, tick = 490.0, 25.0
    first = None
    for step in range(60):  # the arc and its pit come closer, one tick at a time
        centre = 1100 - v * step * tick / 1000
        profile = np.full(1280 // bs1.STEP + 1, GROUND)
        profile[int((centre - 104) // bs1.STEP):int((centre + 104) // bs1.STEP) + 1] = PIT
        decision = decide(Scene(profile, arc(centre)), PX, GROUND, v, tick, Physics())
        if decision.jump is not None:
            first = decision
            break
    assert first is not None and first.reason == "orbs"
    assert first.orbs == 7


def test_plays_a_whole_simulated_stage_as_it_speeds_up() -> None:
    """Ten pits of 108-316 px and a lower pillar at 480 -> 750 px/s, the stage's jumps 10% lower and shorter than
    the table (the bot measures them as it goes). Over the 14-pit level with the recorded arcs, 480 -> 750 in 20 s:
    no falls and 38/42, 37/42 and 38/42 spheres with the stage's jumps as the table, 10% smaller and 10% bigger
    (36, 35 and 33 when orb jumps only compared with one tick later)."""
    from idle_runner.game import Game

    platforms, orbs = stage_level(pits=10)
    sim = StageSim(platforms, orbs, v0=480, v1=750, ramp_ms=12_000, physics_scale=0.9)
    end = play_bs1(Game(sim, offset=OFFSET))

    assert end == "over"
    assert sim.falls + sim.walls == 0, (sim.falls, sim.walls)
    assert sim.collected >= 0.6 * len(orbs), (sim.collected, len(orbs))


def test_a_played_stage_is_recorded_and_old_recordings_go(tmp_path) -> None:
    from idle_runner.game import Game

    for i in range(12):
        (tmp_path / f"bonus-stage-1-20261201-0000{i:02d}").mkdir()
    platforms, orbs = stage_level()
    sim = StageSim(platforms[:4] + [(platforms[3][1] + 150, platforms[3][1] + 3000, GROUND)], orbs, 480, 480, 1)
    play_bs1(Game(sim, offset=OFFSET), tmp_path)

    folders = sorted(tmp_path.glob("bonus-stage-1-*"))
    assert len(folders) == 10
    new = folders[-1]
    assert len(list((new / "frames").glob("*.png"))) > 10
    decisions = [json.loads(line) for line in (new / "decisions.jsonl").read_text(encoding="utf-8").splitlines()]
    assert any(d["hold_ms"] for d in decisions) and all("speed" in d for d in decisions)
