"""users.purge_at y personal_agents.purge_at: personas y agentes de baja, aún recuperables

Con fecha, ya no entran ni contestan, y ese día se borra lo suyo. Bajar quita las columnas: las personas
de baja quedan desactivadas, y sus agentes, parados con su motivo (`removing` o `removed`).

Revision ID: 50a0e1f00022
Revises: 50a0e1f00021
Create Date: 2026-12-30
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlmodel.sql.sqltypes import UTCDateTime

revision: str = '50a0e1f00022'
down_revision: Union[str, None] = '50a0e1f00021'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('users', sa.Column('purge_at', UTCDateTime(), nullable=True))
    op.add_column('personal_agents', sa.Column('purge_at', UTCDateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column('personal_agents', 'purge_at')
    op.drop_column('users', 'purge_at')
