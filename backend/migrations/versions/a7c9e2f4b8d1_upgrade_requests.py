"""add upgrade_requests table

Revision ID: a7c9e2f4b8d1
Revises: f3b7d9e1a4c2
Create Date: 2026-12-28 23:10:00.000000

Adds ``upgrade_requests`` table for Free-to-Pro manual payment review and evidence metadata.
"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'a7c9e2f4b8d1'
down_revision = 'f3b7d9e1a4c2'
branch_labels = None
depends_on = None


def upgrade():
    plan_enum = sa.Enum('free', 'pro', name='userplan', native_enum=False, length=16)
    status_enum = sa.Enum('pending', 'approved', 'rejected', name='upgraderequeststatus', native_enum=False, length=16)

    op.create_table(
        'upgrade_requests',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('owner_id', sa.Uuid(), nullable=False),
        sa.Column('requested_plan', plan_enum, nullable=False),
        sa.Column('status', status_enum, nullable=False),
        sa.Column('transaction_reference', sa.String(length=128), nullable=True),
        sa.Column('evidence_path', sa.String(length=512), nullable=True),
        sa.Column('evidence_filename', sa.String(length=255), nullable=True),
        sa.Column('evidence_content_type', sa.String(length=64), nullable=True),
        sa.Column('evidence_size_bytes', sa.Integer(), nullable=True),
        sa.Column('evidence_sha256', sa.String(length=64), nullable=True),
        sa.Column('rejection_reason', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('reviewed_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['owner_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    with op.batch_alter_table('upgrade_requests', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_upgrade_requests_owner_id'), ['owner_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_upgrade_requests_status'), ['status'], unique=False)
        batch_op.create_index('ix_upgrade_requests_owner_created', ['owner_id', 'created_at'], unique=False)


def downgrade():
    with op.batch_alter_table('upgrade_requests', schema=None) as batch_op:
        batch_op.drop_index('ix_upgrade_requests_owner_created')
        batch_op.drop_index(batch_op.f('ix_upgrade_requests_status'))
        batch_op.drop_index(batch_op.f('ix_upgrade_requests_owner_id'))

    op.drop_table('upgrade_requests')

