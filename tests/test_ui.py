"""The app server: the page, the /ws/host bridge to the daemon, and who may use it."""

import asyncio
import json
import re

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
    for path in ("/logo-mono.svg", "/logo-mono-dark.svg", "/icon.svg", "/gaming-pc.webp", "/topography-bg.js", "/static/backdrop.js", "/static/styles.css", "/static/app.js", "/static/lend.js",
                 "/static/borrow.js", "/static/chat.js", "/static/jobs.js", "/static/zip.js", "/static/nav.js", "/static/dom.js"):
        assert httpx.get(app_server.http + path).status_code == 200, path
    assert httpx.get(app_server.http + "/static/server.py").status_code == 404


def test_the_website_background_finds_what_it_needs_here(app_server):
    """web/topography-bg.js is written for the website's page. If it starts needing something new, this page needs it too."""
    script, page = (httpx.get(app_server.http + path).text for path in ("/topography-bg.js", "/"))
    ids = re.findall(r'getElementById\("([^"]+)"\)', script)
    classes = re.findall(r'querySelector\("\.([^" ]+)"\)', script)
    assert ids and all(f'id="{name}"' in page for name in ids)
    assert all(f'class="{name}"' in page for name in classes)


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
            await wait_for(window, lambda m: m["type"] == "state" and not m["state"]["peers"] and not m["state"]["jobs"])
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


def test_wifi_door_opens_and_closes_and_keeps_the_controls_inside(ollama, monkeypatch):
    from ui import doors
    monkeypatch.setattr(doors, "network_address", lambda: "127.0.0.1")  # test computers may have no network
    app = create_app(ollama_url=ollama.http, name="Server", demo=True, relay_port=0, wifi_port=0)
    app.state.daemon.awake.set = lambda on: None

    async def go(server):
        async with websockets.connect(server.ws + "/host") as window:
            assert (await ready(window))["join_url"] is None  # nothing is open until the owner says so
            await window.send(json.dumps({"type": "use_preset", "preset": "ai_server"}))
            state = (await wait_for(window, lambda m: m["type"] == "state" and m["state"]["join_url"] and len(m["state"]["code"]) == 9))["state"]
            url, code = state["join_url"].split("#")
            assert code == state["code"] and state["preset"] == "ai_server"

            async with httpx.AsyncClient() as browser:
                page = (await browser.get(url)).text
                assert "<html data-join " in page
                for path in re.findall(r'(?:src|href)="/([^"]+)"', page):
                    assert (await browser.get(url.split("#")[0] + path)).status_code == 200, path
                assert (await browser.get(url + "api/config")).status_code == 404
            door = url.replace("http", "ws") + "ws"
            with pytest.raises(websockets.InvalidStatus):
                async with websockets.connect(door + "/host"):
                    pass
            async with websockets.connect(door) as friend:
                await friend.send(json.dumps({"type": "connect", "code": code, "name": "Phone", "client_id": "phone-0123456789"}))
                await wait_for(friend, lambda m: m["type"] == "paired")
                people = await wait_for(window, lambda m: m["type"] == "state" and m["state"]["peers"])
                assert people["state"]["peers"][0]["name"] == "Phone"

            await window.send(json.dumps({"type": "update_settings", "settings": {"wifi": False}}))
            await wait_for(window, lambda m: m["type"] == "state" and not m["state"]["join_url"])
            with pytest.raises(httpx.ConnectError):
                httpx.get(url)

    with BackgroundServer(app) as server:
        asyncio.run(go(server))


@pytest.mark.parametrize("typed, address", [
    ("my-relay.onrender.com", "wss://my-relay.onrender.com/ws"), ("https://x.fly.dev/", "wss://x.fly.dev/ws"),
    ("ws://192.168.1.4:8766/ws", "ws://192.168.1.4:8766/ws"), ("  ", ""), ("javascript:alert(1)", None), ("a b", None)])
def test_relay_addresses_people_type(typed, address):
    from host.daemon import relay_address
    assert relay_address(typed) == address
