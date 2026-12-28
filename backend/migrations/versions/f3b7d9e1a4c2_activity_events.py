"""add activity_events table

Revision ID: f3b7d9e1a4c2
Revises: e9a1c3f5b2d4
Create Date: 2026-12-28 22:45:00.000000

Adds per-user ``activity_events`` persistence for the live dashboard terminal.
"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'f3b7d9e1a4c2'
down_revision = 'e9a1c3f5b2d4'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'activity_events',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('owner_id', sa.Uuid(), nullable=False),
        sa.Column('capture_id', sa.Uuid(), nullable=True),
        sa.Column('event_type', sa.String(length=48), nullable=False),
        sa.Column('level', sa.String(length=16), nullable=False),
        sa.Column('message', sa.String(length=256), nullable=False),
        sa.Column('details', sa.JSON(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['capture_id'], ['captures.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['owner_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    with op.batch_alter_table('activity_events', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_activity_events_owner_id'), ['owner_id'], unique=False)
        batch_op.create_index('ix_activity_events_owner_created', ['owner_id', 'created_at'], unique=False)


def downgrade():
    with op.batch_alter_table('activity_events', schema=None) as batch_op:
        batch_op.drop_index('ix_activity_events_owner_created')
        batch_op.drop_index(batch_op.f('ix_activity_events_owner_id'))

    op.drop_table('activity_events')
