"""Personal Agent scheduling routes."""
from fastapi import APIRouter, Depends

from personal_agent.api.dependencies import perform, service
from personal_agent.api.schemas import SchedulePatch

router = APIRouter()


def _ensure_and_run(svc, fn):
    def run():
        svc.identity.ensure()
        return fn(svc.db, svc.user_id)
    return perform(run)


@router.post("/heartbeat/run")
def run_heartbeat(svc=Depends(service)):
    from personal_agent.scheduling.heartbeat import run_now
    return _ensure_and_run(svc, run_now)


@router.get("/dreaming")
def dreaming_status(svc=Depends(service)):
    from personal_agent.memory.dreaming.runs import view
    return perform(lambda: view(svc.db, svc.identity.agent()))


@router.post("/dreaming/run")
def run_dreaming(svc=Depends(service)):
    from personal_agent.memory.dreaming.runs import run_now
    return _ensure_and_run(svc, run_now)


@router.patch("/schedules/{ident}")
def update_schedule(ident: str, body: SchedulePatch, svc=Depends(service)):
    from personal_agent.scheduling.schedules import update_schedule as change
    return perform(lambda: change(svc.db, svc.user_id, ident, body.model_dump(exclude_unset=True)))


@router.delete("/schedules/{ident}")
def delete_schedule(ident: str, svc=Depends(service)):
    from personal_agent.scheduling.schedules import delete
    return perform(lambda: delete(svc.db, svc.user_id, ident))
