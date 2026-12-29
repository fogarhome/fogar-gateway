"""conversations.deleting_at: conversaciones que se están eliminando

Con fecha, la conversación sigue cerrada a mensajes tras un reinicio, hasta que repetir el DELETE
confirme que OpenClaw borró su sesión. Bajar quita la columna: las que quedaran a medias se reabren.

Revision ID: 50a0e1f00019
Revises: 50a0e1f00018
Create Date: 2026-12-28
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlmodel.sql.sqltypes import UTCDateTime

revision: str = '50a0e1f00019'
down_revision: Union[str, None] = '50a0e1f00018'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('conversations', sa.Column('deleting_at', UTCDateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column('conversations', 'deleting_at')
