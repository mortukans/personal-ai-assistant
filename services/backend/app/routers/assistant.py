"""``POST /v1/assistant/turns`` — the intent step (BUILD_SPEC §13).

Never creates a task. Returns either an answer or a *proposed* task that the
client turns into ``POST /v1/tasks`` only after the human confirms. Idempotent
on ``(owner, client_request_id)``: a repeat returns the stored turn verbatim.
"""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from ..assistant import ProjectRef, classify
from ..audit import record_audit
from ..config import Settings, get_settings
from ..db import AssistantTurn as AssistantTurnRow
from ..db import Conversation, Message, Project, get_session
from ..ids import iso, new_id
from ..logging_config import client_request_id_var, get_logger, log_event
from ..providers import get_chat_model
from ..schemas import AssistantTurn, AssistantTurnRequest, ProposedTask
from ..security import DeviceContext, require_device
from .conversations import _owned_conversation

router = APIRouter(tags=["assistant"])
log = get_logger("assistant")


def _stored_turn(session: Session, user_id: str, client_request_id: str) -> AssistantTurn | None:
    row = session.exec(
        select(AssistantTurnRow).where(
            AssistantTurnRow.user_id == user_id,
            AssistantTurnRow.client_request_id == client_request_id,
        )
    ).first()
    return AssistantTurn.model_validate(json.loads(row.body)) if row else None


def _conversation(session: Session, body: AssistantTurnRequest, user_id: str) -> Conversation:
    if body.conversation_id:
        return _owned_conversation(session, body.conversation_id, user_id)  # 404 / 403
    conv = Conversation(id=new_id(), user_id=user_id, created_at=iso(), retention_policy="default")
    session.add(conv)
    return conv


@router.post("/v1/assistant/turns", response_model=AssistantTurn, status_code=200)
async def create_turn(
    body: AssistantTurnRequest,
    ctx: DeviceContext = Depends(require_device),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> AssistantTurn:
    client_request_id_var.set(body.client_request_id)
    existing = _stored_turn(session, ctx.user.id, body.client_request_id)
    if existing is not None:
        return existing

    conv = _conversation(session, body, ctx.user.id)
    projects = [
        ProjectRef(id=p.id, name=p.display_name)
        for p in session.exec(select(Project).where(Project.owner_id == ctx.user.id)).all()
    ]
    session.add(Message(
        id=new_id(), conversation_id=conv.id, role="user", content=body.text,
        created_at=iso(), provider=None,
        meta=json.dumps({"source": body.source, "locale": body.locale}),
    ))

    decision = await classify(get_chat_model(), body.text, projects, model=settings.chat_model)

    turn_id = new_id()
    proposed = None
    if decision.task is not None:
        proposed = ProposedTask(
            project_id=decision.task.project_id,
            project_name=decision.task.project_name,
            instruction=decision.task.instruction,
            requested_capabilities=decision.task.capabilities,
            reason=decision.task.reason,
        )
    else:
        # Answers are part of the conversation; a proposal is not a message (the
        # human has not confirmed anything yet).
        session.add(Message(
            id=new_id(), conversation_id=conv.id, role="assistant", content=decision.answer,
            created_at=iso(), provider=decision.provider, meta=json.dumps({"turn_id": turn_id}),
        ))
    conv.last_message_at = iso()
    session.add(conv)

    turn = AssistantTurn(
        turn_id=turn_id, conversation_id=conv.id, answer_text=decision.answer,
        proposed_task=proposed, provider=decision.provider, model=decision.model,
    )
    session.add(AssistantTurnRow(
        id=turn_id, user_id=ctx.user.id, client_request_id=body.client_request_id,
        conversation_id=conv.id, body=turn.model_dump_json(), created_at=iso(),
    ))
    record_audit(
        session, action="assistant.turn", outcome="ok", actor_id=ctx.device.id,
        resource_id=turn_id,
        detail={"source": body.source, "kind": "task" if proposed else "answer",
                "project_id": proposed.project_id if proposed else None},
    )
    try:
        session.commit()
    except IntegrityError:
        # Concurrent repeat of the same client_request_id: return the winner.
        session.rollback()
        stored = _stored_turn(session, ctx.user.id, body.client_request_id)
        if stored is not None:
            return stored
        raise
    log_event(log, 20, "assistant.turn", turn_id=turn_id, source=body.source,
              kind="task" if proposed else "answer")
    return turn

