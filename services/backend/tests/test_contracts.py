"""contracts/ stays valid and in step with the backend.

* ``openapi.yaml`` passes ``openapi-spec-validator`` (OpenAPI 3.1, no ``nullable``).
* Every fixture validates against its JSON schema with ``jsonschema``.
* The contract's enums and bounds equal the backend's.

Both validators are dev extras; the tests skip (not fail) when they are absent
so the core suite stays runnable with the bare ``dev`` install.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app import schemas
from app.routers.audio import AUDIO_CONTENT_TYPES
from app.tasks import state_machine as sm

yaml = pytest.importorskip("yaml")

CONTRACTS = Path(__file__).resolve().parents[3] / "contracts"


def _load_yaml() -> dict:
    return yaml.safe_load((CONTRACTS / "openapi.yaml").read_text(encoding="utf-8"))


def _load_json(rel: str) -> dict | list:
    return json.loads((CONTRACTS / rel).read_text(encoding="utf-8"))


def test_openapi_is_valid_3_1():
    osv = pytest.importorskip("openapi_spec_validator")
    spec = _load_yaml()
    assert spec["openapi"].startswith("3.1")
    osv.validate(spec)  # raises on any error
    assert "nullable" not in (CONTRACTS / "openapi.yaml").read_text(encoding="utf-8")


@pytest.mark.parametrize("fixture, schema", [
    ("fixtures/task-create.example.json", "schemas/task-request.schema.json"),
    ("fixtures/coding-result.example.json", "schemas/coding-result.schema.json"),
    ("fixtures/assistant-turn-answer.json", "schemas/assistant-turn.schema.json"),
    ("fixtures/assistant-turn-task.json", "schemas/assistant-turn.schema.json"),
])
def test_fixture_validates_against_schema(fixture: str, schema: str):
    jsonschema = pytest.importorskip("jsonschema")
    jsonschema.Draft202012Validator.check_schema(_load_json(schema))
    jsonschema.validate(_load_json(fixture), _load_json(schema))


def test_event_stream_fixture_validates_against_envelope():
    jsonschema = pytest.importorskip("jsonschema")
    envelope = _load_json("events/event-envelope.schema.json")
    for ev in _load_json("fixtures/event-stream.example.json"):
        jsonschema.validate(ev, envelope)


def test_contract_enums_and_bounds_match_backend():
    spec = _load_yaml()
    comp = spec["components"]["schemas"]
    assert set(comp["EventType"]["enum"]) == set(sm.EVENT_TYPES)
    assert comp["EventCreate"]["properties"]["type"] == {"$ref": "#/components/schemas/EventType"}
    tc = comp["TaskCreate"]["properties"]
    assert tc["instruction"]["maxLength"] == schemas.INSTRUCTION_MAX_CHARS
    assert tc["client_request_id"]["maxLength"] == schemas.CLIENT_REQUEST_ID_MAX_CHARS
    assert tc["max_runtime_seconds"]["minimum"] == schemas.MAX_RUNTIME_MIN_SECONDS
    assert tc["max_runtime_seconds"]["maximum"] == schemas.MAX_RUNTIME_MAX_SECONDS
    req = _load_json("schemas/task-request.schema.json")["properties"]
    assert req["instruction"]["maxLength"] == schemas.INSTRUCTION_MAX_CHARS
    assert req["max_runtime_seconds"]["minimum"] == schemas.MAX_RUNTIME_MIN_SECONDS
    assert req["max_runtime_seconds"]["maximum"] == schemas.MAX_RUNTIME_MAX_SECONDS
    # Routes added in Phase 6 are in the contract.
    paths = spec["paths"]
    for route, method in [
        ("/v1/workers/{worker_id}", "delete"),
        ("/v1/workers/{worker_id}/pause", "post"),
        ("/v1/workers/{worker_id}/resume", "post"),
        ("/v1/workers/{worker_id}/token/rotate", "post"),
        ("/v1/devices/{device_id}/push-token", "put"),
        ("/v1/devices/{device_id}/push-token", "delete"),
        ("/v1/me/export", "get"),
        ("/v1/me", "delete"),
    ]:
        assert method in paths[route], (route, method)
    assert "paused" in comp["Worker"]["properties"]
    assert "public_key_fingerprint" in comp["Device"]["properties"]
    speech = paths["/v1/audio/speech"]["post"]["responses"]["200"]["content"]
    assert {"audio/wav", "audio/mpeg"} <= set(speech)
    # The transcription allowlist is documented verbatim.
    desc = paths["/v1/audio/transcriptions"]["post"]["description"]
    for ct in AUDIO_CONTENT_TYPES:
        assert ct in desc, ct
