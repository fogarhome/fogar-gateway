"""ha_entity_policies.registry_id: a qué entidad de HA se le dio «Cotidiana»

Bajar quita las filas `everyday`: la versión de antes no conoce el modo y lo daría por bloqueado, y
para ella esas entidades ya son cotidianas.

Revision ID: 50a0e1f00015
Revises: 50a0e1f00014
Create Date: 2026-12-27
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlmodel.sql.sqltypes import AutoString

revision: str = '50a0e1f00015'
down_revision: Union[str, None] = '50a0e1f00014'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('ha_entity_policies', sa.Column('registry_id', AutoString(), nullable=True))


def downgrade() -> None:
    op.execute("DELETE FROM ha_entity_policies WHERE mode = 'everyday'")
    op.drop_column('ha_entity_policies', 'registry_id')
