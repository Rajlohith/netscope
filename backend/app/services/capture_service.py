"""Capture lifecycle: upload, ownership-scoped queries, analysis submission, deletion.

Every lookup takes the requesting user and filters by owner, so one user can never
read, analyse or delete another user's capture. Callers see "not found" either way.
"""

import logging
import uuid

from werkzeug.datastructures import FileStorage
from werkzeug.utils import secure_filename

from app.extensions import db
from app.models.capture import CaptureStatus
from app.orm import CaptureRecord, User
from app.plans import MB, get_plan_limits
from app.services import activity_service, capture_storage, k8s_worker_manager, resource_service
from app.services.capture_storage import UploadRejected

logger = logging.getLogger(__name__)

_QUEUEABLE = (CaptureStatus.UPLOADED, CaptureStatus.FAILED)


class AnalysisConflict(Exception):
    """The capture is not in a state where analysis can be (re)started."""


class QueueUnavailable(Exception):
    """The job could not be handed to the broker."""


class StorageQuotaExceeded(UploadRejected):
    """Uploading the capture would exceed the user's plan storage quota."""

    def __init__(
        self,
        message: str,
        *,
        plan: str,
        storage_used_bytes: int,
        storage_quota_bytes: int,
    ):
        super().__init__(message, status_code=413, reason="storage_quota_exceeded")
        self.plan = plan
        self.storage_used_bytes = storage_used_bytes
        self.storage_quota_bytes = storage_quota_bytes


class ConcurrencyLimitExceeded(Exception):
    """The user has reached their plan's concurrent analysis limit."""

    def __init__(
        self,
        message: str,
        *,
        plan: str,
        active_analyses: int,
        max_concurrent_analyses: int,
        record: CaptureRecord | None = None,
    ):
        super().__init__(message)
        self.plan = plan
        self.active_analyses = active_analyses
        self.max_concurrent_analyses = max_concurrent_analyses
        self.record = record


def _format_storage_mb(num_bytes: int) -> str:
    mb = num_bytes / MB
    if mb >= 1024 and num_bytes % (1024 * MB) == 0:
        return f"{num_bytes // (1024 * MB)} GB"
    return f"{mb:.0f} MB" if mb == int(mb) else f"{mb:.1f} MB"


def _storage_quota_error(plan_name: str, used_bytes: int, quota_bytes: int) -> StorageQuotaExceeded:
    return StorageQuotaExceeded(
        f"Storage quota exceeded for your {plan_name.title()} plan "
        f"({_format_storage_mb(used_bytes)} used of {_format_storage_mb(quota_bytes)}). "
        "Delete existing captures to free space.",
        plan=plan_name,
        storage_used_bytes=used_bytes,
        storage_quota_bytes=quota_bytes,
    )


