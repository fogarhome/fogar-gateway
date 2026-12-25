"""person agents: memberships.allowed_agents

Los agentes que puede usar cada persona (lista JSON; NULL = todos). NULL en quien ya está: nadie
pierde nada al actualizar.

Revision ID: 50a0e1f0000e
Revises: 50a0e1f0000d
Create Date: 2026-12-25
"""
from typing import Sequence, Union

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = '50a0e1f0000e'
down_revision: Union[str, None] = '50a0e1f0000d'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        'memberships', sa.Column('allowed_agents', sqlmodel.sql.sqltypes.AutoString(), nullable=True)
    )


def downgrade() -> None:
    # La versión de antes no sabe limitar a una persona: quien tenga límite vuelve a tener todos.
    with op.batch_alter_table('memberships') as batch_op:
        batch_op.drop_column('allowed_agents')
