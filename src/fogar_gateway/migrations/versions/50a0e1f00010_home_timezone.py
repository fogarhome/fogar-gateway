"""home timezone: homes.timezone

La zona horaria del hogar (nombre IANA). NULL = sin elegir: el día de las conversaciones sigue
con la hora del servidor.

Revision ID: 50a0e1f00010
Revises: 50a0e1f0000e
Create Date: 2026-12-25
"""
from typing import Sequence, Union

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = '50a0e1f00010'
down_revision: Union[str, None] = '50a0e1f0000e'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('homes', sa.Column('timezone', sqlmodel.sql.sqltypes.AutoString(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('homes') as batch_op:
        batch_op.drop_column('timezone')
