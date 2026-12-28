"""personal_agents: agentes comunes creados por Fogar (`shared`), su nombre y lo que puede usar cada uno

Los que ya hay siguen igual: `tools` NULL es la lista de siempre.

Revision ID: 50a0e1f00016
Revises: 50a0e1f00015
Create Date: 2026-12-28
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlmodel.sql.sqltypes import AutoString

revision: str = '50a0e1f00016'
down_revision: Union[str, None] = '50a0e1f00015'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('personal_agents', sa.Column('shared', sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column('personal_agents', sa.Column('name', AutoString(), nullable=True))
    op.add_column('personal_agents', sa.Column('tools', AutoString(), nullable=True))


def downgrade() -> None:
    # Una fila común queda sin dueño: para la versión de antes es de nadie, y nadie la usa.
    with op.batch_alter_table('personal_agents') as batch_op:
        batch_op.drop_column('tools')
        batch_op.drop_column('name')
        batch_op.drop_column('shared')
