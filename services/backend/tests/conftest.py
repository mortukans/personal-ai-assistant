"""Test harness: isolated temp SQLite (WAL) + temp blob store, offline mocks.

The dev bootstrap route is OFF by default (BUILD_SPEC §10); the suite enables it
explicitly so credentials can be minted without pairing hardware.
"""

from __future__ import annotations

import json
import os
import uuid
from dataclasses import dataclass

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, create_engine

from app.blobs.store import BlobStore, set_blob_store
from app.config import get_settings
from app.db import Device, User, Worker, init_db, set_engine
from app.ids import iso, new_id
from app.main import create_app
from app.push import set_push_provider
from app.security import issue_device_session, issue_worker_token

os.environ["ENABLE_DEV_ROUTES"] = "true"
get_settings.cache_clear()


@dataclass
class Env:
    client: TestClient
    engine: object

    def session(self) -> Session:
        return Session(self.engine)

    def bootstrap(self) -> dict:
        """The dev user+device+session+worker (idempotent); returns credentials."""
        resp = self.client.post("/v1/auth/dev/bootstrap")
        assert resp.status_code == 200, resp.text
        return resp.json()

    def make_user(self, label: str = "other") -> dict:
        """A SEPARATE user+device+session+worker, inserted directly (same shape)."""
        settings = get_settings()
        with self.session() as s:
            user = User(id=new_id(), identity_provider="local", subject=label, created_at=iso())
            s.add(user)
            device = Device(
                id=new_id(), user_id=user.id, type="iphone", name=f"{label}-iphone",
                public_key="test", last_seen_at=iso(),
            )
            s.add(device)
            access, refresh, _ = issue_device_session(
                s, device.id,
                access_ttl=settings.access_token_ttl, refresh_ttl=settings.refresh_token_ttl,
            )
            worker = Worker(
                id=new_id(), user_id=user.id, name=f"{label}-worker", platform="linux",
                capabilities=json.dumps(["read_repo", "edit_branch", "run_tests"]),
                last_heartbeat=iso(),
            )
            s.add(worker)
            worker_token = issue_worker_token(s, worker)
            s.commit()
            return {
                "user_id": user.id,
                "device_id": device.id,
                "access_token": access,
                "refresh_token": refresh,
                "worker_id": worker.id,
                "worker_token": worker_token,
            }

    @staticmethod
    def dev_headers(creds: dict) -> dict:
        return {"Authorization": f"Bearer {creds['access_token']}"}

    @staticmethod
    def worker_headers(creds: dict) -> dict:
        return {"Authorization": f"Bearer {creds['worker_token']}"}


def _make_env(tmp_path) -> Env:
    db_file = tmp_path / "test.db"
    engine = create_engine(
        f"sqlite:///{db_file.as_posix()}", connect_args={"check_same_thread": False}
    )
    set_engine(engine)
    init_db(engine)
    set_blob_store(BlobStore(tmp_path / "blobs"))
    return Env(client=None, engine=engine)


@pytest.fixture(autouse=True)
def _reset_process_globals():
    """Every test starts and ends with no process-wide engine/blob store."""
    yield
    set_engine(None)
    set_blob_store(None)
    set_push_provider(None)


@pytest.fixture
def env(tmp_path) -> Env:
    e = _make_env(tmp_path)
    app = create_app()
    with TestClient(app) as client:
        e.client = client
        yield e


@pytest.fixture
def settings_env(monkeypatch):
    """Override settings via environment for one test (restores the cache after)."""

    def _apply(**values: str) -> None:
        for key, value in values.items():
            monkeypatch.setenv(key.upper(), value)
        get_settings.cache_clear()

    yield _apply
    get_settings.cache_clear()


def new_uuid() -> str:
    return str(uuid.uuid4())


def valid_public_key(seed: int = 7) -> str:
    """base64 of a 65-byte X9.63-shaped P-256 point (0x04 || 32 || 32).

    The backend validates the shape only (BUILD_SPEC §14), so a deterministic
    stand-in is enough for tests; the apps send a real CryptoKit key.
    """
    import base64

    raw = bytes([0x04]) + bytes((seed + i) % 256 for i in range(64))
    return base64.b64encode(raw).decode("ascii")
