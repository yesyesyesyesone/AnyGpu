"""Daemon integration tests: a real relay + fake Ollama + fake Blender, and a borrower speaking
the same WebSocket protocol the dashboard uses."""

import asyncio
import base64
import contextlib
import json
import time
from datetime import datetime

import websockets

from host.daemon import HostDaemon, in_quiet_hours


async def wait_for(predicate, timeout=5.0):
    deadline = time.perf_counter() + timeout
    while not predicate():
        if time.perf_counter() > deadline:
            raise AssertionError("timed out waiting for condition")
        await asyncio.sleep(0.01)


async def recv_until(ws, kind, timeout=5.0, where=lambda m: True):
    """Read messages until one of `kind` matches; return (match, everything seen before it)."""
    seen = []
    async with asyncio.timeout(timeout):
        while True:
            msg = json.loads(await ws.recv())
            if msg["type"] == kind and where(msg):
                return msg, seen
            seen.append(msg)


@contextlib.asynccontextmanager
async def host_and_borrower(relay, ollama, fake_blender=None, client_id="sams-laptop", **daemon_kw):
    daemon = HostDaemon(relay_url=relay.ws, ollama_url=ollama.http, name="Test Rig", demo=True,
                        blender_path=fake_blender, watcher_kwargs={"process_fn": lambda: []}, **daemon_kw)
    task = asyncio.create_task(daemon.run())
    await wait_for(lambda: daemon.code)
    borrower = await connect_borrower(relay, daemon, client_id)
    try:
        yield daemon, borrower
    finally:
        await borrower.close()
        await daemon.stop()
        task.cancel()


async def connect_borrower(relay, daemon, client_id):
    ws = await websockets.connect(relay.ws, max_size=16 * 1024 * 1024)
    await ws.send(json.dumps({"type": "connect", "code": daemon.code_display, "name": "Sam"}))
    await recv_until(ws, "waiting_approval")
    await wait_for(lambda: daemon.pending_pair)
    await daemon.answer_pair(True)
    await recv_until(ws, "paired")
    await ws.send(json.dumps({"type": "hello", "client_id": client_id}))
    return ws


def b64(s):
    return base64.b64encode(s.encode()).decode()


def test_llm_streams_tokens_and_tracks_savings(relay, ollama):
    async def go():
        async with host_and_borrower(relay, ollama) as (daemon, ws):
            hw, _ = await recv_until(ws, "hardware_stats")
            assert hw["host_name"] == "Test Rig" and hw["ollama"][0]["name"] == "llama3.2:3b"
            await ws.send(json.dumps({"type": "llm_request", "id": "q1", "model": "llama3.2:3b", "prompt": "hi"}))
            done, seen = await recv_until(ws, "llm_done")
            text = "".join(m["token"] for m in seen if m["type"] == "llm_token")
            assert text == "Hello from your friend's GPU!"
            assert done["tps"] > 0 and done["saved_usd"] > 0
            assert daemon.stats["tokens_total"] == 6

    asyncio.run(go())


def test_simulated_gaming_pauses_and_flushes_vram_under_one_second(relay, ollama):
    async def go():
        async with host_and_borrower(relay, ollama) as (daemon, ws):
            await ws.send(json.dumps({"type": "llm_request", "id": "q2", "model": "llama3.2:3b", "prompt": "long story"}))
            await recv_until(ws, "llm_token")
            start = time.perf_counter()
            daemon.simulate_gaming(True)
            paused, seen = await recv_until(ws, "auto_pause")
            assert paused["state"] == "paused" and "simulated" in paused["reason"]
            assert paused["flush_ms"] < 1000
            # The stream is cancelled first, so its error usually lands before the pause notice.
            err = next((m for m in seen if m["type"] == "llm_error"), None) or (await recv_until(ws, "llm_error"))[0]
            assert "paused" in err["reason"]
            unload_at = ollama.app.state.unloads[0][1]
            assert unload_at - start < 1.0, f"VRAM flush took {unload_at - start:.2f}s"
            assert ollama.app.state.loaded == set()

            await ws.send(json.dumps({"type": "llm_request", "id": "q3", "model": "llama3.2:3b", "prompt": "hi"}))
            refused, _ = await recv_until(ws, "llm_error")
            assert refused["id"] == "q3"

            daemon.simulate_gaming(False)
            resumed, _ = await recv_until(ws, "auto_pause")
            assert resumed["state"] == "resumed"
            assert daemon.status == "idle"

    asyncio.run(go())


