"""Phase 6 hardening (BUILD_SPEC §14): server kill switch, revocation, token rotation,
OS credential store, and the tag-only mock mode."""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import types
from pathlib import Path

import pytest

from tests.conftest import SUCCESS_CMD, RepoInfo, build_settings, make_backend_client
from tests.stub_backend import FakeBackend, make_client
from worker import pair, rotate
from worker.client import BackendClient, BackendError
from worker.config import load_dotenv, load_settings
from worker.main import Worker, startup_settings
from worker.security import keyring_store
from worker.security.keyring_store import KeyringUnavailable

CAPS = ["read_repo", "edit_branch", "run_tests"]


async def _wait_for(predicate, timeout: float, step: float = 0.02) -> bool:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if predicate():
            return True
        await asyncio.sleep(step)
    return predicate()


# ---------------------------------------------------------------------------
# 1. paused (server kill switch) + revoked (401)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_paused_worker_heartbeats_but_never_claims_then_resumes(
    git_repo: RepoInfo, caplog: pytest.LogCaptureFixture
) -> None:
    backend = FakeBackend()
    backend.paused = True
    backend.add_task(instruction="implement the change", granted_capabilities=CAPS)
    settings = build_settings(git_repo, {"unit-tests": SUCCESS_CMD})
    worker = Worker(settings, client=make_backend_client(backend))
    caplog.set_level(logging.INFO, logger="pc_worker")

    run_task = asyncio.ensure_future(worker.run())
    try:
        await asyncio.sleep(2.5)  # several heartbeats (1 s) while paused
        assert backend.heartbeats >= 2
        assert worker.paused is True
        assert backend.next_task_waits == [], "a paused worker never calls next-task"
        assert backend.queue, "the task is still queued"
        assert not backend.results

        backend.paused = False  # POST /v1/workers/{id}/resume happened
        assert await _wait_for(lambda: bool(backend.results), timeout=15)
    finally:
        worker.stop()
        await asyncio.wait_for(run_task, timeout=5)

    assert worker.paused is False
    submitted = next(iter(backend.results.values()))
    assert submitted["status"] == "completed"
    messages = [r.getMessage() for r in caplog.records if r.name == "pc_worker"]
    assert sum("paused by the backend" in m for m in messages) == 1  # logged once per change
    assert sum("resumed by the backend" in m for m in messages) == 1
    assert worker.stop_reason is None


@pytest.mark.asyncio
async def test_pause_flag_does_not_stop_a_running_job(git_repo: RepoInfo) -> None:
    """Pausing stops new claims; the job already running finishes normally."""
    backend = FakeBackend()
    backend.add_task(instruction="implement the change", granted_capabilities=CAPS)
    settings = build_settings(git_repo, {"unit-tests": SUCCESS_CMD})
    worker = Worker(settings, client=make_backend_client(backend))

    run_task = asyncio.ensure_future(worker.run())
    try:
        assert await _wait_for(lambda: not backend.queue, timeout=10)  # claimed
        backend.paused = True
        assert await _wait_for(lambda: bool(backend.results), timeout=15)
        backend.add_task(instruction="second task", granted_capabilities=CAPS)
        await asyncio.sleep(2.0)
        assert backend.queue, "the second task is not claimed while paused"
    finally:
        worker.stop()
        await asyncio.wait_for(run_task, timeout=5)
    assert next(iter(backend.results.values()))["status"] == "completed"


@pytest.mark.asyncio
async def test_revoked_worker_stops_cleanly_without_spinning(git_repo: RepoInfo) -> None:
    backend = FakeBackend()
    backend.revoke()  # DELETE /v1/workers/{id}: heartbeat/next-task -> 401
    backend.add_task(instruction="implement the change", granted_capabilities=CAPS)
    settings = build_settings(git_repo, {"unit-tests": SUCCESS_CMD})
    worker = Worker(settings, client=make_backend_client(backend))

    await asyncio.wait_for(worker.run(), timeout=5)  # returns on its own

    assert worker.stop_reason is not None
    assert "401" in worker.stop_reason and "revoked" in worker.stop_reason
    # Exactly one rejected heartbeat; no retry storm, no claim attempt with a dead token.
    assert backend.unauthorized_hits == ["/v1/workers/w-test/heartbeat"]
    assert backend.heartbeats == 0 and backend.next_task_waits == []
    assert backend.queue, "the task is left for the backend to reassign"
    assert worker.heartbeat_failures >= settings.heartbeat_failures_to_cancel


