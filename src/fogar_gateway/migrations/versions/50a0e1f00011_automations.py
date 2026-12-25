"""automations and notices

Temporizadores y recordatorios (`automations`) y los avisos guardados hasta que alguien los ve
(`notices`). El texto es dato personal: se borra con su persona (`owner_user_id`, CASCADE). Quien la
creó, el aparato y la conversación quedan a NULL si desaparecen. Las dos empiezan vacías; bajar las
borra con lo que tengan.

Revision ID: 50a0e1f00011
Revises: 50a0e1f00010
Create Date: 2026-12-25
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlmodel.sql.sqltypes import AutoString, UTCDateTime

revision: str = '50a0e1f00011'
down_revision: Union[str, None] = '50a0e1f00010'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'automations',
        sa.Column('id', AutoString(), nullable=False),
        sa.Column('home_id', AutoString(), nullable=False),
        sa.Column('owner_user_id', AutoString(), nullable=True),
        sa.Column('created_by_user_id', AutoString(), nullable=True),
        sa.Column('client_id', AutoString(), nullable=True),
        sa.Column('conversation_id', AutoString(), nullable=True),
        sa.Column('kind', AutoString(), nullable=False),
        sa.Column('text', AutoString(), nullable=True),
        sa.Column('duration_s', sa.Integer(), nullable=True),
        sa.Column('local_time', AutoString(), nullable=True),
        sa.Column('days', AutoString(), nullable=False),
        sa.Column('next_at', UTCDateTime(), nullable=False),
        sa.Column('status', AutoString(), nullable=False),
        sa.Column('request_key', AutoString(), nullable=False),
        sa.Column('created_at', UTCDateTime(), nullable=False),
        sa.Column('ended_at', UTCDateTime(), nullable=True),
        sa.CheckConstraint("kind IN ('timer', 'reminder')", name='ck_automations_kind'),
        sa.CheckConstraint(
            "status IN ('active', 'ended', 'cancelled')", name='ck_automations_status'
        ),
        sa.ForeignKeyConstraint(['home_id'], ['homes.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['owner_user_id'], ['users.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['created_by_user_id'], ['users.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['client_id'], ['clients.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['conversation_id'], ['conversations.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('request_key'),
    )
    op.create_index('ix_automations_status_next_at', 'automations', ['status', 'next_at'])
    op.create_table(
        'notices',
        sa.Column('id', AutoString(), nullable=False),
        sa.Column('home_id', AutoString(), nullable=False),
        sa.Column('owner_user_id', AutoString(), nullable=True),
        sa.Column('conversation_id', AutoString(), nullable=True),
        sa.Column('automation_id', AutoString(), nullable=True),
        sa.Column('target_client_id', AutoString(), nullable=True),
        sa.Column('kind', AutoString(), nullable=False),
        sa.Column('text', AutoString(), nullable=True),
        sa.Column('due_at', UTCDateTime(), nullable=False),
        sa.Column('ring_until', UTCDateTime(), nullable=True),
        sa.Column('created_at', UTCDateTime(), nullable=False),
        sa.Column('seen_at', UTCDateTime(), nullable=True),
        sa.Column('seen_by_user_id', AutoString(), nullable=True),
        sa.Column('seen_by_client_id', AutoString(), nullable=True),
        sa.CheckConstraint("kind IN ('timer', 'reminder')", name='ck_notices_kind'),
        sa.ForeignKeyConstraint(['home_id'], ['homes.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['owner_user_id'], ['users.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['conversation_id'], ['conversations.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['automation_id'], ['automations.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['target_client_id'], ['clients.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['seen_by_user_id'], ['users.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['seen_by_client_id'], ['clients.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('automation_id', 'due_at', name='uq_notices_automation_due'),
    )


def downgrade() -> None:
    op.drop_table('notices')
    op.drop_table('automations')
