"""audit events: audit_events

La auditoría unificada de la capa de autorización (ADR 2026-12-04, §2.7): una fila por decisión
que importa (todo `sensitive`, `manage` y deny, y todo uso de la `X-Admin-Token`), con quién,
por dónde, qué acción y cómo acabó. Solo ids y códigos; sin FK (sobrevive a quien la causó).
Nace vacía; `home_actions` y `tool_calls` siguen como están.

Revision ID: 50a0e1f00009
Revises: 50a0e1f00008
Create Date: 2026-12-04
"""
from typing import Sequence, Union

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = '50a0e1f00009'
down_revision: Union[str, None] = '50a0e1f00008'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'audit_events',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('ts', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
        sa.Column('trace_id', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('home_id', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('actor_kind', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('user_id', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('role', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('device_id', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('channel', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('agent_id', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('run_id', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('action', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('level', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('resource_type', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('resource_id', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('effect', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('reason', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('outcome', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('duration_ms', sa.Integer(), nullable=True),
        sa.Column('conversation_id', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('provider_device_id', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('target', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('call_id', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('detail', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_audit_events_ts'), 'audit_events', ['ts'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_audit_events_ts'), table_name='audit_events')
    op.drop_table('audit_events')
