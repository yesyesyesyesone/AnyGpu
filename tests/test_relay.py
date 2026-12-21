"""Relay tests: pairing, TTL, 3-strike lockout, Allow/Deny, and message forwarding."""

import time

from fastapi.testclient import TestClient

from relay.server import create_app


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
        assert msg["expires_in"] == 60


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
    assert host.receive_json() == {"type": "llm_request", "model": "llama3.2", "prompt": "hi", "from": "borrower"}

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
    assert host.receive_json() == {"type": "peer_disconnected"}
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
