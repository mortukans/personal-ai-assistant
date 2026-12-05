"""`python -m worker.pair`: pair/finish against the stub backend; token never printed."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.stub_backend import FakeBackend, make_client
from worker import pair
from worker.client import BackendClient
from worker.config import load_dotenv


def _factory(backend: FakeBackend):
    def make(_url: str) -> BackendClient:
        return BackendClient("http://backend.test", "", client=make_client(backend, token=""))

    return make


def test_pair_prints_worker_id_only(capsys: pytest.CaptureFixture[str]) -> None:
    backend = FakeBackend()
    backend.pair_challenge = "abcd-ef01-2345"

    rc = pair.main(
        ["  ABCD-EF01-2345 ", "--backend", "http://backend.test", "--name", "my-pc"],
        client_factory=_factory(backend),
        environ={},
    )

    assert rc == 0
    out, err = capsys.readouterr()
    assert "WORKER_ID=w-paired" in out
    assert "wtok-" not in out and "wtok-" not in err  # token never printed
    req = backend.pair_requests[0]
    assert req["pairing_challenge"] == "abcd-ef01-2345"  # stripped + lowercased
    assert req["name"] == "my-pc"
    assert req["platform"]
    assert "read_repo" in req["capabilities"]
    assert "network_access" not in req["capabilities"]


def test_pair_write_env_updates_in_place(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "BACKEND_URL=http://backend.test\nWORKER_TOKEN=old\n# keep me\nCLAUDE_ADAPTER=mock\n",
        encoding="utf-8",
    )
    backend = FakeBackend()

    rc = pair.main(
        ["abcd-ef01-2345", "--write-env", str(env_file)],
        client_factory=_factory(backend),
        environ={},
    )

    assert rc == 0
    values = load_dotenv(env_file)
    assert values["WORKER_ID"] == "w-paired"
    assert values["WORKER_TOKEN"].startswith("wtok-")
    assert values["BACKEND_URL"] == "http://backend.test"  # taken from the .env, untouched
    assert values["CLAUDE_ADAPTER"] == "mock"
    text = env_file.read_text(encoding="utf-8")
    assert "# keep me" in text
    assert text.count("WORKER_TOKEN=") == 1
    out, _ = capsys.readouterr()
    assert values["WORKER_TOKEN"] not in out


def test_pair_wrong_challenge_fails(capsys: pytest.CaptureFixture[str]) -> None:
    backend = FakeBackend()
    backend.pair_challenge = "abcd-ef01-2345"
    rc = pair.main(
        ["0000-0000-0000", "--backend", "http://backend.test"],
        client_factory=_factory(backend),
        environ={},
    )
    assert rc == 1
    _, err = capsys.readouterr()
    assert "pairing failed" in err


def test_write_env_creates_file(tmp_path: Path) -> None:
    env_file = tmp_path / "new.env"
    pair.write_env(env_file, "w-1", "tok-1")
    assert load_dotenv(env_file) == {"WORKER_ID": "w-1", "WORKER_TOKEN": "tok-1"}


def test_main_hint_names_pair_command() -> None:
    from worker.main import PAIR_HINT

    assert "python -m worker.pair" in PAIR_HINT
