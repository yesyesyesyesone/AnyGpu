"""Watcher tests: idle parsing, game detection, hysteresis, and <1s simulated-gaming eviction."""

import asyncio
import time

from host.watcher import ActivityWatcher, _parse_ioreg_idle, find_game


def test_parses_ioreg_idle_nanoseconds():
    out = '  |   "HIDIdleTime" = 15557817041\n'
    assert abs(_parse_ioreg_idle(out) - 15.557817041) < 1e-9
    assert _parse_ioreg_idle("nothing here") is None


def test_finds_games_but_not_launchers():
    assert find_game(["Finder", "steam", "cs2.exe"]) == "cs2.exe"
    assert find_game(["RobloxPlayerBeta"]) == "RobloxPlayerBeta"
    assert find_game(["steam", "EpicGamesLauncher", "chrome"]) is None


def make_watcher(events, idle=lambda: 999.0, procs=lambda: [], **kw):
    return ActivityWatcher(
        on_active=lambda r: events.append(("active", r, time.perf_counter())),
        on_idle=lambda r: events.append(("idle", r, time.perf_counter())),
        idle_fn=idle, process_fn=procs, **kw,
    )


def test_game_launch_pauses_and_exit_resumes():
    events = []
    procs = ["Finder"]
    w = make_watcher(events, procs=lambda: procs)

    async def go():
        await w.check_once()
        procs.append("cs2.exe")
        await w.check_once()
        procs.remove("cs2.exe")
        await w.check_once()

    asyncio.run(go())
    assert [(e[0], e[1]) for e in events] == [("active", "gaming: cs2.exe"), ("idle", "gaming: cs2.exe")]


def test_input_hysteresis_waits_before_resuming():
    events = []
    idle = [0.2]
    w = make_watcher(events, idle=lambda: idle[0], active_threshold=1.0, resume_after=60.0)

    async def go():
        await w.check_once()          # owner just moved the mouse -> pause
        idle[0] = 5.0
        await w.check_once()          # 5s idle: still paused (needs 60s)
        idle[0] = 61.0
        await w.check_once()          # 61s idle -> resume

    asyncio.run(go())
    assert [e[0] for e in events] == ["active", "idle"]


def test_input_watching_can_be_disabled_for_single_laptop_demos():
    events = []
    w = make_watcher(events, idle=lambda: 0.0, watch_input=False)
    asyncio.run(w.check_once())
    assert events == []


def test_simulated_gaming_fires_eviction_under_one_second():
    events = []

    async def go():
        w = make_watcher(events, poll_interval=0.25)
        task = asyncio.create_task(w.run())
        await asyncio.sleep(0.3)
        start = time.perf_counter()
        w.simulate_gaming(True)
        while not events:
            await asyncio.sleep(0.005)
        latency = events[0][2] - start
        w.simulate_gaming(False)
        await asyncio.sleep(0.1)
        w.stop()
        await task
        return latency

    latency = asyncio.run(go())
    assert events[0][:2] == ("active", "gaming (simulated)")
    assert events[1][0] == "idle"
    assert latency < 1.0
