"""Backend client: retries with backoff + idempotent result submission."""

from __future__ import annotations

import httpx
import pytest

from tests.stub_backend import FakeBackend, make_client
from worker.client import BackendClient
from worker.models import ClaimedTask, CodingResult, ResultStatus


def _result(task_id: str) -> CodingResult:
    return CodingResult(task_id=task_id, status=ResultStatus.COMPLETED, summary="ok")


@pytest.mark.asyncio
async def test_next_task_204_returns_none() -> None:
    backend = FakeBackend()
    client = BackendClient("http://b.test", "tok", client=make_client(backend))
    assert await client.next_task("w-test") is None
    await client.aclose()


@pytest.mark.asyncio
async def test_next_task_sends_long_poll_wait() -> None:
    backend = FakeBackend()
    client = BackendClient(
        "http://b.test", "tok", poll_timeout_seconds=20, client=make_client(backend)
    )
    await client.next_task("w-test")
    assert backend.next_task_waits == ["20"]
    await client.aclose()


@pytest.mark.asyncio
async def test_next_task_returns_claimed() -> None:
    backend = FakeBackend()
    backend.add_task(instruction="x")
    client = BackendClient("http://b.test", "tok", client=make_client(backend))
    claimed = await client.next_task("w-test")
    assert isinstance(claimed, ClaimedTask)
    assert claimed.instruction == "x"
    await client.aclose()


@pytest.mark.asyncio
async def test_submit_result_retries_then_succeeds_idempotently() -> None:
    backend = FakeBackend()
    task_id = backend.add_task()
    backend.fail_result_times = 2  # two transient 503s before success
    client = BackendClient("http://b.test", "tok", max_retries=5, client=make_client(backend))

    await client.submit_result(task_id, _result(task_id), idempotency_key="fixed-key")

    # Retried 3 times total, all under the SAME idempotency key...
    assert backend.result_submissions == ["fixed-key", "fixed-key", "fixed-key"]
    # ...and the backend recorded exactly one result.
    assert len(backend.results) == 1
    await client.aclose()


@pytest.mark.asyncio
async def test_submit_result_duplicate_key_is_idempotent() -> None:
    backend = FakeBackend()
    task_id = backend.add_task()
    client = BackendClient("http://b.test", "tok", client=make_client(backend))

    await client.submit_result(task_id, _result(task_id), idempotency_key="k")
    await client.submit_result(task_id, _result(task_id), idempotency_key="k")

    assert len(backend.results) == 1  # same logical submission
    await client.aclose()


@pytest.mark.asyncio
async def test_transport_error_is_retried() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/heartbeat"):
            calls["n"] += 1
            if calls["n"] == 1:
                raise httpx.ConnectError("boom", request=request)
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    inner = httpx.AsyncClient(base_url="http://b.test", transport=transport)
    client = BackendClient("http://b.test", "tok", max_retries=3, client=inner)
    assert (await client.heartbeat("w-test")).ok is True
    assert calls["n"] == 2  # first raised, retried, second succeeded
    await client.aclose()
