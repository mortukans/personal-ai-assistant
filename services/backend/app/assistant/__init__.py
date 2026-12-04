"""Assistant: the intent step and inline answers (BUILD_SPEC §13)."""

from __future__ import annotations

from sqlmodel import Session

from ..config import Settings
from ..db import Task
from ..logging_config import get_logger
from ..providers import ChatMessage, get_chat_model
from ..tasks import service
from .intent import IntentDecision, ProjectRef, classify

log = get_logger("assistant")


async def answer_query(session: Session, task: Task, settings: Settings) -> dict:
    """Answer an ``assistant.query`` task inline and finalize it (§13).

    The chat provider answers the instruction as a plain question; the task is
    completed with the fixed result shape and a ``task.answered`` event. A
    provider failure finalizes the task ``failed`` so it is never left dangling.
    """
    chat = get_chat_model()
    model = settings.chat_model
    try:
        reply = await chat.complete(
            [ChatMessage(role="user", content=task.instruction or "")], model=model
        )
    except Exception as exc:  # noqa: BLE001 - truthfully fail the task
        log.warning("assistant.query %s: chat provider failed: %s", task.id, exc)
        return service.finalize_answer(
            session, task, answer=None, provider=chat.name, model=model,
            error=f"chat provider failed: {exc}",
        )
    return service.finalize_answer(
        session, task, answer=reply.text, provider=reply.provider, model=reply.model
    )


__all__ = ["IntentDecision", "ProjectRef", "answer_query", "classify"]
