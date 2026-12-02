"""Projects. The path_key stays logical; the worker maps it to a local absolute
path (raw filesystem paths never leave the worker)."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlmodel import Session, select

from ..db import Project, Worker, get_session
from ..errors import not_found
from ..ids import new_id
from ..schemas import ProjectCreate, ProjectOut
from ..security import DeviceContext, require_device

router = APIRouter(tags=["projects"])


@router.get("/v1/projects", response_model=list[ProjectOut])
def list_projects(
    ctx: DeviceContext = Depends(require_device),
    session: Session = Depends(get_session),
) -> list[ProjectOut]:
    rows = session.exec(select(Project).where(Project.owner_id == ctx.user.id)).all()
    return [
        ProjectOut(id=p.id, display_name=p.display_name, worker_id=p.worker_id, path_key=p.path_key)
        for p in rows
    ]


@router.post("/v1/projects", response_model=ProjectOut, status_code=201)
def create_project(
    body: ProjectCreate,
    ctx: DeviceContext = Depends(require_device),
    session: Session = Depends(get_session),
) -> ProjectOut:
    worker = session.get(Worker, body.worker_id)
    if worker is None or worker.user_id != ctx.user.id:
        raise not_found("Worker not found")
    project = Project(
        id=new_id(), owner_id=ctx.user.id, worker_id=body.worker_id,
        display_name=body.display_name, path_key=body.path_key,
    )
    session.add(project)
    session.commit()
    return ProjectOut(
        id=project.id, display_name=project.display_name,
        worker_id=project.worker_id, path_key=project.path_key,
    )
