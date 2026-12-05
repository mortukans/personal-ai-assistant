"""Phase 5 — approvals, voice and chat (BUILD_SPEC §13).

Intent step (/v1/assistant/turns), inline assistant.query, conversations list,
Anthropic adapter fixes, TaskDetail.last_approval, rejection → running, the
runtime backstop vs awaiting_approval, and the event-type allowlist.
"""

from __future__ import annotations

import asyncio
import json
import sys
import types
from datetime import timedelta
from pathlib import Path

from sqlmodel import select

from app.assistant import intent
from app.config import get_settings
from app.db import AssistantTurn, Message, Task, TaskEvent
from app.ids import action_hash, iso
from app.ids import now as utcnow
from app.providers.base import ChatMessage, ChatReply
from app.providers.chat import AnthropicChatModel, MockChatModel, mock_intent
from app.routers import conversations as conversations_router
from app.tasks import scheduler
from app.tasks import state_machine as sm

from .conftest import Env, new_uuid

# --- helpers ----------------------------------------------------------------


def _project(env: Env, creds: dict, name: str = "Demo repo", key: str = "demo") -> dict:
    resp = env.client.post(
        "/v1/projects",
        json={"display_name": name, "worker_id": creds["worker_id"], "path_key": key},
        headers=Env.dev_headers(creds),
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _turn(env: Env, creds: dict, text: str, **extra) -> dict:
    body = {"client_request_id": new_uuid(), "text": text, "source": "watch"} | extra
    resp = env.client.post("/v1/assistant/turns", json=body, headers=Env.dev_headers(creds))
    assert resp.status_code == 200, resp.text
    return resp.json()


def _events(env: Env, creds: dict, tid: str) -> list[str]:
    rows = env.client.get(f"/v1/tasks/{tid}/events", headers=Env.dev_headers(creds)).json()
    return [e["type"] for e in rows]


def _state(env: Env, creds: dict, tid: str) -> str:
    return env.client.get(f"/v1/tasks/{tid}", headers=Env.dev_headers(creds)).json()["state"]


def _awaiting(env: Env, creds: dict, summary: str = "git push origin ai/task-x-a1") -> str:
    """A coding task driven to awaiting_approval by the worker's §13 event."""
    body = {
        "client_request_id": new_uuid(),
        "task_type": "coding.request",
        "instruction": "commit and push the fix",
        "requested_capabilities": ["read_repo", "edit_branch", "git_commit", "git_push"],
    }
    tid = env.client.post("/v1/tasks", json=body, headers=Env.dev_headers(creds)).json()["id"]
    env.client.get(
        f"/v1/workers/next-task?worker_id={creds['worker_id']}&wait=0",
        headers=Env.worker_headers(creds),
    )
    env.client.post(
        f"/v1/tasks/{tid}/events", json={"type": "task.started", "payload": {}},
        headers=Env.worker_headers(creds),
    )
    resp = env.client.post(
        f"/v1/tasks/{tid}/events",
        json={"type": "task.awaiting_approval", "payload": {
            "capability": "git_push", "action_summary": summary, "risk_level": "git_write",
            "branch": "ai/task-x-a1", "commit": "abc123",
        }},
        headers=Env.worker_headers(creds),
    )
    assert resp.status_code == 201, resp.text
    return tid


# --- intent step: /v1/assistant/turns ----------------------------------------


def test_turn_answer_outcome_stores_messages_and_is_idempotent(env: Env):
    creds = env.bootstrap()
    _project(env, creds)
    crid = new_uuid()
    body = {"client_request_id": crid, "text": "what is 2+2", "source": "watch"}
    first = env.client.post("/v1/assistant/turns", json=body, headers=Env.dev_headers(creds))
    assert first.status_code == 200, first.text
    turn = first.json()
    assert turn["answer_text"] == "[mock] what is 2+2"
    assert turn["proposed_task"] is None
    assert turn["provider"] == "mock"
    assert turn["model"] == get_settings().chat_model
    assert turn["turn_id"] and turn["conversation_id"]

    # The user text and the answer are both stored in the (new) conversation.
    history = env.client.get(
        f"/v1/conversations/{turn['conversation_id']}/messages", headers=Env.dev_headers(creds)
    ).json()
    assert [(m["role"], m["content"]) for m in history] == [
        ("user", "what is 2+2"), ("assistant", "[mock] what is 2+2"),
    ]

    # Idempotent: the same client_request_id returns the SAME turn, stores nothing new.
    again = env.client.post("/v1/assistant/turns", json=body, headers=Env.dev_headers(creds))
    assert again.status_code == 200
    assert again.json() == turn
    with env.session() as s:
        assert len(s.exec(select(AssistantTurn)).all()) == 1
        assert len(s.exec(select(Message)).all()) == 2
        assert s.exec(select(Task)).all() == []  # the intent step never creates a task


def test_turn_task_outcome_proposes_but_never_creates(env: Env):
    creds = env.bootstrap()
    project = _project(env, creds, name="Demo repo")
    turn = _turn(env, creds, "run tests on demo repo", source="phone")
    assert turn["answer_text"] is None
    proposed = turn["proposed_task"]
    assert proposed == {
        "task_type": "coding.request",
        "project_id": project["id"],
        "project_name": "Demo repo",
        "instruction": "run tests on demo repo",
        "requested_capabilities": ["read_repo", "edit_branch", "run_tests"],
        "max_runtime_seconds": 1800,
        "requires_review": True,
        "reason": proposed["reason"],
    }
    assert proposed["reason"]
    # No task exists; only the user's text is in the conversation (no confirmation yet).
    assert env.client.get("/v1/tasks", headers=Env.dev_headers(creds)).json() == []
    history = env.client.get(
        f"/v1/conversations/{turn['conversation_id']}/messages", headers=Env.dev_headers(creds)
    ).json()
    assert [m["role"] for m in history] == ["user"]

    # Case-insensitive name match; build verb adds run_build.
    turn2 = _turn(env, creds, "Build DEMO REPO please")
    assert turn2["proposed_task"]["requested_capabilities"] == [
        "read_repo", "edit_branch", "run_tests", "run_build",
    ]
    # A work verb without a project name, or a project name without a verb: answer.
    assert _turn(env, creds, "fix the build")["proposed_task"] is None
    assert _turn(env, creds, "tell me about demo repo")["proposed_task"] is None


def test_turn_conversation_scoping(env: Env):
    creds = env.bootstrap()
    other = env.make_user("other")
    conv = env.client.post("/v1/conversations", headers=Env.dev_headers(creds)).json()
    # Own conversation: reused, and listed with last_message_at.
    turn = _turn(env, creds, "hello", conversation_id=conv["id"])
    assert turn["conversation_id"] == conv["id"]
    # Someone else's conversation: 403; unknown: 404.
    body = {"client_request_id": new_uuid(), "text": "hi", "source": "phone",
            "conversation_id": conv["id"]}
    assert env.client.post(
        "/v1/assistant/turns", json=body, headers=Env.dev_headers(other)
    ).status_code == 403
    body["conversation_id"] = new_uuid()
    assert env.client.post(
        "/v1/assistant/turns", json=body, headers=Env.dev_headers(creds)
    ).status_code == 404
    # Validation: source is an enum, text is required.
    assert env.client.post(
        "/v1/assistant/turns", json={"client_request_id": new_uuid(), "text": "x", "source": "tv"},
        headers=Env.dev_headers(creds),
    ).status_code == 422


def test_intent_parsing_is_defensive():
    projects = [intent.ProjectRef(id="p1", name="Demo repo")]

    def decide(text: str) -> intent.IntentDecision:
        return intent.decide_from_reply(
            ChatReply(text=text, model="m", provider="anthropic"), "run tests on demo repo",
            projects,
        )

    # Code fences and prose around the JSON are fine.
    fenced = 'Sure!\n```json\n{"kind": "task", "task": {"project": "demo REPO", ' \
             '"instruction": "run the tests", "capabilities": ["run_tests", "git_push"]}}\n```'
    d = decide(fenced)
    assert d.task is not None and d.answer is None
    assert d.task.project_id == "p1" and d.task.instruction == "run the tests"
    assert d.task.capabilities == ["read_repo", "run_tests"]  # git_push is never proposable

    # Unparseable → raw text as the answer, never a task.
    d = decide("I think you should run the tests {not json")
    assert d.task is None and d.answer == "I think you should run the tests {not json"

    # A task for a project the owner does not have is refused.
    d = decide('{"kind": "task", "task": {"project": "Other", "instruction": "x"}}')
    assert d.task is None and "not one of your projects" in d.answer

    # kind=answer with the answer field; empty answer falls back to the raw text.
    d = decide('{"kind": "answer", "answer": "four"}')
    assert d.answer == "four" and d.task is None
    d = decide('{"kind": "answer", "answer": ""}')
    assert d.answer == '{"kind": "answer", "answer": ""}'

    # The prompt carries the projects as JSON the mock can read back.
    msgs = intent.build_messages("hi", projects)
    assert msgs[0].role == "system" and intent.INTENT_PROMPT_MARKER in msgs[0].content
    assert '[{"name": "Demo repo", "id": "p1"}]' in msgs[0].content


def test_mock_intent_heuristic_is_deterministic():
    projects = [{"name": "Demo", "id": "p1"}, {"name": "Demo api", "id": "p2"}]
    assert mock_intent("what is 2+2", projects)["kind"] == "answer"
    assert mock_intent("what is 2+2", projects)["answer"] == "[mock] what is 2+2"
    t = mock_intent("fix the login bug in demo api", projects)
    assert t["kind"] == "task" and t["task"]["project"] == "Demo api"  # longest name wins
    assert t["task"]["capabilities"] == ["read_repo", "edit_branch", "run_tests"]
    assert mock_intent("build demo", projects)["task"]["capabilities"][-1] == "run_build"
    assert mock_intent("demo", projects)["kind"] == "answer"  # no verb
    assert mock_intent("fix it", projects)["kind"] == "answer"  # no project
    assert mock_intent("Run tests on DEMO", []) == {
        "kind": "answer", "answer": "[mock] Run tests on DEMO", "task": None,
    }


# --- assistant.query answered inline ------------------------------------------


def test_assistant_query_is_answered_inline_and_never_queued(env: Env):
    creds = env.bootstrap()
    crid = new_uuid()
    body = {"client_request_id": crid, "task_type": "assistant.query", "instruction": "what time"}
    resp = env.client.post("/v1/tasks", json=body, headers=Env.dev_headers(creds))
    assert resp.status_code == 201, resp.text
    tid = resp.json()["id"]
    assert resp.json()["state"] == "completed"

    detail = env.client.get(f"/v1/tasks/{tid}", headers=Env.dev_headers(creds)).json()
    result = detail["result"]
    assert result["status"] == "completed"
    assert result["summary"].startswith("[mock:")
    assert result["files_changed"] == [] and result["test_results"] == []
    assert result["review_required"] is False and result["artifacts"] == []
    types = _events(env, creds, tid)
    assert types == ["task.created", "task.validated", "task.answered", "task.completed"]
    assert "task.queued" not in types and "task.claimed" not in types

    # Never claimable by a worker; the idempotent replay returns the same task.
    nxt = env.client.get(
        f"/v1/workers/next-task?worker_id={creds['worker_id']}&wait=0",
        headers=Env.worker_headers(creds),
    )
    assert nxt.status_code == 204
    again = env.client.post("/v1/tasks", json=body, headers=Env.dev_headers(creds))
    assert again.status_code == 200 and again.json()["id"] == tid


def test_queued_candidates_filter_coding_request_only(env: Env):
    """Defence in depth: even a queued assistant.query row is never claimable."""
    creds = env.bootstrap()
    with env.session() as s:
        task = Task(
            id="forced-query", owner_id=creds["user_id"], type="assistant.query",
            instruction="x", requested_capabilities="[]", granted_capabilities="[]",
            state=sm.QUEUED, idempotency_key=new_uuid(), created_at=iso(), updated_at=iso(),
        )
        s.add(task)
        s.commit()
    nxt = env.client.get(
        f"/v1/workers/next-task?worker_id={creds['worker_id']}&wait=0",
        headers=Env.worker_headers(creds),
    )
    assert nxt.status_code == 204


def test_assistant_query_provider_failure_finalizes_failed(env: Env, monkeypatch):
    class Broken:
        name = "broken"

        async def complete(self, messages, *, model):
            raise RuntimeError("no key")

    from app import assistant as assistant_pkg

    monkeypatch.setattr(assistant_pkg, "get_chat_model", lambda: Broken())
    resp = env.client.post(
        "/v1/tasks",
        json={"client_request_id": new_uuid(), "task_type": "assistant.query", "instruction": "q"},
        headers=Env.dev_headers(env.bootstrap()),
    )
    assert resp.status_code == 201 and resp.json()["state"] == "failed"


# --- conversations --------------------------------------------------------------


def test_list_conversations_newest_first(env: Env):
    creds = env.bootstrap()
    other = env.make_user("other")
    older = env.client.post("/v1/conversations", headers=Env.dev_headers(creds)).json()
    newer = env.client.post("/v1/conversations", headers=Env.dev_headers(creds)).json()
    env.client.post("/v1/conversations", headers=Env.dev_headers(other))
    # A message in the older conversation makes it the most recent.
    env.client.post(
        f"/v1/conversations/{older['id']}/messages", json={"content": "hi"},
        headers=Env.dev_headers(creds),
    )
    rows = env.client.get("/v1/conversations", headers=Env.dev_headers(creds)).json()
    assert [r["id"] for r in rows] == [older["id"], newer["id"]]
    assert rows[0]["last_message_at"] is not None and rows[1]["last_message_at"] is None
    assert set(rows[0]) == {"id", "created_at", "last_message_at"}


def test_post_message_does_not_duplicate_the_user_turn(env: Env, monkeypatch):
    seen: list[list[ChatMessage]] = []

    class Recording(MockChatModel):
        async def complete(self, messages, *, model):
            seen.append(list(messages))
            return await super().complete(messages, model=model)

    monkeypatch.setattr(conversations_router, "get_chat_model", lambda: Recording())
    creds = env.bootstrap()
    conv = env.client.post("/v1/conversations", headers=Env.dev_headers(creds)).json()
    for text in ("first", "second"):
        env.client.post(
            f"/v1/conversations/{conv['id']}/messages", json={"content": text},
            headers=Env.dev_headers(creds),
        )
    assert [(m.role, m.content) for m in seen[0]] == [("user", "first")]
    assert [(m.role, m.content) for m in seen[1]] == [
        ("user", "first"), ("assistant", seen[1][1].content), ("user", "second"),
    ]


# --- Anthropic adapter ------------------------------------------------------------


def test_anthropic_request_omits_system_and_uses_chat_max_tokens(settings_env):
    settings_env(CHAT_MAX_TOKENS="77")
    req = AnthropicChatModel.build_request(
        [ChatMessage(role="user", content="hi")], model="m",
        max_tokens=get_settings().chat_max_tokens,
    )
    assert req == {"model": "m", "max_tokens": 77, "messages": [{"role": "user", "content": "hi"}]}
    with_system = AnthropicChatModel.build_request(
        [ChatMessage(role="system", content="be brief"), ChatMessage(role="user", content="hi")],
        model="m", max_tokens=10,
    )
    assert with_system["system"] == "be brief"


def test_anthropic_complete_sends_the_fixed_request(monkeypatch, settings_env):
    settings_env(ANTHROPIC_API_KEY="k-test", CHAT_MAX_TOKENS="55")
    calls: list[dict] = []

    class _Messages:
        async def create(self, **kwargs):
            calls.append(kwargs)
            return types.SimpleNamespace(content=[types.SimpleNamespace(type="text", text="ok")])

    class _Client:
        def __init__(self, api_key):
            self.messages = _Messages()

    monkeypatch.setitem(sys.modules, "anthropic", types.SimpleNamespace(AsyncAnthropic=_Client))
    from app.config import get_secret_store

    reply = asyncio.run(AnthropicChatModel(get_secret_store()).complete(
        [ChatMessage(role="user", content="hi")], model="claude-x"
    ))
    assert reply.text == "ok" and reply.provider == "anthropic"
    assert calls == [{"model": "claude-x", "max_tokens": 55,
                      "messages": [{"role": "user", "content": "hi"}]}]
    assert "system" not in calls[0]


# --- approval loop (backend side) ---------------------------------------------------


def test_last_approval_and_rejection_returns_task_to_running(env: Env):
    creds = env.bootstrap()
    tid = _awaiting(env, creds)
    detail = env.client.get(f"/v1/tasks/{tid}", headers=Env.dev_headers(creds)).json()
    assert detail["state"] == "awaiting_approval"
    la = detail["last_approval"]
    assert la == detail["pending_approval"]
    assert la["action_summary"] == "git push origin ai/task-x-a1"
    assert la["action_hash"] == action_hash(f"{tid}|git push origin ai/task-x-a1")
    assert la["decision"] is None and la["decided_by"] is None

    resp = env.client.post(
        f"/v1/approvals/{la['id']}/decision",
        json={"decision": "rejected", "nonce": la["nonce"]},
        headers=Env.dev_headers(creds),
    )
    assert resp.status_code == 200
    assert resp.json()["decided_by"] == creds["device_id"]

    detail = env.client.get(f"/v1/tasks/{tid}", headers=Env.dev_headers(creds)).json()
    assert detail["state"] == "running"  # not failed: the commit is valid work
    assert detail["pending_approval"] is None  # decided ones vanish from pending...
    assert detail["last_approval"]["decision"] == "rejected"  # ...but stay visible here
    assert detail["last_approval"]["decided_at"] and detail["last_approval"]["decided_by"]
    rows = env.client.get(f"/v1/tasks/{tid}/events", headers=Env.dev_headers(creds)).json()
    assert rows[-1]["type"] == "task.approval.decided"
    assert rows[-1]["payload"] == {"decision": "rejected"}

    # The worker can now finalize normally (the push was skipped).
    body = {"task_id": tid, "status": "completed", "summary": "done", "commit_created": True,
            "pushed": False, "error": "push rejected by user"}
    fin = env.client.post(f"/v1/tasks/{tid}/result", json=body, headers=Env.worker_headers(creds))
    assert fin.status_code == 200 and fin.json()["state"] == "completed"
    # Worker-visible: the worker token can read the detail with last_approval too.
    seen = env.client.get(f"/v1/tasks/{tid}", headers=Env.worker_headers(creds)).json()
    assert seen["last_approval"]["decision"] == "rejected"


def test_approval_from_awaiting_only_and_approved_returns_to_running(env: Env):
    creds = env.bootstrap()
    tid = _awaiting(env, creds)
    la = env.client.get(f"/v1/tasks/{tid}", headers=Env.dev_headers(creds)).json()["last_approval"]
    resp = env.client.post(
        f"/v1/approvals/{la['id']}/decision",
        json={"decision": "approved", "nonce": la["nonce"]},
        headers=Env.dev_headers(creds),
    )
    assert resp.status_code == 200
    detail = env.client.get(f"/v1/tasks/{tid}", headers=Env.dev_headers(creds)).json()
    assert detail["state"] == "running"
    assert detail["last_approval"]["decision"] == "approved"
    with env.session() as s:
        assert s.get(Task, tid).resumed_at is not None

    # A second approval decided while the task is NOT awaiting: event only, state kept.
    env.client.post(
        f"/v1/tasks/{tid}/events",
        json={"type": "task.awaiting_approval", "payload": {
            "capability": "git_push", "action_summary": "git push origin ai/task-x-a1",
            "risk_level": "git_write"}},
        headers=Env.worker_headers(creds),
    )
    second = env.client.get(f"/v1/tasks/{tid}", headers=Env.dev_headers(creds)).json()
    assert second["state"] == "awaiting_approval" and second["last_approval"]["id"] != la["id"]
    env.client.post(
        f"/v1/tasks/{tid}/events", json={"type": "task.started", "payload": {}},
        headers=Env.worker_headers(creds),
    )  # back to running before the decision lands
    assert _state(env, creds, tid) == "running"
    la2 = second["last_approval"]
    resp = env.client.post(
        f"/v1/approvals/{la2['id']}/decision",
        json={"decision": "rejected", "nonce": la2["nonce"]},
        headers=Env.dev_headers(creds),
    )
    assert resp.status_code == 200
    detail = env.client.get(f"/v1/tasks/{tid}", headers=Env.dev_headers(creds)).json()
    assert detail["state"] == "running"
    assert _events(env, creds, tid)[-1] == "task.approval.decided"


def test_overrun_backstop_skips_awaiting_approval_and_measures_from_resume(env: Env):
    creds = env.bootstrap()
    tid = _awaiting(env, creds)
    long_ago = iso(utcnow() - timedelta(seconds=1800 + 120 + 60))
    with env.session() as s:
        t = s.get(Task, tid)
        t.claimed_at = long_ago
        s.add(t)
        s.commit()
    assert scheduler.run_tick(get_settings())["expired_runtime"] == []
    assert _state(env, creds, tid) == "awaiting_approval"

    # Approve: the task returns to running measured from resumed_at, not claimed_at.
    la = env.client.get(f"/v1/tasks/{tid}", headers=Env.dev_headers(creds)).json()["last_approval"]
    env.client.post(
        f"/v1/approvals/{la['id']}/decision",
        json={"decision": "approved", "nonce": la["nonce"]}, headers=Env.dev_headers(creds),
    )
    assert scheduler.run_tick(get_settings())["expired_runtime"] == []
    with env.session() as s:
        t = s.get(Task, tid)
        t.resumed_at = long_ago
        s.add(t)
        s.commit()
    assert scheduler.run_tick(get_settings())["expired_runtime"] == [tid]


def test_state_machine_phase5_edges_and_event_allowlist():
    assert sm.can_transition(sm.RUNNING, sm.AWAITING_APPROVAL)
    assert sm.can_transition(sm.AWAITING_APPROVAL, sm.RUNNING)
    assert sm.can_transition(sm.VALIDATED, sm.COMPLETED)  # inline answer path
    assert not sm.can_transition(sm.QUEUED, sm.COMPLETED)
    assert "task.answered" in sm.EVENT_TYPES
    assert "task.answered" not in sm.EVENT_STATE  # never drives a state by itself
    envelope_path = (
        Path(__file__).resolve().parents[3] / "contracts" / "events" / "event-envelope.schema.json"
    )
    envelope = json.loads(envelope_path.read_text(encoding="utf-8"))
    assert set(envelope["properties"]["type"]["enum"]) == set(sm.EVENT_TYPES)


def test_migration_adds_phase5_columns(tmp_path):
    from sqlalchemy import create_engine, text

    from app.db import init_db

    engine = create_engine(f"sqlite:///{(tmp_path / 'old.db').as_posix()}")
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE tasks (id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, project_id TEXT, "
            "worker_id TEXT, type TEXT NOT NULL, instruction TEXT, requested_capabilities TEXT, "
            "granted_capabilities TEXT, state TEXT NOT NULL, idempotency_key TEXT NOT NULL, "
            "max_runtime_seconds INTEGER, requires_review INTEGER, created_at TEXT NOT NULL, "
            "updated_at TEXT NOT NULL, next_seq INTEGER NOT NULL DEFAULT 0, claimed_at TEXT)"
        ))
        conn.execute(text(
            "CREATE TABLE approvals (id TEXT PRIMARY KEY, task_id TEXT NOT NULL, "
            "action_summary TEXT NOT NULL, action_hash TEXT NOT NULL, risk_level TEXT NOT NULL, "
            "expires_at TEXT NOT NULL, nonce TEXT NOT NULL, decision TEXT, decided_at TEXT, "
            "decided_by TEXT)"
        ))
    init_db(engine)
    with engine.begin() as conn:
        tcols = {r[1] for r in conn.exec_driver_sql("PRAGMA table_info(tasks)")}
        acols = {r[1] for r in conn.exec_driver_sql("PRAGMA table_info(approvals)")}
        tables = {r[0] for r in conn.exec_driver_sql(
            "SELECT name FROM sqlite_master WHERE type='table'")}
    assert "resumed_at" in tcols and "created_at" in acols and "assistant_turns" in tables


def test_task_events_for_answer_carry_provider(env: Env):
    creds = env.bootstrap()
    tid = env.client.post(
        "/v1/tasks",
        json={"client_request_id": new_uuid(), "task_type": "assistant.query", "instruction": "q"},
        headers=Env.dev_headers(creds),
    ).json()["id"]
    with env.session() as s:
        ev = s.exec(
            select(TaskEvent).where(TaskEvent.task_id == tid, TaskEvent.kind == "task.answered")
        ).one()
    assert json.loads(ev.payload_ref) == {"provider": "mock", "model": get_settings().chat_model}
