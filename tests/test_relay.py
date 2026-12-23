"""Relay tests: pairing, TTL, 3-strike lockout, Allow/Deny, and message forwarding."""

import time

import pytest
from anyio.from_thread import start_blocking_portal
from fastapi.testclient import TestClient

from relay.server import create_app


@pytest.fixture(autouse=True)
def one_event_loop(monkeypatch):
    """The real relay serves everyone from one event loop. TestClient gives each connection its own, and then messages between them can get lost."""
    with start_blocking_portal() as portal:
        monkeypatch.setattr(TestClient, "portal", portal)
        yield
        portal.call(portal.stop, True)  # and whoever is still connected


def register(host):
    host.send_json({"type": "register_host", "name": "Jeremy's Mac Studio"})
    msg = host.receive_json()
    assert msg["type"] == "code"
    return msg


def pair(client, **borrower_extra):
    """Open a host + borrower and get them to the paired state."""
    host = client.websocket_connect("/ws").__enter__()
    borrower = client.websocket_connect("/ws").__enter__()
    code = register(host)["code"]
    borrower.send_json({"type": "connect", "code": code, "name": "Sam's MacBook Air", **borrower_extra})
    assert borrower.receive_json()["type"] == "waiting_approval"
    assert host.receive_json()["type"] == "pair_request"
    host.send_json({"type": "pair_response", "allow": True})
    assert host.receive_json()["type"] == "paired"
    assert borrower.receive_json()["type"] == "paired"
    return host, borrower


def test_health():
    assert TestClient(create_app()).get("/health").json() == {"ok": True}


def test_host_gets_six_digit_code_with_ttl():
    with TestClient(create_app()).websocket_connect("/ws") as host:
        msg = register(host)
        assert len(msg["code"]) == 6 and msg["code"].isdigit()
        assert msg["display"] == f"{msg['code'][:3]} {msg['code'][3:]}"
        assert msg["expires_in"] == 600  # long enough to find your phone and send it


def test_borrower_needs_explicit_allow_then_messages_flow_both_ways():
    client = TestClient(create_app())
    host = client.websocket_connect("/ws").__enter__()
    borrower = client.websocket_connect("/ws").__enter__()
    display = register(host)["display"]

    borrower.send_json({"type": "connect", "code": display, "name": "Sam's MacBook Air"})  # "482 910" form accepted
    assert borrower.receive_json() == {"type": "waiting_approval", "host_name": "Jeremy's Mac Studio"}
    req = host.receive_json()
    assert req["type"] == "pair_request" and req["borrower_name"] == "Sam's MacBook Air"

    # Nothing is forwarded before the host approves.
    borrower.send_json({"type": "llm_request", "prompt": "hi"})
    assert borrower.receive_json() == {"type": "error", "reason": "not_paired"}

    host.send_json({"type": "pair_response", "allow": True})
    assert host.receive_json()["type"] == "paired"
    assert borrower.receive_json()["type"] == "paired"

    borrower.send_json({"type": "llm_request", "model": "llama3.2", "prompt": "hi"})
    assert host.receive_json() == {"type": "llm_request", "model": "llama3.2", "prompt": "hi", "from": "borrower", "peer_id": req["borrower_id"]}

    for msg in (
        {"type": "hardware_stats", "gpu": "M2 Ultra", "ram_gb": 64},
        {"type": "llm_token", "token": "Hel"},
        {"type": "job_log", "line": "Fra:1 Mem:120M"},
        {"type": "job_output", "name": "frame_0001.png", "data_b64": "iVBORw0KGgo="},
        {"type": "auto_pause", "state": "paused", "reason": "gaming"},
    ):
        host.send_json(msg)
        assert borrower.receive_json() == {**msg, "from": "host"}

    host.close()
    borrower.close()