def test_python_job_needs_approval_then_outputs_download_and_clean_up(relay, ollama):
    script = "import os\nprint('training...')\nopen(os.path.join(os.environ['ANYGPU_OUTPUT_DIR'], 'model.txt'), 'w').write('weights')\n"

    async def go():
        async with host_and_borrower(relay, ollama) as (daemon, ws):
            await ws.send(json.dumps({"type": "job_request", "id": "j1", "kind": "python",
                                      "filename": "train.py", "data_b64": b64(script)}))
            status, _ = await recv_until(ws, "job_status")
            assert status["job"]["state"] == "awaiting_approval"
            await asyncio.sleep(0.2)
            assert daemon.jobs["j1"].state == "awaiting_approval"  # nothing runs without the host's OK

            await daemon.approve_job("j1", True)
            done, seen = await recv_until(ws, "job_status", where=lambda m: m["job"]["state"] == "done")
            assert any(m["type"] == "job_log" and m["line"] == "training..." for m in seen)
            assert done["job"]["outputs"] == [{"name": "model.txt", "size": 7}]

            workdir = daemon.jobs["j1"].workdir
            await ws.send(json.dumps({"type": "output_download", "id": "j1"}))
            out, _ = await recv_until(ws, "job_output")
            assert base64.b64decode(out["data_b64"]) == b"weights" and out["last"]
            await recv_until(ws, "job_output_done")
            await ws.send(json.dumps({"type": "output_received", "id": "j1"}))
            await wait_for(lambda: "j1" not in daemon.jobs)
            assert not workdir.exists()

    asyncio.run(go())


def test_denied_job_never_runs(relay, ollama):
    async def go():
        async with host_and_borrower(relay, ollama) as (daemon, ws):
            await ws.send(json.dumps({"type": "job_request", "id": "bad", "kind": "python",
                                      "filename": "x.py", "data_b64": b64("print('should not run')")}))
            await recv_until(ws, "job_status")
            await daemon.approve_job("bad", False)
            denied, seen = await recv_until(ws, "job_status")
            assert denied["job"]["state"] == "denied"
            assert not any(m["type"] == "job_log" for m in seen)

    asyncio.run(go())


def test_blender_job_paused_by_gaming_is_requeued_and_finishes(relay, ollama, fake_blender, tmp_path):
    async def go():
        async with host_and_borrower(relay, ollama, fake_blender=fake_blender) as (daemon, ws):
            await ws.send(json.dumps({"type": "job_request", "id": "r1", "kind": "blender",
                                      "filename": "scene.blend", "data_b64": b64("BLEND"),
                                      "frame_start": 1, "frame_end": 2}))
            await recv_until(ws, "job_status")
            daemon.simulate_gaming(True)               # owner starts gaming before approval
            await recv_until(ws, "auto_pause")
            await daemon.approve_job("r1", True)
            await asyncio.sleep(0.3)
            assert daemon.jobs["r1"].state == "queued"  # waits while the owner plays
            daemon.simulate_gaming(False)
            done, _ = await recv_until(ws, "job_status", where=lambda m: m["job"]["state"] == "done")
            assert [o["name"] for o in done["job"]["outputs"]] == ["frame_0001.png", "frame_0002.png"]

    asyncio.run(go())


def test_outputs_wait_for_borrower_who_closed_their_laptop(relay, ollama):
    script = "import os, time\ntime.sleep(0.5)\nopen(os.path.join(os.environ['ANYGPU_OUTPUT_DIR'], 'out.txt'), 'w').write('ok')\n"

    async def go():
        async with host_and_borrower(relay, ollama) as (daemon, ws):
            await ws.send(json.dumps({"type": "job_request", "id": "j2", "kind": "python",
                                      "filename": "slow.py", "data_b64": b64(script)}))
            await recv_until(ws, "job_status")
            await daemon.approve_job("j2", True)
            await recv_until(ws, "job_status", where=lambda m: m["job"]["state"] == "running")
            await ws.close()                                   # lid closed mid-job
            await wait_for(lambda: daemon.peer is None)
            await wait_for(lambda: daemon.jobs["j2"].state == "done")
            await wait_for(lambda: daemon.code)

            again = await connect_borrower(relay, daemon, "sams-laptop")  # same laptop, new code
            jobs, _ = await recv_until(again, "jobs")
            assert jobs["jobs"][0]["id"] == "j2" and jobs["jobs"][0]["outputs"][0]["name"] == "out.txt"
            await again.close()

    asyncio.run(go())


