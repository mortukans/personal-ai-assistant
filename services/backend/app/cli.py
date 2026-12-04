"""Operator CLI — the supported first-run path (BUILD_SPEC §10).

    python -m app.cli pair-code            # device pairing code for the iPhone/Watch
    python -m app.cli pair-code --worker   # worker pairing challenge for the PC
    python -m app.cli list-devices
    python -m app.cli revoke-device <device_id>

The single owner user is created on first use (``identity_provider="local"``,
``subject="owner"``) and reused afterwards. Codes are generated lowercase and
the pairing endpoints accept them case-insensitively. Nothing here prints or
stores a session token: the device/worker obtains its own credentials by
finishing the pairing with the code.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from sqlmodel import Session, select

from .audit import record_audit
from .config import Settings, get_settings
from .db import Device, PairingCode, User, get_engine, init_db
from .ids import iso, iso_in, new_id, pairing_challenge, pairing_code
from .security import revoke_device_sessions

OWNER_PROVIDER = "local"
OWNER_SUBJECT = "owner"


def get_or_create_owner(session: Session) -> User:
    """Return the single local owner user, creating it on first use."""
    user = session.exec(
        select(User).where(
            User.identity_provider == OWNER_PROVIDER, User.subject == OWNER_SUBJECT
        )
    ).first()
    if user is None:
        user = User(
            id=new_id(), identity_provider=OWNER_PROVIDER, subject=OWNER_SUBJECT,
            created_at=iso(),
        )
        session.add(user)
        session.flush()
    return user


def create_pairing_code(
    session: Session, settings: Settings, *, worker: bool = False
) -> PairingCode:
    """Insert a device pairing code (or a worker challenge) for the owner."""
    owner = get_or_create_owner(session)
    row = PairingCode(
        code=pairing_challenge() if worker else pairing_code(),
        user_id=owner.id,
        kind="worker" if worker else "device",
        expires_at=iso_in(settings.pairing_ttl),
        consumed_at=None,
    )
    session.add(row)
    record_audit(
        session, action="worker.pair.start" if worker else "device.pair.start",
        outcome="ok", actor_id="cli",
    )
    return row


def list_devices(session: Session) -> list[Device]:
    return list(session.exec(select(Device).order_by(Device.id)).all())


def revoke_device(session: Session, device_id: str) -> Device | None:
    """Revoke a device and all its sessions; None if the id is unknown."""
    device = session.get(Device, device_id)
    if device is None:
        return None
    revoke_device_sessions(session, device)
    record_audit(
        session, action="device.revoke", outcome="ok", actor_id="cli", resource_id=device_id
    )
    return device


# ---------------------------------------------------------------------------
# argparse entrypoint
# ---------------------------------------------------------------------------

def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.cli", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)

    pc = sub.add_parser("pair-code", help="print a device pairing code (or --worker challenge)")
    pc.add_argument("--worker", action="store_true", help="print a worker pairing challenge")

    sub.add_parser("list-devices", help="list paired devices")

    rd = sub.add_parser("revoke-device", help="revoke a device and its sessions")
    rd.add_argument("device_id")
    return parser


def main(argv: Sequence[str] | None = None, *, out=None) -> int:
    out = out or sys.stdout
    args = _build_parser().parse_args(argv)
    settings = get_settings()
    init_db()

    with Session(get_engine()) as session:
        if args.command == "pair-code":
            row = create_pairing_code(session, settings, worker=args.worker)
            session.commit()
            label = "Worker pairing challenge" if args.worker else "Device pairing code"
            print(f"{label}: {row.code}", file=out)
            print(f"Expires at: {row.expires_at}", file=out)
            if args.worker:
                print("Finish on the PC with: python -m worker.pair <challenge>", file=out)
            else:
                print("Enter it in the app's pairing screen (case-insensitive).", file=out)
            return 0

        if args.command == "list-devices":
            rows = list_devices(session)
            if not rows:
                print("No devices paired.", file=out)
                return 0
            print(f"{'id':36}  {'type':6}  {'name':20}  {'last_seen_at':24}  revoked_at", file=out)
            for d in rows:
                print(
                    f"{d.id:36}  {d.type:6}  {(d.name or '')[:20]:20}  "
                    f"{d.last_seen_at or '-':24}  {d.revoked_at or '-'}",
                    file=out,
                )
            return 0

        if args.command == "revoke-device":
            device = revoke_device(session, args.device_id)
            if device is None:
                print(f"Unknown device id: {args.device_id}", file=out)
                return 1
            session.commit()
            print(f"Revoked device {device.id} ({device.type}, {device.name or '-'})", file=out)
            return 0

    return 2


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
