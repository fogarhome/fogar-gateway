"""ha control: ha_entity_policies, home_actions

Controlar la casa (I3, #464): el ajuste por entidad que pone un admin (`all_delicate` o
`blocked`; sin fila manda el catálogo) y el registro de las órdenes que llegan a la política.
Las dos nacen vacías. Sus FK a `clients` y `users` ponen NULL al borrar: el registro sobrevive
a quien lo hizo, y `actor` / `updated_by_actor` (`machine` o `device`, nunca NULL) siguen
diciendo si fue la máquina o un aparato que ya no existe.

Revision ID: 50a0e1f00006
Revises: 50a0e1f00005
Create Date: 2026-12-01
"""
from typing import Sequence, Union

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = '50a0e1f00006'
down_revision: Union[str, None] = '50a0e1f00005'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'ha_entity_policies',
        sa.Column('home_id', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('entity_id', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('mode', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('updated_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
        sa.Column('updated_by_actor', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('updated_by_client_id', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.ForeignKeyConstraint(['home_id'], ['homes.id']),
        sa.ForeignKeyConstraint(['updated_by_client_id'], ['clients.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('home_id', 'entity_id'),
    )
    op.create_table(
        'home_actions',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('home_id', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
        sa.Column('actor', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('client_id', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('user_id', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('entity_id', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('action', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('outcome', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('reason', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.ForeignKeyConstraint(['home_id'], ['homes.id']),
        sa.ForeignKeyConstraint(['client_id'], ['clients.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_home_actions_at'), 'home_actions', ['at'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_home_actions_at'), table_name='home_actions')
    op.drop_table('home_actions')
    op.drop_table('ha_entity_policies')
