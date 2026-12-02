"""Test harness: isolated temp SQLite (WAL) + temp blob store, offline mocks."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, create_engine

from app.blobs.store import BlobStore, set_blob_store
from app.db import init_db, set_engine
from app.main import create_app


@dataclass
class Env:
    client: TestClient
    engine: object

    def session(self) -> Session:
        return Session(self.engine)

    def bootstrap(self) -> dict:
        """Create an isolated user+device+session+worker; returns credentials."""
        resp = self.client.post("/v1/auth/dev/bootstrap")
        assert resp.status_code == 200, resp.text
        return resp.json()

    @staticmethod
    def dev_headers(creds: dict) -> dict:
        return {"Authorization": f"Bearer {creds['access_token']}"}

    @staticmethod
    def worker_headers(creds: dict) -> dict:
        return {"Authorization": f"Bearer {creds['worker_token']}"}


@pytest.fixture
def env(tmp_path) -> Env:
    db_file = tmp_path / "test.db"
    engine = create_engine(
        f"sqlite:///{db_file.as_posix()}", connect_args={"check_same_thread": False}
    )
    set_engine(engine)
    init_db(engine)
    set_blob_store(BlobStore(tmp_path / "blobs"))
    app = create_app()
    with TestClient(app) as client:
        yield Env(client=client, engine=engine)
    set_engine(None)
    set_blob_store(None)


def new_uuid() -> str:
    return str(uuid.uuid4())
