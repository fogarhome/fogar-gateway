"""gateway identity: gateway_identity

El identificador fijo del gateway (#472): una tabla de una sola fila con `gateway_id`, un UUID
que se genera aquí, al subir, y ya no cambia. Lo publican `/.well-known/fogar-gateway` y el TXT
del anuncio mDNS; Home Assistant lo usa de `unique_id`. Bajar de versión quita la tabla y con
ella el identificador: volver a subir genera otro (HA vería un gateway nuevo).

Revision ID: 50a0e1f00007
Revises: 50a0e1f00006
Create Date: 2026-12-03
"""
import uuid
from datetime import UTC, datetime
from typing import Sequence, Union

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = '50a0e1f00007'
down_revision: Union[str, None] = '50a0e1f00006'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    table = op.create_table(
        'gateway_identity',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('gateway_id', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('created_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
        sa.CheckConstraint('id = 1', name='ck_gateway_identity_single_row'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.bulk_insert(table, [
        {'id': 1, 'gateway_id': str(uuid.uuid4()), 'created_at': datetime.now(UTC)},
    ])


def downgrade() -> None:
    op.drop_table('gateway_identity')
