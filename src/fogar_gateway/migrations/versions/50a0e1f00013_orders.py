"""orders: encargos al agente y sus ejecuciones

`automations` admite `order` y `paused`; `automation_runs` guarda cada ejecución; `notices`, cómo acabó.
Lo que ya hay no cambia. Bajar borra los encargos y sus avisos: la versión de antes no los conoce.

Revision ID: 50a0e1f00013
Revises: 50a0e1f00012
Create Date: 2026-12-26
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlmodel.sql.sqltypes import AutoString, UTCDateTime

revision: str = '50a0e1f00013'
down_revision: Union[str, None] = '50a0e1f00012'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_AUTOMATIONS = ('name', 'agent', 'every_h', 'options', 'chat_id', 'pause_reason')
_NOTICES = ('run_id', 'outcome', 'sticky', 'voice', 'spoken')


def _checks(kinds: str, statuses: str) -> None:
    with op.batch_alter_table('automations') as batch_op:
        batch_op.drop_constraint('ck_automations_kind', type_='check')
        batch_op.drop_constraint('ck_automations_status', type_='check')
        batch_op.create_check_constraint('ck_automations_kind', f"kind IN ({kinds})")
        batch_op.create_check_constraint('ck_automations_status', f"status IN ({statuses})")
    with op.batch_alter_table('notices') as batch_op:
        batch_op.drop_constraint('ck_notices_kind', type_='check')
        batch_op.create_check_constraint('ck_notices_kind', f"kind IN ({kinds})")


def upgrade() -> None:
    with op.batch_alter_table('automations') as batch_op:
        batch_op.add_column(sa.Column('name', AutoString(), nullable=True))
        batch_op.add_column(sa.Column('agent', AutoString(), nullable=True))
        batch_op.add_column(sa.Column('every_h', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('options', AutoString(), nullable=True))
        batch_op.add_column(sa.Column('chat_id', AutoString(), nullable=True))
        batch_op.add_column(sa.Column('pause_reason', AutoString(), nullable=True))
        batch_op.create_foreign_key(
            'fk_automations_chat_id_conversations', 'conversations', ['chat_id'], ['id'],
            ondelete='SET NULL',
        )
    op.create_table(
        'automation_runs',
        sa.Column('id', AutoString(), nullable=False),
        sa.Column('automation_id', AutoString(), nullable=False),
        sa.Column('conversation_id', AutoString(), nullable=True),
        sa.Column('client_id', AutoString(), nullable=True),
        sa.Column('status', AutoString(), nullable=False),
        sa.Column('resumed', sa.Boolean(), nullable=False),
        sa.Column('error', AutoString(), nullable=True),
        sa.Column('due_at', UTCDateTime(), nullable=False),
        sa.Column('deadline_at', UTCDateTime(), nullable=False),
        sa.Column('created_at', UTCDateTime(), nullable=False),
        sa.Column('ended_at', UTCDateTime(), nullable=True),
        sa.CheckConstraint(
            "status IN ('pending', 'running', 'waiting', 'done', 'failed', 'unconfirmed')",
            name='ck_automation_runs_status',
        ),
        sa.ForeignKeyConstraint(['automation_id'], ['automations.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['conversation_id'], ['conversations.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['client_id'], ['clients.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('automation_id', 'due_at', name='uq_automation_runs_due'),
    )
    op.create_index('ix_automation_runs_status', 'automation_runs', ['status'])
    with op.batch_alter_table('notices') as batch_op:
        batch_op.add_column(sa.Column('run_id', AutoString(), nullable=True))
        batch_op.add_column(sa.Column('outcome', AutoString(), nullable=True))
        batch_op.add_column(sa.Column('sticky', sa.Boolean(), nullable=False, server_default=sa.false()))
        batch_op.add_column(sa.Column('voice', AutoString(), nullable=True))
        batch_op.add_column(sa.Column('spoken', AutoString(), nullable=True))
        batch_op.create_foreign_key(
            'fk_notices_run_id_automation_runs', 'automation_runs', ['run_id'], ['id'],
            ondelete='SET NULL',
        )
    _checks("'timer', 'reminder', 'order'", "'active', 'paused', 'ended', 'cancelled'")


def downgrade() -> None:
    op.execute("DELETE FROM notices WHERE kind = 'order'")
    op.execute("DELETE FROM automations WHERE kind = 'order'")
    with op.batch_alter_table('notices') as batch_op:
        batch_op.drop_constraint('fk_notices_run_id_automation_runs', type_='foreignkey')
        for name in _NOTICES:
            batch_op.drop_column(name)
    op.drop_table('automation_runs')
    with op.batch_alter_table('automations') as batch_op:
        batch_op.drop_constraint('fk_automations_chat_id_conversations', type_='foreignkey')
        for name in _AUTOMATIONS:
            batch_op.drop_column(name)
    _checks("'timer', 'reminder'", "'active', 'ended', 'cancelled'")
