from __future__ import annotations

import logging
import socket
import uuid

from app.db.session import SessionLocal
from app.services.task_engine import execute_async_task_step, reap_expired_leases
from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)


def _worker_identity(task_request_id: str | None) -> str:
    host = socket.gethostname()
    suffix = (task_request_id or uuid.uuid4().hex)[:8]
    return f"celery:{host}:{suffix}"


@celery_app.task(name="app.workers.tasks.execute_async_task", bind=True)
def execute_async_task(self, task_id: str) -> dict[str, str]:
    worker_id = _worker_identity(getattr(self.request, "id", None))
    outcome = execute_async_task_step(
        session_factory=SessionLocal,
        task_id=uuid.UUID(task_id),
        worker_id=worker_id,
    )

    if outcome.requeue_delay_sec is not None:
        execute_async_task.apply_async(args=[task_id], countdown=outcome.requeue_delay_sec)

    for next_id in outcome.next_task_ids:
        execute_async_task.apply_async(args=[str(next_id)])

    return {"task_id": task_id, "status": outcome.status}


@celery_app.task(name="app.workers.tasks.reap_expired_leases_task")
def reap_expired_leases_task() -> dict[str, int]:
    with SessionLocal() as db:
        requeue_ids = reap_expired_leases(db)
    for tid in requeue_ids:
        execute_async_task.apply_async(args=[str(tid)])
    logger.info("Lease reaper sweep finished: requeued=%d", len(requeue_ids))
    return {"requeued": len(requeue_ids)}


def dispatch_task_ids(task_ids: list[uuid.UUID], *, countdown: int = 0) -> None:
    """Enqueue tasks to Celery broker."""
    for tid in task_ids:
        if countdown > 0:
            execute_async_task.apply_async(args=[str(tid)], countdown=countdown)
        else:
            execute_async_task.apply_async(args=[str(tid)])
