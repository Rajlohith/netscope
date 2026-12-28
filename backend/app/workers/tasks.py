"""Celery tasks."""

import logging
import uuid

from celery import shared_task

from app.extensions import db
from app.models.capture import CaptureStatus
from app.orm import CaptureRecord
from app.orm.user import utcnow
from app.services import activity_service
from app.services.analysis_pipeline import AnalysisError, analyze_file, clear_results
from app.services.capture_reader import CaptureReadError
from app.services.capture_storage import public_error_message, resolve_storage_path

logger = logging.getLogger(__name__)


@shared_task(name="netscope.analyze_capture")
def analyze_capture(capture_id: str) -> None:
    cid = uuid.UUID(capture_id)

    # Claim the job: only a PENDING capture is processed, which makes redelivered
    # or duplicate messages harmless.
    claimed = db.session.execute(
        db.update(CaptureRecord)
        .where(CaptureRecord.id == cid, CaptureRecord.status == CaptureStatus.PENDING)
        .values(status=CaptureStatus.PROCESSING, processing_started_at=utcnow())
    )
    db.session.commit()
    if claimed.rowcount == 0:
        logger.warning("Capture %s is missing or not pending; skipping", cid)
        return

    record = db.session.get(CaptureRecord, cid)
    owner_id = record.owner_id
    short_id = str(cid)[:8]
    path = resolve_storage_path(record.storage_path)
    activity_service.record_event(
        owner_id,
        "analysis.started",
        f"Analysis started ({short_id})",
        level="info",
        capture_id=cid,
    )
    try:
        packet_count = _run_analysis(cid, path)
    except AnalysisError as exc:
        _fail(cid, str(exc), owner_id=owner_id)
    except CaptureReadError as exc:
        logger.warning("Capture %s could not be read: %s", cid, exc)
        _fail(cid, public_error_message(exc, path), owner_id=owner_id)
    except Exception:
        logger.exception("Unexpected failure analysing capture %s", cid)
        _fail(cid, "Analysis failed unexpectedly. The failure has been logged.", owner_id=owner_id)
    else:
        _finish(cid, CaptureStatus.COMPLETED, packet_count=packet_count)
        activity_service.record_event(
            owner_id,
            "analysis.completed",
            f"Analysis completed ({short_id}, {packet_count} packets)",
            level="success",
            capture_id=cid,
            details={"packet_count": packet_count},
        )
        _sync_worker_if_plan_drifted(owner_id)


def _sync_worker_if_plan_drifted(owner_id: uuid.UUID) -> None:
    """Retry deferred worker replacement once the user's last active job finishes."""
    try:
        from app.orm import User, UserWorker
        from app.services import k8s_worker_manager, resource_service

        if resource_service.get_active_analysis_count(owner_id) > 0:
            return
        user = db.session.get(User, owner_id)
        worker = db.session.get(UserWorker, owner_id)
        if user is not None and worker is not None and worker.plan != user.plan:
            k8s_worker_manager.sync_worker_for_user(user)
    except Exception:  # noqa: BLE001 - never fail a completed analysis over reconciliation
        db.session.rollback()
        logger.debug("Deferred worker sync skipped for user %s", str(owner_id)[:8], exc_info=True)


def _run_analysis(cid: uuid.UUID, path) -> int:
    return analyze_file(cid, path)


def _fail(cid, message: str, *, owner_id=None) -> None:
    """Record a failure and discard partial results so none are ever served."""
    db.session.rollback()
    try:
        clear_results(cid)
    except Exception:  # noqa: BLE001 - e.g. the capture was deleted mid-run
        db.session.rollback()
        logger.exception("Could not clear partial results for capture %s", cid)
    _finish(cid, CaptureStatus.FAILED, error_message=message)
    if owner_id is not None:
        activity_service.record_event(
            owner_id,
            "analysis.failed",
            f"Analysis failed ({str(cid)[:8]}): {message}",
            level="error",
            capture_id=cid,
        )
        _sync_worker_if_plan_drifted(owner_id)


def _finish(cid, status, *, packet_count=None, error_message=None) -> None:
    # Guarded on PROCESSING so a capture deleted mid-run is simply left alone.
    db.session.rollback()
    db.session.execute(
        db.update(CaptureRecord)
        .where(CaptureRecord.id == cid, CaptureRecord.status == CaptureStatus.PROCESSING)
        .values(
            status=status,
            processing_completed_at=utcnow(),
            packet_count=packet_count,
            error_message=error_message,
        )
    )
    db.session.commit()
