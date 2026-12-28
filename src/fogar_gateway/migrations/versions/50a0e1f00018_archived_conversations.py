"""conversations.archived_at: conversaciones archivadas (solo en Fogar, OpenClaw no se entera)

NULL = en la lista. Bajar quita la columna: las archivadas vuelven a la lista.

Revision ID: 50a0e1f00018
Revises: 50a0e1f00017
Create Date: 2026-12-28
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlmodel.sql.sqltypes import UTCDateTime

revision: str = '50a0e1f00018'
down_revision: Union[str, None] = '50a0e1f00017'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('conversations', sa.Column('archived_at', UTCDateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column('conversations', 'archived_at')
