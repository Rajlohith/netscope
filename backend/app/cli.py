"""Flask CLI commands for local administration, demonstrations, and upgrade review."""

import click
from flask import Flask

from app.orm import UpgradeRequestStatus
from app.plans import UserPlan
from app.services import evidence_storage, k8s_worker_manager, upgrade_service
from app.services.resource_service import set_user_plan
from app.services.upgrade_service import (
    UpgradeRequestConflict,
    UpgradeRequestValidationError,
)


def register_cli(app: Flask) -> None:
    @app.cli.command("set-plan")
    @click.argument("email")
    @click.argument(
        "plan",
        type=click.Choice([p.value for p in UserPlan], case_sensitive=False),
    )
    def set_plan_command(email: str, plan: str) -> None:
        """Promote or demote a user account between 'free' and 'pro'."""
        try:
            user = set_user_plan(email, plan)
        except LookupError as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo(f"Updated {user.email} to plan '{user.plan.value}'.")

    @app.cli.command("upgrade-requests")
    @click.option(
        "--status",
        type=click.Choice([s.value for s in UpgradeRequestStatus], case_sensitive=False),
        default=None,
        help="Filter by request status.",
    )
    def list_upgrade_requests_command(status: str | None) -> None:
        """List Free-to-Pro upgrade requests with UTR and local evidence path."""
        requests = upgrade_service.list_requests_for_review(status=status)
        if not requests:
            click.echo("No upgrade requests found.")
            return
        for req in requests:
            owner_email = req.owner.email if req.owner else str(req.owner_id)
            utr = req.transaction_reference or "—"
            evidence_loc = "none"
            if req.evidence_path:
                try:
                    evidence_loc = str(evidence_storage.resolve_evidence_path(req.evidence_path))
                except ValueError:
                    evidence_loc = "<invalid path>"
                evidence_loc = f"{evidence_loc} ({req.evidence_size_bytes or 0} bytes)"
            click.echo(
                f"ID: {req.id} | Status: {req.status.value} | User: {owner_email} | "
                f"UTR: {utr} | Evidence: {evidence_loc} | Created: {req.created_at.isoformat()}"
            )
            if req.rejection_reason:
                click.echo(f"  Rejection reason: {req.rejection_reason}")

    @app.cli.command("approve-upgrade")
    @click.argument("request_id")
    def approve_upgrade_command(request_id: str) -> None:
        """Approve a pending upgrade request and promote the user to Pro."""
        try:
            req = upgrade_service.approve_request(request_id)
        except (ValueError, LookupError, UpgradeRequestConflict) as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo(f"Approved upgrade request {req.id}. User promoted to Pro.")

    @app.cli.command("reject-upgrade")
    @click.argument("request_id")
    @click.option("--reason", required=True, help="Reason shown to the user.")
    def reject_upgrade_command(request_id: str, reason: str) -> None:
        """Reject a pending upgrade request and preserve the reason."""
        try:
            req = upgrade_service.reject_request(request_id, reason)
        except (ValueError, LookupError, UpgradeRequestConflict, UpgradeRequestValidationError) as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo(f"Rejected upgrade request {req.id}: {req.rejection_reason}")

    @app.cli.command("workers-cleanup")
    def workers_cleanup_command() -> None:
        """Stop idle per-user Kubernetes worker Pods that have no active jobs."""
        summary = k8s_worker_manager.cleanup_idle_workers()
        click.echo(
            f"Checked {summary['checked']} pod(s): deleted={summary['deleted']}, "
            f"skipped_active={summary['skipped_active']}, errors={summary['errors']}."
        )

    @app.cli.command("workers-reconcile")
    def workers_reconcile_command() -> None:
        """Reconcile DB worker records against live Kubernetes Pods and pending plan changes."""
        summary = k8s_worker_manager.reconcile_user_workers()
        click.echo(
            f"Reconciled {summary['reconciled']} worker(s): "
            f"replaced={summary['replaced']}, unavailable={summary['unavailable']}."
        )
