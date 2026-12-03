"""agent tools: tool_calls, device_profiles

Herramientas de los aparatos para el agente (#480): el registro de llamadas (sin argumentos ni
resultados, sin FK: sobrevive a quien las hizo) y los perfiles personales de cada aparato,
enlazados como mucho a una persona (`ON DELETE SET NULL`: borrarla los deja sin enlazar).
Las dos nacen vacías.

Revision ID: 50a0e1f00008
Revises: 50a0e1f00007
Create Date: 2026-12-03
"""
from typing import Sequence, Union

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = '50a0e1f00008'
down_revision: Union[str, None] = '50a0e1f00007'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'tool_calls',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
        sa.Column('conversation_id', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('user_id', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('provider_client_id', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('tool', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('outcome', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('ms', sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_tool_calls_at'), 'tool_calls', ['at'], unique=False)
    op.create_table(
        'device_profiles',
        sa.Column('client_id', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('profile_id', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('label', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('seen_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
        sa.Column('user_id', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.ForeignKeyConstraint(['client_id'], ['clients.id']),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('client_id', 'profile_id'),
    )


def downgrade() -> None:
    op.drop_table('device_profiles')
    op.drop_index(op.f('ix_tool_calls_at'), table_name='tool_calls')
    op.drop_table('tool_calls')
