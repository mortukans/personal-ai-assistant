"""PAIR-01 — reused / expired pairing codes are rejected."""

from __future__ import annotations

from app.db import PairingCode

from .conftest import Env, valid_public_key


def _finish_body(code: str) -> dict:
    return {
        "pairing_code": code,
        "device_type": "watch",
        "public_key": valid_public_key(),
        "device_name": "My Watch",
    }


def test_pair_01_reused_code_rejected(env: Env):
    creds = env.bootstrap()
    start = env.client.post("/v1/auth/device/pair/start", headers=Env.dev_headers(creds))
    assert start.status_code == 200
    code = start.json()["pairing_code"]

    first = env.client.post("/v1/auth/device/pair/finish", json=_finish_body(code))
    assert first.status_code == 200
    assert first.json()["access_token"]

    # Reuse: the consumed code must be rejected.
    second = env.client.post("/v1/auth/device/pair/finish", json=_finish_body(code))
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "conflict"


def test_pair_01_expired_code_rejected(env: Env):
    creds = env.bootstrap()
    start = env.client.post("/v1/auth/device/pair/start", headers=Env.dev_headers(creds))
    code = start.json()["pairing_code"]

    # Force expiry.
    with env.session() as s:
        row = s.get(PairingCode, code)
        row.expires_at = "2000-01-01T00:00:00.000Z"
        s.add(row)
        s.commit()

    resp = env.client.post("/v1/auth/device/pair/finish", json=_finish_body(code))
    assert resp.status_code == 409


def test_worker_pairing_roundtrip(env: Env):
    creds = env.bootstrap()
    start = env.client.post("/v1/workers/pair/start", headers=Env.dev_headers(creds))
    assert start.status_code == 200
    challenge = start.json()["pairing_challenge"]

    finish = env.client.post(
        "/v1/workers/pair/finish",
        json={
            "pairing_challenge": challenge,
            "name": "pc-1",
            "platform": "windows",
            "capabilities": ["read_repo", "edit_branch"],
        },
    )
    assert finish.status_code == 200
    assert finish.json()["worker_token"]

    # Reused challenge rejected.
    again = env.client.post(
        "/v1/workers/pair/finish",
        json={
            "pairing_challenge": challenge,
            "name": "pc-1",
            "platform": "windows",
            "capabilities": [],
        },
    )
    assert again.status_code == 409
