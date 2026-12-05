"""PRIV-02 — tokens/secrets never appear in logs."""

from __future__ import annotations

import io
import logging

from app.logging_config import (
    JsonFormatter,
    RedactionFilter,
    get_logger,
    redact,
    register_secret,
    setup_logging,
)

from .conftest import Env


def _capture_handler() -> tuple[logging.Handler, io.StringIO]:
    """A handler mirroring production redaction, writing to a buffer."""
    buf = io.StringIO()
    handler = logging.StreamHandler(buf)
    handler.addFilter(RedactionFilter())
    handler.setFormatter(JsonFormatter())
    return handler, buf


def test_priv_02_redact_bearer_and_secret():
    token = "abc123SECRETtoken456value"
    register_secret(token)
    assert token not in redact(f"Authorization: Bearer {token}")
    assert "[REDACTED]" in redact(f"Authorization: Bearer {token}")
    assert token not in redact(f'{{"access_token": "{token}"}}')
    assert "[REDACTED]" in redact(f"api_key={token}")
    assert "[REDACTED]" in redact("key sk-abcdefgh12345678")


def test_priv_02_logged_secret_is_masked():
    setup_logging("json", "INFO")
    handler, buf = _capture_handler()
    log = get_logger("priv-test")
    log.addHandler(handler)
    try:
        secret = "topsecret-worker-token-zzz999"
        register_secret(secret)
        # Even a deliberate leak attempt is masked by the redaction filter.
        log.info("worker authenticated with token %s", secret)
        log.info("raw header Authorization: Bearer %s done", secret)
    finally:
        log.removeHandler(handler)
    output = buf.getvalue()
    assert secret not in output
    assert "[REDACTED]" in output


def test_priv_02_live_request_does_not_log_token(env: Env):
    creds = env.bootstrap()
    token = creds["worker_token"]

    handler, buf = _capture_handler()
    root = logging.getLogger()
    root.addHandler(handler)
    try:
        resp = env.client.get(
            f"/v1/workers/next-task?worker_id={creds['worker_id']}&wait=0",
            headers=Env.worker_headers(creds),
        )
        assert resp.status_code in (200, 204)
        # Also exercise a path that logs structured fields (task.create).
        env.client.post(
            "/v1/tasks",
            json={"client_request_id": "11111111-1111-1111-1111-111111111111",
                  "task_type": "assistant.query", "instruction": "hi"},
            headers=Env.dev_headers(creds),
        )
    finally:
        root.removeHandler(handler)

    output = buf.getvalue()
    assert token not in output
    assert creds["access_token"] not in output