@pytest.mark.asyncio
async def test_revocation_mid_job_cancels_through_the_heartbeat_path(git_repo: RepoInfo) -> None:
    backend = FakeBackend()
    backend.add_task(
        instruction="[mock:timeout] long running", granted_capabilities=CAPS, max_runtime_seconds=60
    )
    settings = build_settings(git_repo, {"unit-tests": SUCCESS_CMD})
    worker = Worker(settings, client=make_backend_client(backend))
    worker.executor.cancel_poll_seconds = 0.2

    run_task = asyncio.ensure_future(worker.run())
    try:
        assert await _wait_for(lambda: not backend.queue, timeout=10)  # claimed + running
        await asyncio.sleep(0.5)
        backend.revoke()
        await asyncio.wait_for(run_task, timeout=20)  # the loop exits by itself
    finally:
        worker.stop()
        if not run_task.done():
            await asyncio.wait_for(run_task, timeout=5)

    assert worker.stop_reason is not None and "401" in worker.stop_reason
    # The job was canceled (lease lost) and its result could not be delivered with the
    # dead token, so it sits in the spool rather than being lost or faked.
    assert not backend.results
    entries = worker.spool.entries()
    assert len(entries) == 1
    assert entries[0].result.status.value == "canceled"
    assert "revoked" in (entries[0].result.error or "")
    # Only the one 401 on the heartbeat and a handful of rejected posts: no hot loop.
    assert backend.heartbeats <= 4
    assert len(backend.unauthorized_hits) <= 8


@pytest.mark.asyncio
async def test_next_task_401_takes_the_same_stop_path(git_repo: RepoInfo) -> None:
    settings = build_settings(git_repo, {})
    backend = FakeBackend()
    worker = Worker(settings, client=make_backend_client(backend))
    worker._on_unauthorized("next-task", BackendError(401, "nope"))
    assert worker._stop.is_set()
    assert worker.stop_reason is not None and "next-task" in worker.stop_reason
    assert worker.executor._external_cancel_reason is not None
    assert "revoked" in worker.executor._external_cancel_reason
    await worker.client.aclose()


# ---------------------------------------------------------------------------
# 2. python -m worker.rotate
# ---------------------------------------------------------------------------


def _rotate_factory(backend: FakeBackend):
    def make(_url: str, token: str) -> BackendClient:
        return BackendClient("http://backend.test", token, client=make_client(backend, token=token))

    return make


def _env_file(tmp_path: Path, token: str = "worker-token") -> Path:
    env_file = tmp_path / ".env"
    env_file.write_text(
        f"BACKEND_URL=http://backend.test\nWORKER_ID=w-test\nWORKER_TOKEN={token}\n# keep me\n",
        encoding="utf-8",
    )
    return env_file


def test_rotate_writes_new_token_to_env_and_never_prints_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    backend = FakeBackend()
    backend.enforce_token("worker-token")
    env_file = _env_file(tmp_path)

    rc = rotate.main(
        ["--env", str(env_file), "--write-env", str(env_file)],
        client_factory=_rotate_factory(backend),
        environ={},
    )

    assert rc == 0
    assert backend.rotations == ["w-test"]
    values = load_dotenv(env_file)
    new_token = values["WORKER_TOKEN"]
    assert new_token.startswith("wtok-rotated-") and new_token == backend.current_token
    assert values["WORKER_ID"] == "w-test" and values["BACKEND_URL"] == "http://backend.test"
    assert "# keep me" in env_file.read_text(encoding="utf-8")
    out, err = capsys.readouterr()
    assert new_token not in out and new_token not in err
    assert "worker-token" not in out  # the old one neither
    assert "WORKER_ID=w-test" in out and "restart the worker" in out
    # Grace: the old token still works until the backend expires it, then dies.
    assert "worker-token" in backend.previous_tokens
    backend.expire_grace()
    assert "worker-token" not in backend.previous_tokens


