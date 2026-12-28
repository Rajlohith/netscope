"""add user plan column

Revision ID: e9a1c3f5b2d4
Revises: d4f8b2e6a1c3
Create Date: 2026-12-28 22:35:00.000000

Adds ``users.plan`` (``free`` or ``pro``) and backfills all existing accounts to ``free``.
"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'e9a1c3f5b2d4'
down_revision = 'd4f8b2e6a1c3'
branch_labels = None
depends_on = None


def upgrade():
    plan_enum = sa.Enum('free', 'pro', name='userplan', native_enum=False, length=16)

    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.add_column(sa.Column('plan', plan_enum, nullable=True))

    users_table = sa.table(
        'users',
        sa.column('plan', plan_enum),
    )
    op.execute(users_table.update().values(plan='free'))

    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.alter_column('plan', existing_type=plan_enum, nullable=False)


def downgrade():
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.drop_column('plan')