def test_deny_burns_code_and_issues_new_one():
    client = TestClient(create_app())
    with client.websocket_connect("/ws") as host, client.websocket_connect("/ws") as borrower:
        old = register(host)["code"]
        borrower.send_json({"type": "connect", "code": old})
        borrower.receive_json()
        host.receive_json()
        host.send_json({"type": "pair_response", "allow": False})
        assert borrower.receive_json() == {"type": "denied", "reason": "host_denied"}
        new = host.receive_json()
        assert new["type"] == "code" and new["code"] != old

        borrower.send_json({"type": "connect", "code": old})
        assert borrower.receive_json()["reason"] == "invalid_code"


def test_three_wrong_guesses_lock_out_the_guesser():
    client = TestClient(create_app())
    with client.websocket_connect("/ws") as host, client.websocket_connect("/ws") as attacker:
        code = register(host)["code"]
        wrong = f"{(int(code) + 1) % 1_000_000:06d}"

        attacker.send_json({"type": "connect", "code": wrong})
        assert attacker.receive_json() == {"type": "error", "reason": "invalid_code", "strikes_left": 2}
        attacker.send_json({"type": "connect", "code": wrong})
        assert attacker.receive_json() == {"type": "error", "reason": "invalid_code", "strikes_left": 1}
        attacker.send_json({"type": "connect", "code": wrong})
        locked = attacker.receive_json()
        assert locked["reason"] == "locked" and locked["retry_in"] > 0

        # The host's code was burned and replaced, so the guesser's earlier
        # attempts give them nothing, and even the right code is refused.
        new = host.receive_json()
        assert new["type"] == "code" and new["code"] != code
        attacker.send_json({"type": "connect", "code": new["code"]})
        assert attacker.receive_json()["reason"] == "locked"


def test_code_expires_and_rotates():
    client = TestClient(create_app(code_ttl=0.3))
    with client.websocket_connect("/ws") as host, client.websocket_connect("/ws") as borrower:
        old = register(host)["code"]
        rotated = host.receive_json()  # pushed automatically when the TTL runs out
        assert rotated["type"] == "code" and rotated["code"] != old
        borrower.send_json({"type": "connect", "code": old})
        assert borrower.receive_json()["reason"] == "invalid_code"


def test_unanswered_request_times_out():
    client = TestClient(create_app(approval_timeout=0.3))
    with client.websocket_connect("/ws") as host, client.websocket_connect("/ws") as borrower:
        code = register(host)["code"]
        borrower.send_json({"type": "connect", "code": code})
        borrower.receive_json()
        host.receive_json()
        time.sleep(0.5)
        assert borrower.receive_json() == {"type": "denied", "reason": "timeout"}
        assert host.receive_json()["type"] == "pair_cancelled"
        assert host.receive_json()["type"] == "code"


def test_panic_kick_unlinks_and_issues_new_code():
    client = TestClient(create_app())
    host, borrower = pair(client)
    host.send_json({"type": "kick"})
    assert borrower.receive_json() == {"type": "kicked"}
    assert host.receive_json()["type"] == "code"
    borrower.send_json({"type": "job_request", "kind": "python"})
    assert borrower.receive_json() == {"type": "error", "reason": "not_paired"}
    host.close()
    borrower.close()


def test_borrower_leaving_frees_the_host():
    client = TestClient(create_app())
    host, borrower = pair(client)
    borrower.close()
    assert host.receive_json()["type"] == "peer_disconnected"
    assert host.receive_json()["type"] == "code"
    host.close()


def test_host_leaving_tells_borrower():
    client = TestClient(create_app())
    host, borrower = pair(client)
    host.close()
    assert borrower.receive_json() == {"type": "peer_disconnected"}
    borrower.close()


def test_bad_json_and_role_mixups_are_rejected():
    client = TestClient(create_app())
    with client.websocket_connect("/ws") as ws:
        ws.send_text("not json")
        assert ws.receive_json() == {"type": "error", "reason": "bad_json"}
        ws.send_json({"type": "pair_response", "allow": True})
        assert ws.receive_json() == {"type": "error", "reason": "not_host"}
        ws.send_json({"type": "ping"})
        assert ws.receive_json() == {"type": "pong"}


# ---------------------------------------------------------------- an open door for many people

DOOR = {"type": "register_host", "name": "Server", "seats": 2, "standing": "123456789", "key": "k" * 32}