def test_rotate_refuses_without_a_destination(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    backend = FakeBackend()
    rc = rotate.main(
        ["--env", str(_env_file(tmp_path))], client_factory=_rotate_factory(backend), environ={}
    )
    assert rc == 2
    assert backend.rotations == []  # nothing rotated, nothing lost
    assert "--write-env" in capsys.readouterr().err


def test_rotate_fails_clearly_when_the_token_is_already_dead(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    backend = FakeBackend()
    backend.revoke()
    env_file = _env_file(tmp_path)
    rc = rotate.main(
        ["--env", str(env_file), "--write-env", str(env_file)],
        client_factory=_rotate_factory(backend),
        environ={},
    )
    assert rc == 1
    err = capsys.readouterr().err
    assert "rotation failed" in err and "401" in err and "re-pair" in err
    assert load_dotenv(env_file)["WORKER_TOKEN"] == "worker-token"  # untouched


def test_rotate_without_current_credentials(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    env_file = tmp_path / "empty.env"
    env_file.write_text("BACKEND_URL=http://backend.test\n", encoding="utf-8")
    rc = rotate.main(
        ["--env", str(env_file), "--write-env", str(env_file)],
        client_factory=_rotate_factory(FakeBackend()),
        environ={},
    )
    assert rc == 2
    assert "pair first" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# 3. WORKER_SECRETS_BACKEND=keyring
# ---------------------------------------------------------------------------


class PasswordDeleteError(Exception):
    """Same name as ``keyring.errors.PasswordDeleteError``."""


class _FakeKeyring(types.ModuleType):
    """Stand-in for the ``keyring`` package: an in-memory (service, username) store."""

    def __init__(self) -> None:
        super().__init__("keyring")
        self.store: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.store.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.store[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        if (service, username) not in self.store:
            raise PasswordDeleteError(f"no entry for {username}")
        del self.store[(service, username)]


@pytest.fixture
def fake_keyring(monkeypatch: pytest.MonkeyPatch) -> _FakeKeyring:
    fake = _FakeKeyring()
    monkeypatch.setitem(sys.modules, "keyring", fake)
    return fake


def test_keyring_backend_reads_token_and_api_key(fake_keyring: _FakeKeyring) -> None:
    fake_keyring.store[("assistant-worker", "WORKER_TOKEN")] = "kr-token"
    fake_keyring.store[("assistant-worker", "ANTHROPIC_API_KEY")] = "sk-ant-kr"

    settings = load_settings(
        environ={"WORKER_SECRETS_BACKEND": "keyring", "WORKER_ID": "w-1", "WORKER_TOKEN": "stale"},
        dotenv_path=None,
    )

    assert settings.secrets_backend == "keyring"
    assert settings.worker_token == "kr-token"  # the credential store wins over env/.env
    assert settings.anthropic_api_key == "sk-ant-kr"
    assert settings.worker_id == "w-1"  # non-secrets still come from env/.env
    assert settings.masked()["worker_token"] == "***"


def test_keyring_backend_falls_back_to_env_for_missing_entries(fake_keyring: _FakeKeyring) -> None:
    fake_keyring.store[("assistant-worker", "WORKER_TOKEN")] = "kr-token"
    settings = load_settings(
        environ={"WORKER_SECRETS_BACKEND": "keyring", "ANTHROPIC_API_KEY": "sk-from-env"},
        dotenv_path=None,
    )
    assert settings.worker_token == "kr-token"
    assert settings.anthropic_api_key == "sk-from-env"


def test_env_backend_never_imports_keyring(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "keyring", None)  # import would raise
    settings = load_settings(environ={"WORKER_TOKEN": "t", "WORKER_ID": "w"}, dotenv_path=None)
    assert settings.secrets_backend == "env" and settings.worker_token == "t"


def test_keyring_missing_package_is_a_clear_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "keyring", None)
    with pytest.raises(KeyringUnavailable, match=r"keyring.*not installed"):
        load_settings(environ={"WORKER_SECRETS_BACKEND": "keyring"}, dotenv_path=None)
    with pytest.raises(SystemExit, match="WORKER_SECRETS_BACKEND=keyring"):
        startup_settings(environ={"WORKER_SECRETS_BACKEND": "keyring"}, dotenv_path=None)


def test_bad_secrets_backend_rejected() -> None:
    with pytest.raises(ValueError, match="WORKER_SECRETS_BACKEND"):
        load_settings(environ={"WORKER_SECRETS_BACKEND": "vault"}, dotenv_path=None)


def test_keyring_values_live_only_in_settings_after_scrub(
    fake_keyring: _FakeKeyring, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Phase 4 scrub still applies: no token/key in os.environ after startup."""
    fake_keyring.store[("assistant-worker", "WORKER_TOKEN")] = "kr-token"
    fake_keyring.store[("assistant-worker", "ANTHROPIC_API_KEY")] = "sk-ant-kr"
    monkeypatch.setenv("WORKER_SECRETS_BACKEND", "keyring")
    monkeypatch.setenv("WORKER_ID", "w-1")
    monkeypatch.setenv("WORKER_TOKEN", "stale-env-token")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "stale-env-key")

    settings = startup_settings(dotenv_path=None)

    assert settings.worker_token == "kr-token" and settings.anthropic_api_key == "sk-ant-kr"
    assert "WORKER_TOKEN" not in os.environ and "ANTHROPIC_API_KEY" not in os.environ
    assert "kr-token" not in os.environ.values() and "sk-ant-kr" not in os.environ.values()


def test_keyring_store_helpers(fake_keyring: _FakeKeyring) -> None:
    assert keyring_store.get_secret("WORKER_TOKEN") == ""
    keyring_store.set_secret("WORKER_TOKEN", "abc")
    assert fake_keyring.store[("assistant-worker", "WORKER_TOKEN")] == "abc"
    assert keyring_store.get_secret("WORKER_TOKEN") == "abc"
    assert keyring_store.delete_secret("WORKER_TOKEN") is True
    assert keyring_store.delete_secret("WORKER_TOKEN") is False
    with pytest.raises(ValueError):
        keyring_store.get_secret("WORKER_ID")  # not a keyring-managed secret
    with pytest.raises(ValueError):
        keyring_store.set_secret("WORKER_TOKEN", "")


def _pair_factory(backend: FakeBackend):
    def make(_url: str) -> BackendClient:
        return BackendClient("http://backend.test", "", client=make_client(backend, token=""))

    return make


def test_pair_write_keyring_stores_token_in_credential_store(
    fake_keyring: _FakeKeyring, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("BACKEND_URL=http://backend.test\n", encoding="utf-8")
    backend = FakeBackend()

    rc = pair.main(
        ["abcd-ef01-2345", "--write-keyring", "--write-env", str(env_file)],
        client_factory=_pair_factory(backend),
        environ={},
    )

    assert rc == 0
    token = fake_keyring.store[("assistant-worker", "WORKER_TOKEN")]
    assert token.startswith("wtok-")
    values = load_dotenv(env_file)
    assert values["WORKER_ID"] == "w-paired"
    assert values["WORKER_SECRETS_BACKEND"] == "keyring"
    assert "WORKER_TOKEN" not in values  # the token is only in the credential store
    out, err = capsys.readouterr()
    assert token not in out and token not in err
    # And the worker reads it back from there.
    settings = load_settings(environ={}, dotenv_path=env_file)
    assert settings.worker_token == token and settings.worker_id == "w-paired"


def test_pair_write_keyring_without_keyring_package_fails_loudly(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setitem(sys.modules, "keyring", None)
    env_file = tmp_path / ".env"
    rc = pair.main(
        ["abcd-ef01-2345", "--write-keyring", "--write-env", str(env_file)],
        client_factory=_pair_factory(FakeBackend()),
        environ={},
    )
    assert rc == 3
    assert "keyring" in capsys.readouterr().err
    assert not env_file.exists()  # nothing half-written


def test_rotate_write_keyring(
    fake_keyring: _FakeKeyring, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_keyring.store[("assistant-worker", "WORKER_TOKEN")] = "worker-token"
    env_file = tmp_path / ".env"
    env_file.write_text(
        "BACKEND_URL=http://backend.test\nWORKER_ID=w-test\nWORKER_SECRETS_BACKEND=keyring\n",
        encoding="utf-8",
    )
    backend = FakeBackend()
    backend.enforce_token("worker-token")

    rc = rotate.main(
        ["--env", str(env_file), "--write-keyring"],
        client_factory=_rotate_factory(backend),
        environ={},
    )

    assert rc == 0
    stored = fake_keyring.store[("assistant-worker", "WORKER_TOKEN")]
    assert stored == backend.current_token and stored.startswith("wtok-rotated-")
    assert "WORKER_TOKEN" not in load_dotenv(env_file)
    out, err = capsys.readouterr()
    assert stored not in out and stored not in err


# ---------------------------------------------------------------------------
# 4. mock adapter: tag-only in auto mode, explicit mode still forces
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_plain_failure_words_no_longer_change_mock_behaviour(git_repo: RepoInfo) -> None:
    from tests.conftest import build_executor
    from worker.models import ClaimedTask, ResultStatus

    backend = FakeBackend()
    executor = build_executor(git_repo, backend, commands={"unit-tests": SUCCESS_CMD})
    task_id = backend.add_task(
        instruction="fix the failing test so it does not hang or timeout",
        granted_capabilities=CAPS,
    )
    result = await asyncio.wait_for(
        executor.execute(ClaimedTask.model_validate(backend._claimed(task_id))), timeout=30
    )
    assert result.status is ResultStatus.COMPLETED

    tagged = backend.add_task(instruction="[mock:failure] same words", granted_capabilities=CAPS)
    result2 = await asyncio.wait_for(
        executor.execute(ClaimedTask.model_validate(backend._claimed(tagged))), timeout=30
    )
    assert result2.status is ResultStatus.FAILED

    executor.settings.mock_mode = "timeout"  # WORKER_MOCK_MODE=timeout forces, tag or not
    forced = backend.add_task(
        instruction="[mock:failure] forced", granted_capabilities=CAPS, max_runtime_seconds=1
    )
    result3 = await asyncio.wait_for(
        executor.execute(ClaimedTask.model_validate(backend._claimed(forced))), timeout=30
    )
    assert result3.status is ResultStatus.CANCELED
