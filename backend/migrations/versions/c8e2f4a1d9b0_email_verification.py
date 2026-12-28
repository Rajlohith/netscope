"""email verification state and tokens

Revision ID: c8e2f4a1d9b0
Revises: a4f1c2d9b7e3
Create Date: 2026-12-28 18:30:00.000000

Migration policy for existing users:
- Existing accounts retain ``email_verified = False`` (we do NOT claim unverified
  addresses are verified).
- Existing accounts receive ``verification_required = False`` so they are NOT
  silently locked out by the introduction of mandatory email verification.
- All new accounts created through registration set ``email_verified = False``
  and ``verification_required = True``.
"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'c8e2f4a1d9b0'
down_revision = 'a4f1c2d9b7e3'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.add_column(sa.Column('email_verified', sa.Boolean(), nullable=True))
        batch_op.add_column(sa.Column('email_verified_at', sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column('verification_required', sa.Boolean(), nullable=True))

    users_table = sa.table(
        'users',
        sa.column('email_verified', sa.Boolean()),
        sa.column('verification_required', sa.Boolean()),
    )
    op.execute(users_table.update().values(email_verified=False, verification_required=False))

    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.alter_column('email_verified', existing_type=sa.Boolean(), nullable=False)
        batch_op.alter_column('verification_required', existing_type=sa.Boolean(), nullable=False)

    op.create_table(
        'email_verification_tokens',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('user_id', sa.Uuid(), nullable=False),
        sa.Column('token_hash', sa.String(length=64), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('used_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    with op.batch_alter_table('email_verification_tokens', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_email_verification_tokens_expires_at'), ['expires_at'], unique=False)
        batch_op.create_index(batch_op.f('ix_email_verification_tokens_token_hash'), ['token_hash'], unique=True)
        batch_op.create_index(batch_op.f('ix_email_verification_tokens_user_id'), ['user_id'], unique=False)


def downgrade():
    with op.batch_alter_table('email_verification_tokens', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_email_verification_tokens_user_id'))
        batch_op.drop_index(batch_op.f('ix_email_verification_tokens_token_hash'))
        batch_op.drop_index(batch_op.f('ix_email_verification_tokens_expires_at'))

    op.drop_table('email_verification_tokens')

    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.drop_column('verification_required')
        batch_op.drop_column('email_verified_at')
        batch_op.drop_column('email_verified')
