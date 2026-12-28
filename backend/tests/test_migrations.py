import uuid
from datetime import datetime, timezone

import sqlalchemy as sa
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from flask_migrate import downgrade, upgrade

from app import create_app
from app.config import TestingConfig
from app.extensions import db


def test_migrations_match_models(tmp_path):
    """Running the migrations must produce exactly the schema the models declare."""

    class Cfg(TestingConfig):
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{tmp_path / 'migrated.db'}"
        UPLOAD_FOLDER = str(tmp_path / "uploads")

    app = create_app(Cfg)
    with app.app_context():
        upgrade()  # uses the directory configured on Migrate
        with db.engine.connect() as connection:
            context = MigrationContext.configure(connection)
            assert compare_metadata(context, db.metadata) == []


def test_upgrade_from_verification_revision_preserves_existing_users(tmp_path):
    """Upgrading from c8e2f4a1d9b0 drops verification artifacts without losing users."""

    class Cfg(TestingConfig):
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{tmp_path / 'upgrade.db'}"
        UPLOAD_FOLDER = str(tmp_path / "uploads")

    app = create_app(Cfg)
    with app.app_context():
        # Migrate to the old revision that still had email verification.
        upgrade(revision="c8e2f4a1d9b0")

        uid = uuid.uuid4().hex
        now = datetime.now(timezone.utc).isoformat()
        with db.engine.begin() as conn:
            conn.execute(
                sa.text(
                    "INSERT INTO users (id, email, password_hash, email_verified, "
                    "verification_required, created_at) "
                    "VALUES (:id, :email, :pw, :ev, :vr, :ca)"
                ),
                {
                    "id": uid,
                    "email": "existing@rvce.edu.in",
                    "pw": "scrypt:32768:8:1$salt$hash",
                    "ev": False,
                    "vr": False,
                    "ca": now,
                },
            )

        # Upgrade forward to head.
        upgrade()

        inspector = sa.inspect(db.engine)
        assert "email_verification_tokens" not in inspector.get_table_names()
        user_cols = {c["name"] for c in inspector.get_columns("users")}
        assert "email_verified" not in user_cols
        assert "email_verified_at" not in user_cols
        assert "verification_required" not in user_cols

        with db.engine.connect() as conn:
            row = conn.execute(
                sa.text("SELECT email, password_hash, plan FROM users WHERE id = :id"),
                {"id": uid},
            ).mappings().one()
            assert row["email"] == "existing@rvce.edu.in"
            assert row["password_hash"] == "scrypt:32768:8:1$salt$hash"
            assert row["plan"] == "free"


def test_user_plan_migration_backfills_free_and_downgrades_cleanly(tmp_path):
    """Upgrading from d4f8b2e6a1c3 sets existing users to 'free' and downgrade removes plan."""

    class Cfg(TestingConfig):
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{tmp_path / 'plan_migration.db'}"
        UPLOAD_FOLDER = str(tmp_path / "uploads")

    app = create_app(Cfg)
    with app.app_context():
        upgrade(revision="d4f8b2e6a1c3")

        uid = uuid.uuid4().hex
        now = datetime.now(timezone.utc).isoformat()
        with db.engine.begin() as conn:
            conn.execute(
                sa.text(
                    "INSERT INTO users (id, email, password_hash, created_at) "
                    "VALUES (:id, :email, :pw, :ca)"
                ),
                {
                    "id": uid,
                    "email": "legacy@example.com",
                    "pw": "scrypt:32768:8:1$salt$hash",
                    "ca": now,
                },
            )

        upgrade()
        inspector = sa.inspect(db.engine)
        assert "plan" in {c["name"] for c in inspector.get_columns("users")}
        with db.engine.connect() as conn:
            row = conn.execute(
                sa.text("SELECT email, plan FROM users WHERE id = :id"),
                {"id": uid},
            ).mappings().one()
            assert row["email"] == "legacy@example.com"
            assert row["plan"] == "free"

        downgrade(revision="d4f8b2e6a1c3")
        inspector = sa.inspect(db.engine)
        assert "plan" not in {c["name"] for c in inspector.get_columns("users")}
        with db.engine.connect() as conn:
            row = conn.execute(
                sa.text("SELECT email FROM users WHERE id = :id"),
                {"id": uid},
            ).mappings().one()
            assert row["email"] == "legacy@example.com"