def test_other_borrowers_cannot_take_someone_elses_outputs(relay, ollama):
    async def go():
        async with host_and_borrower(relay, ollama) as (daemon, ws):
            await ws.send(json.dumps({"type": "job_request", "id": "j3", "kind": "python",
                                      "filename": "a.py", "data_b64": b64("print(1)")}))
            await recv_until(ws, "job_status")
            await daemon.approve_job("j3", True)
            await recv_until(ws, "job_status", where=lambda m: m["job"]["state"] == "done")
            await ws.close()
            await wait_for(lambda: daemon.peer is None and daemon.code)
            stranger = await connect_borrower(relay, daemon, "someone-else")
            jobs, _ = await recv_until(stranger, "jobs")
            assert jobs["jobs"] == []
            await stranger.send(json.dumps({"type": "output_download", "id": "j3"}))
            err, _ = await recv_until(stranger, "error")
            assert err["reason"] == "no_such_output"
            await stranger.close()

    asyncio.run(go())


def test_panic_kick_disconnects_and_deletes_everything(relay, ollama):
    async def go():
        async with host_and_borrower(relay, ollama) as (daemon, ws):
            await ws.send(json.dumps({"type": "job_request", "id": "j4", "kind": "python",
                                      "filename": "a.py", "data_b64": b64("import time\ntime.sleep(30)")}))
            await recv_until(ws, "job_status")
            await daemon.approve_job("j4", True)
            await recv_until(ws, "job_status", where=lambda m: m["job"]["state"] == "running")
            workdir = daemon.jobs["j4"].workdir
            await daemon.panic_kick()
            await recv_until(ws, "kicked")
            await wait_for(lambda: not daemon.jobs)
            assert not workdir.exists()
            assert daemon.peer is None

    asyncio.run(go())


def test_quiet_hours_window_crosses_midnight():
    at = lambda h, m: datetime(2026, 12, 21, h, m)
    assert in_quiet_hours("23:00", "07:00", at(23, 30))
    assert in_quiet_hours("23:00", "07:00", at(6, 59))
    assert not in_quiet_hours("23:00", "07:00", at(12, 0))
    assert in_quiet_hours("09:00", "17:00", at(12, 0))


def test_quiet_hours_pause_work_and_auto_deny_requests(relay, ollama):
    async def go():
        daemon = HostDaemon(relay_url=relay.ws, ollama_url=ollama.http, demo=True,
                            watcher_kwargs={"process_fn": lambda: []})
        task = asyncio.create_task(daemon.run())
        await wait_for(lambda: daemon.code)
        await daemon.update_settings({"quiet_hours_enabled": True, "quiet_start": "00:00", "quiet_end": "23:59"})
        assert daemon.status == "paused"
        ws = await websockets.connect(relay.ws)
        await ws.send(json.dumps({"type": "connect", "code": daemon.code, "name": "Sam"}))
        denied, _ = await recv_until(ws, "denied")
        assert denied["reason"] == "closed"
        await ws.close()
        await daemon.stop()
        task.cancel()

    asyncio.run(go())


# ---------------------------------------------------------------- an open door: the presets


@contextlib.asynccontextmanager
async def open_door(relay, ollama, preset, **kw):
    daemon = HostDaemon(relay_url=relay.ws, ollama_url=ollama.http, name="Server", demo=True,
                        watcher_kwargs={"process_fn": lambda: []}, **kw)
    daemon.awake.set = lambda on: setattr(daemon.awake, "on", on)  # don't really keep the test computer awake
    task = asyncio.create_task(daemon.run())
    await wait_for(lambda: daemon.code)
    await daemon.use_preset(preset)
    await wait_for(lambda: daemon.code and len(daemon.code) == 9)
    try:
        yield daemon
    finally:
        await daemon.stop()
        task.cancel()


async def join(relay, code, who):
    ws = await websockets.connect(relay.ws)
    client_id = f"{who}-0123456789abcdef"
    await ws.send(json.dumps({"type": "connect", "code": code, "name": who, "client_id": client_id}))
    return ws