def create_capture(user: User, upload: FileStorage | None, analyze: bool = True) -> CaptureRecord:
    if upload is None or not upload.filename:
        raise UploadRejected("No file was uploaded.")
    if not capture_storage.has_allowed_extension(upload.filename):
        raise UploadRejected("Unsupported file type. Upload a .pcap or .pcapng file.")

    limits = get_plan_limits(user.plan)
    used_bytes = resource_service.get_storage_used_bytes(user.id)
    remaining_bytes = limits.storage_quota_bytes - used_bytes
    quota_exc = _storage_quota_error(limits.plan.value, used_bytes, limits.storage_quota_bytes)
    if remaining_bytes <= 0:
        activity_service.record_event(
            user.id,
            "quota.storage_exceeded",
            f"Storage quota exceeded ({_format_storage_mb(used_bytes)} / {_format_storage_mb(limits.storage_quota_bytes)})",
            level="warning",
            details={
                "plan": limits.plan.value,
                "used_bytes": used_bytes,
                "quota_bytes": limits.storage_quota_bytes,
            },
        )
        raise quota_exc

    activity_service.record_event(
        user.id,
        "quota.storage_checked",
        f"Storage quota checked: {_format_storage_mb(used_bytes)} / {_format_storage_mb(limits.storage_quota_bytes)} used",
        level="info",
        details={
            "plan": limits.plan.value,
            "used_bytes": used_bytes,
            "quota_bytes": limits.storage_quota_bytes,
        },
    )

    display_name = secure_filename(upload.filename)[:255] or "capture"
    capture_id = uuid.uuid4()
    try:
        stored = capture_storage.save_upload(
            upload.stream,
            user.id,
            capture_id,
            max_total_bytes=remaining_bytes,
            quota_exceeded_message=str(quota_exc),
        )
    except UploadRejected as exc:
        if exc.reason == "storage_quota_exceeded":
            activity_service.record_event(
                user.id,
                "quota.storage_exceeded",
                f"Upload rejected: storage quota exceeded ({_format_storage_mb(used_bytes)} / {_format_storage_mb(limits.storage_quota_bytes)})",
                level="warning",
                details={
                    "plan": limits.plan.value,
                    "used_bytes": used_bytes,
                    "quota_bytes": limits.storage_quota_bytes,
                },
            )
            raise quota_exc from exc
        raise

    record = CaptureRecord(
        id=capture_id,
        owner_id=user.id,
        original_filename=display_name,
        file_format=stored.file_format,
        file_size_bytes=stored.size_bytes,
        sha256=stored.sha256,
        storage_path=stored.storage_path,
        status=CaptureStatus.UPLOADED,
    )
    try:
        # Lock the owner row on PostgreSQL before adding the record so autoflush cannot
        # double-count the pending capture and concurrent uploads cannot both exceed quota.
        db.session.execute(db.select(User.id).where(User.id == user.id).with_for_update()).one()
        latest_used = resource_service.get_storage_used_bytes(user.id)
        if latest_used + stored.size_bytes > limits.storage_quota_bytes:
            raise _storage_quota_error(
                limits.plan.value, latest_used, limits.storage_quota_bytes
            )
        db.session.add(record)
        db.session.commit()
    except StorageQuotaExceeded:
        db.session.rollback()
        capture_storage.delete_stored_file(stored.storage_path)
        activity_service.record_event(
            user.id,
            "quota.storage_exceeded",
            "Upload rejected: storage quota exceeded during commit",
            level="warning",
            details={"plan": limits.plan.value, "quota_bytes": limits.storage_quota_bytes},
        )
        raise
    except Exception:
        db.session.rollback()
        capture_storage.delete_stored_file(stored.storage_path)
        raise

    new_used = latest_used + stored.size_bytes
    k8s_worker_manager.touch_user_activity(user.id)
    short_id = str(record.id)[:8]
    activity_service.record_event(
        user.id,
        "capture.uploaded",
        f"Capture uploaded ({short_id}, {stored.file_format.upper()}, {stored.size_bytes} B)",
        level="success",
        capture_id=record.id,
        details={
            "format": stored.file_format,
            "size_bytes": stored.size_bytes,
            "plan": limits.plan.value,
        },
    )
    activity_service.record_event(
        user.id,
        "resource.updated",
        f"Storage usage updated: {_format_storage_mb(new_used)} / {_format_storage_mb(limits.storage_quota_bytes)}",
        level="info",
        capture_id=record.id,
        details={
            "used_bytes": new_used,
            "quota_bytes": limits.storage_quota_bytes,
            "plan": limits.plan.value,
        },
    )

    if analyze:
        try:
            queue_analysis(record)
        except QueueUnavailable:
            pass  # recorded on the capture as FAILED with a reason; user can retry
        except ConcurrencyLimitExceeded as exc:
            # Keep the uploaded file saved in UPLOADED state so the user can analyze it later.
            exc.record = record
            raise
    return record


def list_captures(user: User, page: int, per_page: int, status: CaptureStatus | None = None):
    query = db.select(CaptureRecord).filter_by(owner_id=user.id)
    if status is not None:
        query = query.filter_by(status=status)
    query = query.order_by(CaptureRecord.uploaded_at.desc(), CaptureRecord.id)
    return db.paginate(query, page=page, per_page=per_page, error_out=False)


def get_owned_capture(user: User, capture_id: uuid.UUID) -> CaptureRecord | None:
    return db.session.execute(
        db.select(CaptureRecord).filter_by(id=capture_id, owner_id=user.id)
    ).scalar_one_or_none()


