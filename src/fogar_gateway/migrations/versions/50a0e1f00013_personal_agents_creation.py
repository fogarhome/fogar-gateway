"""personal agents: how the creation is going

Lo que hace falta para crear el agente en OpenClaw y reintentar sin adoptar nunca uno ajeno:
`model` (el elegido; NULL = el que tenga OpenClaw por defecto al crearlo), `workspace` (la
carpeta, con un sufijo al azar, que lo distingue de uno ajeno; NULL = nunca se escribió), `ready_at` (la
primera vez que estuvo listo) y `reason` (por qué está parado).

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


def upgrade() -> None:
    op.add_column('personal_agents', sa.Column('model', AutoString(), nullable=True))
    op.add_column('personal_agents', sa.Column('reason', AutoString(), nullable=True))
    op.add_column('personal_agents', sa.Column('workspace', AutoString(), nullable=True))
    op.add_column('personal_agents', sa.Column('ready_at', UTCDateTime(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('personal_agents') as batch_op:
        batch_op.drop_column('ready_at')
        batch_op.drop_column('workspace')
        batch_op.drop_column('reason')
        batch_op.drop_column('model')
