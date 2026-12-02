"""Integrations: OAuth connect/revoke. Phase-3 scaffold (marked stubs)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Response
from sqlmodel import Session

from ..db import Integration, get_session
from ..ids import iso, opaque_token
from ..schemas import IntegrationConnectOut
from ..security import DeviceContext, require_device

router = APIRouter(tags=["integrations"])


@router.post("/v1/integrations/{provider}/connect", response_model=IntegrationConnectOut)
def connect(
    provider: str,
    ctx: DeviceContext = Depends(require_device),
    session: Session = Depends(get_session),
) -> IntegrationConnectOut:
    """# STUB: phase-3 OAuth start. Returns a placeholder authorize URL + state.
    # To make real: register the OAuth client, implement the callback, and store
    # the encrypted token ref (never plaintext) in `integrations.token_ref`.
    """
    state = opaque_token(16)
    return IntegrationConnectOut(
        authorize_url=f"https://example.invalid/oauth/{provider}/authorize?state={state}",
        state=state,
    )


@router.delete("/v1/integrations/{provider}/{connection_id}", status_code=204)
def revoke(
    provider: str,
    connection_id: str,
    ctx: DeviceContext = Depends(require_device),
    session: Session = Depends(get_session),
) -> Response:
    row = session.get(Integration, connection_id)
    if row is not None and row.owner_id == ctx.user.id:
        row.revoked_at = iso()
        session.add(row)
        session.commit()
    return Response(status_code=204)
