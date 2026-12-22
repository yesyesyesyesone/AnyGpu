"""The app server: the page, the /ws/host bridge to the daemon, and who may use it."""

import asyncio
import json

import httpx
import pytest
import websockets

from tests.fakes import BackgroundServer
from ui.server import create_app


@pytest.fixture
def app_server(relay, ollama):
    app = create_app(relay_url=relay.ws, ollama_url=ollama.http, name="Test Rig", demo=True)
    with BackgroundServer(app) as server:
        yield server


async def wait_for(ws, accept):
    async with asyncio.timeout(10):
        while True:
            msg = json.loads(await ws.recv())
            if accept(msg):
                return msg


async def ready(ws):
    msg = await wait_for(ws, lambda m: m["type"] == "state" and m["state"]["code"])
    return msg["state"]


def test_page_and_every_file_it_loads(app_server):
    page = httpx.get(app_server.http + "/")
    assert page.status_code == 200 and "AnyGPU" in page.text
    for path in ("/logo.svg", "/logo-dark.svg", "/icon.svg", "/static/styles.css", "/static/app.js", "/static/lend.js",
                 "/static/borrow.js", "/static/chat.js", "/static/jobs.js", "/static/zip.js", "/static/nav.js", "/static/dom.js"):
        assert httpx.get(app_server.http + path).status_code == 200, path
    assert httpx.get(app_server.http + "/static/server.py").status_code == 404


def test_other_websites_cannot_control_the_rig(app_server):
    async def go():
        url = app_server.ws + "/host"
        for origin in ("https://evil.example", "null", "http://localhost:1"):
            with pytest.raises(websockets.InvalidStatus):
                async with websockets.connect(url, additional_headers={"Origin": origin}):
                    pass
        # DNS rebinding: evil.example resolves to 127.0.0.1, so its page's Origin and Host agree.
        rebound = url.replace("127.0.0.1", "evil.example")
        with pytest.raises(websockets.InvalidStatus):
            async with websockets.connect(rebound, host="127.0.0.1", additional_headers={"Origin": rebound.replace("ws:", "http:").removesuffix("/ws/host")}):
                pass
        async with websockets.connect(url, additional_headers={"Origin": app_server.http}) as ws:
            assert json.loads(await ws.recv())["type"] == "state"
    asyncio.run(go())
    assert httpx.get(app_server.http + "/", headers={"Host": "evil.example"}).status_code == 400


def test_pair_approve_job_and_panic_from_the_window(app_server, relay):
    async def go():
        async with websockets.connect(app_server.ws + "/host") as window, websockets.connect(relay.ws) as friend:
            state = await ready(window)
            assert state["name"] == "Test Rig"
            await friend.send(json.dumps({"type": "connect", "code": state["code"], "name": "Sam"}))
            await wait_for(window, lambda m: m["type"] == "pair_request" and m["borrower_name"] == "Sam")
            await window.send(json.dumps({"type": "answer_pair", "allow": True}))
            await wait_for(friend, lambda m: m["type"] == "paired")

            # "print(1)" -> the approval card can say how big it is and when it will be stopped
            await friend.send(json.dumps({"type": "job_request", "id": "j1", "kind": "python", "filename": "a.py",
                                          "data_b64": "cHJpbnQoMSk=", "timeout": 60}))
            job = (await wait_for(window, lambda m: m["type"] == "job_request"))["job"]
            assert (job["size"], job["timeout"], job["state"]) == (8, 60, "awaiting_approval")
            await window.send(json.dumps({"type": "approve_job", "job_id": "j1", "allow": True}))
            await wait_for(friend, lambda m: m["type"] == "job_log" and m["line"] == "1")
            await wait_for(friend, lambda m: m["type"] == "job_status" and m["job"]["state"] == "done")

            await window.send(json.dumps({"type": "panic_kick"}))
            await wait_for(friend, lambda m: m["type"] == "kicked")
            await wait_for(window, lambda m: m["type"] == "state" and not m["state"]["peer"] and not m["state"]["jobs"])
    asyncio.run(go())


def test_settings_simulate_and_junk(app_server):
    async def go():
        async with websockets.connect(app_server.ws + "/host") as window:
            await ready(window)
            for junk in ("not json", "[]", '{"type": "nope"}', '{"type": "update_settings", "settings": 3}'):
                await window.send(junk)
            await window.send(json.dumps({"type": "update_settings", "settings": {"max_gpu_temp_c": 80, "quiet_start": "99:99"}}))
            settings = (await wait_for(window, lambda m: m["type"] == "state" and m["state"]["settings"]["max_gpu_temp_c"] == 80))["state"]["settings"]
            assert settings["quiet_start"] == "23:00"
            await window.send(json.dumps({"type": "simulate_gaming", "on": True}))
            paused = await wait_for(window, lambda m: m["type"] == "state" and m["state"]["status"] == "paused")
            assert paused["state"]["last_flush_ms"] < 1000
            await window.send(json.dumps({"type": "simulate_gaming", "on": False}))
            await wait_for(window, lambda m: m["type"] == "state" and m["state"]["status"] == "idle")
    asyncio.run(go())


def test_closing_a_window_abruptly_leaves_the_others_working(app_server):
    async def go():
        async with websockets.connect(app_server.ws + "/host") as stays:
            await ready(stays)
            leaves = await websockets.connect(app_server.ws + "/host")
            leaves.transport.abort()
            await stays.send(json.dumps({"type": "update_settings", "settings": {"max_disk_gb": 7}}))
            await wait_for(stays, lambda m: m["type"] == "state" and m["state"]["settings"]["max_disk_gb"] == 7)
    asyncio.run(go())
