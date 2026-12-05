"""Conversations and messages. User messages get a (mock-by-default) assistant
reply from the chat provider."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlmodel import Session, select

from ..config import get_settings
from ..db import Conversation, Message, get_session
from ..errors import forbidden, not_found
from ..ids import iso, new_id
from ..providers import ChatMessage, get_chat_model
from ..schemas import ConversationOut, MessageCreate, MessageOut
from ..security import DeviceContext, require_device

router = APIRouter(tags=["conversations"])


def _owned_conversation(session: Session, conv_id: str, user_id: str) -> Conversation:
    conv = session.get(Conversation, conv_id)
    if conv is None:
        raise not_found("Conversation not found")
    if conv.user_id != user_id:
        raise forbidden("You do not own this conversation")
    return conv


@router.post("/v1/conversations", response_model=ConversationOut, status_code=201)
def create_conversation(
    ctx: DeviceContext = Depends(require_device),
    session: Session = Depends(get_session),
) -> ConversationOut:
    conv = Conversation(
        id=new_id(), user_id=ctx.user.id, created_at=iso(), retention_policy="default"
    )
    session.add(conv)
    session.commit()
    return ConversationOut(id=conv.id, created_at=conv.created_at, last_message_at=None)


@router.get("/v1/conversations", response_model=list[ConversationOut])
def list_conversations(
    ctx: DeviceContext = Depends(require_device),
    session: Session = Depends(get_session),
) -> list[ConversationOut]:
    """The owner's conversations, newest first (by last message, else creation)."""
    rows = session.exec(select(Conversation).where(Conversation.user_id == ctx.user.id)).all()
    rows = sorted(rows, key=lambda c: (c.last_message_at or c.created_at, c.id), reverse=True)
    return [
        ConversationOut(id=c.id, created_at=c.created_at, last_message_at=c.last_message_at)
        for c in rows
    ]


@router.get("/v1/conversations/{id}/messages", response_model=list[MessageOut])
def list_messages(
    id: str,
    ctx: DeviceContext = Depends(require_device),
    session: Session = Depends(get_session),
) -> list[MessageOut]:
    _owned_conversation(session, id, ctx.user.id)
    rows = session.exec(
        select(Message).where(Message.conversation_id == id).order_by(Message.created_at)
    ).all()
    return [
        MessageOut(
            id=m.id, conversation_id=m.conversation_id, role=m.role,
            content=m.content or "", created_at=m.created_at, provider=m.provider,
        )
        for m in rows
    ]


@router.post("/v1/conversations/{id}/messages", response_model=MessageOut, status_code=201)
async def post_message(
    id: str,
    body: MessageCreate,
    ctx: DeviceContext = Depends(require_device),
    session: Session = Depends(get_session),
) -> MessageOut:
    conv = _owned_conversation(session, id, ctx.user.id)
    user_msg = Message(
        id=new_id(), conversation_id=conv.id, role="user",
        content=body.content, created_at=iso(), provider=None,
    )
    session.add(user_msg)
    session.flush()

    # Generate an assistant reply (mock provider by default, fully offline). The
    # turns come from the stored history only: the flushed user message is already
    # the last one, so it is never sent twice (BUILD_SPEC §13).
    chat = get_chat_model()
    history = session.exec(
        select(Message).where(Message.conversation_id == id).order_by(Message.created_at)
    ).all()
    turns = [ChatMessage(role=m.role, content=m.content or "") for m in history]
    reply = await chat.complete(turns, model=get_settings().chat_model)
    assistant_msg = Message(
        id=new_id(), conversation_id=conv.id, role="assistant",
        content=reply.text, created_at=iso(), provider=reply.provider,
    )
    session.add(assistant_msg)
    conv.last_message_at = iso()
    session.add(conv)
    session.commit()
    return MessageOut(
        id=assistant_msg.id, conversation_id=conv.id, role="assistant",
        content=assistant_msg.content or "", created_at=assistant_msg.created_at,
        provider=assistant_msg.provider,
    )