def queue_analysis(record: CaptureRecord) -> None:
    from app.workers.tasks import analyze_capture

    # Lock the owner row on PostgreSQL so concurrent queue requests for the same user
    # cannot both pass the active-analysis count check.
    owner = db.session.execute(
        db.select(User).where(User.id == record.owner_id).with_for_update()
    ).scalar_one()
    limits = get_plan_limits(owner.plan)

    current_status = db.session.execute(
        db.select(CaptureRecord.status).where(CaptureRecord.id == record.id)
    ).scalar_one()
    if current_status not in _QUEUEABLE:
        db.session.rollback()
        db.session.refresh(record)
        raise AnalysisConflict(
            f"Capture is {record.status.value}; analysis can only be started "
            "for uploaded or failed captures."
        )

    active = resource_service.get_active_analysis_count(owner.id)
    if active >= limits.max_concurrent_analyses:
        db.session.rollback()
        activity_service.record_event(
            owner.id,
            "quota.concurrency_exceeded",
            f"Concurrency limit reached ({active}/{limits.max_concurrent_analyses} active on {limits.plan.value} plan)",
            level="warning",
            capture_id=record.id,
            details={
                "plan": limits.plan.value,
                "active_analyses": active,
                "max_concurrent_analyses": limits.max_concurrent_analyses,
            },
        )
        noun = "analysis" if limits.max_concurrent_analyses == 1 else "analyses"
        raise ConcurrencyLimitExceeded(
            f"Your {limits.plan.value.title()} plan allows {limits.max_concurrent_analyses} "
            f"concurrent {noun}, and {active} {'is' if active == 1 else 'are'} already queued or "
            "processing. Wait for an active job to finish before queueing another.",
            plan=limits.plan.value,
            active_analyses=active,
            max_concurrent_analyses=limits.max_concurrent_analyses,
            record=record,
        )

    task_id = str(uuid.uuid4())
    # Atomic claim so two concurrent requests cannot both queue the same capture.
    claimed = db.session.execute(
        db.update(CaptureRecord)
        .where(CaptureRecord.id == record.id, CaptureRecord.status.in_(_QUEUEABLE))
        .values(
            status=CaptureStatus.PENDING,
            celery_task_id=task_id,
            error_message=None,
            processing_started_at=None,
            processing_completed_at=None,
            packet_count=None,
        )
    )
    db.session.commit()
    if claimed.rowcount == 0:
        db.session.refresh(record)
        raise AnalysisConflict(
            f"Capture is {record.status.value}; analysis can only be started "
            "for uploaded or failed captures."
        )

    target_queue = k8s_worker_manager.queue_for_user(owner.id)
    k8s_worker_manager.touch_user_activity(owner.id)

    short_id = str(record.id)[:8]
    activity_service.record_event(
        owner.id,
        "analysis.submitted",
        f"Analysis submitted for capture {short_id}",
        level="info",
        capture_id=record.id,
        details={"plan": limits.plan.value, "queue": target_queue},
    )
    activity_service.record_event(
        owner.id,
        "job.queued",
        f"Job queued ({short_id}, plan={limits.plan.value}, priority={limits.priority}, celery_priority={limits.celery_priority}, queue={target_queue})",
        level="info",
        capture_id=record.id,
        details={
            "plan": limits.plan.value,
            "priority": limits.priority,
            "celery_priority": limits.celery_priority,
            "queue": target_queue,
        },
    )

    try:
        analyze_capture.apply_async(
            args=[str(record.id)],
            task_id=task_id,
            queue=target_queue,
            priority=limits.celery_priority,
            retry=True,
            retry_policy={"max_retries": 2, "interval_start": 0, "interval_step": 0.3},
        )
    except Exception as exc:
        logger.exception("Could not queue analysis for capture %s", record.id)
        db.session.execute(
            db.update(CaptureRecord)
            .where(CaptureRecord.id == record.id, CaptureRecord.status == CaptureStatus.PENDING)
            .values(
                status=CaptureStatus.FAILED,
                error_message="Could not queue the analysis job; the job service is unavailable. Try again shortly.",
            )
        )
        db.session.commit()
        db.session.refresh(record)
        activity_service.record_event(
            owner.id,
            "analysis.failed",
            f"Could not queue analysis ({short_id}): job service unavailable",
            level="error",
            capture_id=record.id,
            details={"plan": limits.plan.value},
        )
        raise QueueUnavailable(str(exc)) from exc
    db.session.refresh(record)


def delete_capture(record: CaptureRecord) -> None:
    """Remove the file first (so a failure keeps the row), then the record."""
    owner_id = record.owner_id
    capture_id = record.id
    short_id = str(capture_id)[:8]
    capture_storage.delete_stored_file(record.storage_path)
    db.session.delete(record)
    db.session.commit()

    used = resource_service.get_storage_used_bytes(owner_id)
    owner = db.session.get(User, owner_id)
    plan_name = owner.plan.value if owner is not None else "free"
    quota = get_plan_limits(plan_name).storage_quota_bytes
    activity_service.record_event(
        owner_id,
        "capture.deleted",
        f"Capture deleted ({short_id})",
        level="info",
        capture_id=None,  # capture row is gone
        details={"plan": plan_name},
    )
    activity_service.record_event(
        owner_id,
        "resource.updated",
        f"Storage usage updated: {_format_storage_mb(used)} / {_format_storage_mb(quota)}",
        level="info",
        details={"used_bytes": used, "quota_bytes": quota, "plan": plan_name},
    )