def test_ai_server_lets_everyone_in_and_answers_in_turn(relay, ollama):
    async def go():
        async with open_door(relay, ollama, "ai_server") as daemon:
            assert daemon.preset == "ai_server" and daemon.awake.on
            people = [await join(relay, daemon.code, name) for name in ("Sam", "Kim", "Lee")]
            for ws in people:
                await recv_until(ws, "paired")  # nobody clicked Allow
            assert len(daemon.peers) == 3 and not daemon.pending
            for i, ws in enumerate(people):
                await ws.send(json.dumps({"type": "llm_request", "id": f"q{i}", "model": "llama3.2:3b", "prompt": "hi"}))
                await wait_for(lambda: daemon.stats["llm_requests"] + daemon.chats_waiting > i)
            queued, _ = await recv_until(people[2], "llm_queued")  # two at once, the third waits its turn
            assert queued == {"type": "llm_queued", "id": "q2", "ahead": 0, "from": "host"}
            for i, ws in enumerate(people):
                done, seen = await recv_until(ws, "llm_done")
                assert done["id"] == f"q{i}"
                assert "".join(m["token"] for m in seen if m["type"] == "llm_token") == "Hello from your friend's GPU!"

            await people[0].send(json.dumps({"type": "job_request", "id": "x", "kind": "python", "filename": "a.py", "data_b64": b64("print(1)")}))
            refused, _ = await recv_until(people[0], "job_status")
            assert refused["job"]["state"] == "rejected" and not daemon.jobs

            sam = next(p for p in daemon.peers.values() if p["name"] == "Sam")
            await daemon.kick(sam["id"])
            await recv_until(people[0], "kicked")
            again = await join(relay, daemon.code, "Sam")
            assert (await recv_until(again, "denied"))[0]["reason"] == "host_denied"
            assert len(daemon.peers) == 2

            old = daemon.code
            await daemon.panic_kick()
            await recv_until(people[1], "kicked")
            await wait_for(lambda: daemon.code != old and len(daemon.code) == 9)
            assert not daemon.peers
            for ws in (*people, again):
                await ws.close()

    asyncio.run(go())


def test_the_open_door_is_remembered_after_a_restart(relay, ollama, tmp_path):
    config = tmp_path / "anygpu" / "config.json"

    async def go():
        async with open_door(relay, ollama, "render_box", config_path=config) as daemon:
            code = daemon.code
            sam = await join(relay, code, "Sam")
            kim = await join(relay, code, "Kim")
            await wait_for(lambda: len(daemon.pending) == 2)  # both are asked about, the first time
            for asking in list(daemon.pending.values()):
                await daemon.answer_pair(asking["name"] == "Sam", asking["id"])
            await recv_until(sam, "paired")
            await recv_until(kim, "denied")
            await sam.close()
            await kim.close()

        assert config.stat().st_mode & 0o077 == 0  # the key in there is nobody else's business
        async with open_door(relay, ollama, "render_box", config_path=config) as daemon:
            assert daemon.code == code
            sam, kim = await join(relay, code, "Sam"), await join(relay, code, "Kim")
            await recv_until(sam, "paired")  # without asking again
            await wait_for(lambda: [p["name"] for p in daemon.pending.values()] == ["Kim"])
            await daemon.change_code()
            assert daemon.code_ttl is None and not daemon.trusted
            await sam.close()
            await kim.close()

    asyncio.run(go())


def test_presets_and_changes_by_hand():
    async def go():
        daemon = HostDaemon()
        daemon.awake.set = lambda on: None
        assert daemon.preset == "friend"
        for name in ("overnight", "ai_server", "render_box", "friend"):
            await daemon.use_preset(name)
            assert daemon.preset == name
        await daemon.update_settings({"seats": 9999, "door": "wide open", "job_timeout_s": -5, "max_gpu_temp_c": float("nan")})
        assert (daemon.settings["seats"], daemon.settings["door"], daemon.settings["job_timeout_s"]) == (50, "ask", 0)
        assert daemon.settings["max_gpu_temp_c"] == 75 and daemon.preset == "custom"

    asyncio.run(go())


def test_anyone_only_works_with_the_long_code(relay, ollama):
    async def go():
        async with host_and_borrower(relay, ollama) as (daemon, ws):
            await daemon.update_settings({"door": "anyone", "seats": 2})
            await wait_for(lambda: daemon.code and len(daemon.code) == 6)
            kim = await join(relay, daemon.code, "Kim")
            await wait_for(lambda: daemon.pending)  # a 6-digit code still needs a yes
            await kim.close()

    asyncio.run(go())


def test_keep_awake_stops_with_the_app():
    from host.awake import KeepAwake
    awake = KeepAwake()
    awake.set(True)
    helper = awake._helper
    awake.set(False)
    assert helper is None or helper.returncode is not None
