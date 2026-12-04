"""Operator CLI (python -m app.cli) — unit tests of the functions, no subprocess."""

from __future__ import annotations

import io
import re

from fastapi.testclient import TestClient
from sqlmodel import select

from app import cli
from app.config import get_settings
from app.db import Device, PairingCode, User
from app.main import create_app

from .conftest import _make_env, valid_public_key

CODE_RE = re.compile(r"^[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}$")
CHALLENGE_RE = re.compile(r"^[0-9a-f]{32}$")


def test_pair_code_creates_then_reuses_single_owner(tmp_path):
    env = _make_env(tmp_path)
    settings = get_settings()
    with env.session() as s:
        row = cli.create_pairing_code(s, settings)
        s.commit()
        assert CODE_RE.match(row.code) and row.kind == "device"
        owner = s.get(User, row.user_id)
        assert (owner.identity_provider, owner.subject) == ("local", "owner")
    with env.session() as s:
        row2 = cli.create_pairing_code(s, settings, worker=True)
        s.commit()
        assert CHALLENGE_RE.match(row2.code) and row2.kind == "worker"
        assert row2.user_id == row.user_id
        assert len(s.exec(select(User)).all()) == 1  # reused, not duplicated


def test_main_pair_code_output_and_pairing_roundtrip(tmp_path):
    env = _make_env(tmp_path)
    out = io.StringIO()
    assert cli.main(["pair-code"], out=out) == 0
    text = out.getvalue()
    code = re.search(r"Device pairing code: (\S+)", text).group(1)
    assert CODE_RE.match(code)
    assert "Expires at:" in text
    with env.session() as s:
        assert s.get(PairingCode, code).kind == "device"

    out = io.StringIO()
    assert cli.main(["pair-code", "--worker"], out=out) == 0
    challenge = re.search(r"Worker pairing challenge: (\S+)", out.getvalue()).group(1)
    assert CHALLENGE_RE.match(challenge)

    # The printed code (typed in UPPERCASE) pairs a device; the challenge pairs a worker.
    with TestClient(create_app()) as client:
        r = client.post("/v1/auth/device/pair/finish", json={
            "pairing_code": code.upper(), "device_type": "iphone",
            "public_key": valid_public_key(), "device_name": "Phone",
        })
        assert r.status_code == 200, r.text
        tokens = r.json()
        me = client.get("/v1/me", headers={"Authorization": f"Bearer {tokens['access_token']}"})
        assert me.status_code == 200
        w = client.post("/v1/workers/pair/finish", json={
            "pairing_challenge": challenge.upper(), "name": "pc", "platform": "windows",
            "capabilities": ["read_repo"],
        })
        assert w.status_code == 200, w.text

        # list-devices shows it; revoke-device kills the session.
        out = io.StringIO()
        assert cli.main(["list-devices"], out=out) == 0
        assert tokens["device_id"] in out.getvalue()

        out = io.StringIO()
        assert cli.main(["revoke-device", tokens["device_id"]], out=out) == 0
        assert "Revoked device" in out.getvalue()
        with env.session() as s:
            assert s.get(Device, tokens["device_id"]).revoked_at is not None
        me = client.get("/v1/me", headers={"Authorization": f"Bearer {tokens['access_token']}"})
        assert me.status_code == 401

        out = io.StringIO()
        assert cli.main(["revoke-device", "does-not-exist"], out=out) == 1
        assert "Unknown device id" in out.getvalue()


def test_list_devices_empty(tmp_path):
    _make_env(tmp_path)
    out = io.StringIO()
    assert cli.main(["list-devices"], out=out) == 0
    assert "No devices paired" in out.getvalue()
