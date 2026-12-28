"""Flask CLI commands for local administration and demonstrations."""

import click
from flask import Flask

from app.plans import UserPlan
from app.services.resource_service import set_user_plan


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
