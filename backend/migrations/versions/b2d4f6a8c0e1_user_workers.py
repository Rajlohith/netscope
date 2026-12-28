"""add user_workers table

Revision ID: b2d4f6a8c0e1
Revises: a7c9e2f4b8d1
Create Date: 2026-12-28 23:48:00.000000

Adds ``user_workers`` table to track per-user dedicated Kubernetes worker Pods,
readiness, assigned plan resources, and inactivity timestamps across web replicas.
"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'b2d4f6a8c0e1'
down_revision = 'a7c9e2f4b8d1'
branch_labels = None
depends_on = None


def upgrade():
    plan_enum = sa.Enum('free', 'pro', name='userplan', native_enum=False, length=24)
    status_enum = sa.Enum(
        'starting', 'ready', 'stopping', 'unavailable',
        name='workerstatus', native_enum=False, length=24,
    )

    op.create_table(
        'user_workers',
        sa.Column('user_id', sa.Uuid(), nullable=False),
        sa.Column('pod_name', sa.String(length=63), nullable=True),
        sa.Column('queue_name', sa.String(length=80), nullable=True),
        sa.Column('plan', plan_enum, nullable=True),
        sa.Column('status', status_enum, nullable=False),
        sa.Column('cpu_request', sa.String(length=16), nullable=True),
        sa.Column('cpu_limit', sa.String(length=16), nullable=True),
        sa.Column('memory_request', sa.String(length=16), nullable=True),
        sa.Column('memory_limit', sa.String(length=16), nullable=True),
        sa.Column('concurrency', sa.Integer(), nullable=True),
        sa.Column('last_activity_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_error', sa.String(length=256), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('user_id'),
        sa.UniqueConstraint('pod_name'),
        sa.UniqueConstraint('queue_name'),
    )
    with op.batch_alter_table('user_workers', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_user_workers_last_activity_at'), ['last_activity_at'], unique=False)
        batch_op.create_index(batch_op.f('ix_user_workers_status'), ['status'], unique=False)


def downgrade():
    with op.batch_alter_table('user_workers', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_user_workers_status'))
        batch_op.drop_index(batch_op.f('ix_user_workers_last_activity_at'))

    op.drop_table('user_workers')
