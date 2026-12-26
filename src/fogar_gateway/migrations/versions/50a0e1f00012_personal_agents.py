"""personal agents

De qué persona es cada agente propio (`personal_agents`). Empieza vacía: los agentes que ya hay siguen
como estaban. Borrar a la persona deja la fila sin dueño (SET NULL), nunca la quita: el agente guarda
lo suyo y sin fila pasaría a quien tenga «todos».

Revision ID: 50a0e1f00012
Revises: 50a0e1f00011
Create Date: 2026-12-26
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlmodel.sql.sqltypes import AutoString, UTCDateTime

revision: str = '50a0e1f00012'
down_revision: Union[str, None] = '50a0e1f00011'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'personal_agents',
        sa.Column('agent_id', AutoString(), nullable=False),
        sa.Column('user_id', AutoString(), nullable=True),
        sa.Column('state', AutoString(), nullable=False),
        sa.Column('created_at', UTCDateTime(), nullable=False),
        sa.CheckConstraint("state IN ('pending', 'ready')", name='ck_personal_agents_state'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('agent_id'),
    )
    op.create_index('ix_personal_agents_user_id', 'personal_agents', ['user_id'])


def downgrade() -> None:
    op.drop_table('personal_agents')