def join(client, host, code="123 456 789", name="Sam"):
    ws = client.websocket_connect("/ws").__enter__()
    ws.send_json({"type": "connect", "code": code, "name": name, "client_id": f"{name}-id"})
    assert ws.receive_json()["type"] == "waiting_approval"
    asked = host.receive_json()
    assert (asked["type"], asked["borrower_name"], asked["client_id"]) == ("pair_request", name, f"{name}-id")
    host.send_json({"type": "pair_response", "borrower_id": asked["borrower_id"], "allow": True})
    assert host.receive_json()["type"] == "paired" and ws.receive_json()["type"] == "paired"
    return ws, asked["borrower_id"]


def test_many_people_share_one_standing_code():
    client = TestClient(create_app())
    with client.websocket_connect("/ws") as host:
        host.send_json(DOOR)
        code = host.receive_json()
        assert (code["code"], code["display"], code["expires_in"]) == ("123456789", "123 456 789", None)
        sam, sam_id = join(client, host, name="Sam")
        kim, kim_id = join(client, host, name="Kim")  # the same code again
        with client.websocket_connect("/ws") as late:
            late.send_json({"type": "connect", "code": "123456789"})
            assert late.receive_json() == {"type": "error", "reason": "full", "seats": 2}

        kim.send_json({"type": "llm_request", "prompt": "hi"})
        assert host.receive_json()["peer_id"] == kim_id
        host.send_json({"type": "llm_token", "token": "for Kim", "to": kim_id})
        host.send_json({"type": "auto_pause", "state": "paused"})  # everyone
        assert kim.receive_json() == {"type": "llm_token", "token": "for Kim", "from": "host"}
        assert kim.receive_json()["type"] == "auto_pause"
        assert sam.receive_json()["type"] == "auto_pause"  # never saw Kim's answer

        host.send_json({"type": "kick", "peer_id": sam_id})
        assert sam.receive_json() == {"type": "kicked"}
        kim.send_json({"type": "llm_request", "prompt": "still here"})
        assert host.receive_json()["prompt"] == "still here"
        kim.close()
        assert host.receive_json() == {"type": "peer_disconnected", "peer_id": kim_id}


def test_a_standing_code_survives_wrong_guesses_and_belongs_to_its_key():
    client = TestClient(create_app())
    with client.websocket_connect("/ws") as host, client.websocket_connect("/ws") as thief, client.websocket_connect("/ws") as guesser:
        host.send_json(DOOR)
        host.receive_json()
        for _ in range(3):
            guesser.send_json({"type": "connect", "code": "000000000"})
            guesser.receive_json()
        thief.send_json({**DOOR, "key": "x" * 32})
        assert thief.receive_json() == {"type": "error", "reason": "code_taken"}
        assert len(thief.receive_json()["code"]) == 6
        host.close()
        thief.send_json({**DOOR, "key": "x" * 32})  # still not theirs once the owner is away
        assert thief.receive_json() == {"type": "error", "reason": "code_taken"}
    with client.websocket_connect("/ws") as back:
        back.send_json(DOOR)
        assert back.receive_json()["code"] == "123456789"


def test_switching_between_one_friend_and_an_open_door_drops_nobody():
    client = TestClient(create_app())
    with client.websocket_connect("/ws") as host:
        host.send_json(DOOR)
        host.receive_json()
        sam, sam_id = join(client, host)
        host.send_json({"type": "register_host", "name": "Server"})  # one friend, and Sam is that one: no new code
        sam.send_json({"type": "llm_request", "prompt": "hi"})
        assert host.receive_json()["prompt"] == "hi"
        sam.close()
        assert host.receive_json()["type"] == "peer_disconnected"
        assert len(host.receive_json()["code"]) == 6


def test_the_relay_serves_the_borrow_page_but_no_owner_controls():
    client = TestClient(create_app())
    page = client.get("/")
    assert page.status_code == 200 and "<html data-join " in page.text
    assert client.get("/static/borrow.js").status_code == 200
    assert client.get("/static/server.py").status_code == 404 and client.get("/api/config").status_code == 404
