"""tool settings: device_disabled_tools, tool_families

Lo que un admin decide de las herramientas de los aparatos: cuáles desactiva (una fila por
aparato y herramienta; sin fila, activa) y qué aparato del hogar tiene cada familia del hogar
(`tv`), elegido por un admin o el primero que la declaró, ahora guardado para que sobreviva a
reinicios. Las dos nacen vacías: tras subir, la primera tele que declare `tv` la toma y queda
guardada. Una familia con `client_id` NULL está vacante (perdió su dueño): nadie la toma hasta que
un admin la asigne. `ON DELETE CASCADE` en el hogar y en el aparato de las desactivadas;
`SET NULL` en el aparato de una familia (sigue vacante).

Revision ID: 50a0e1f0000a
Revises: 50a0e1f00009
Create Date: 2026-12-04
"""
from typing import Sequence, Union

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = '50a0e1f0000a'
down_revision: Union[str, None] = '50a0e1f00009'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'device_disabled_tools',
        sa.Column('client_id', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('tool', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('disabled_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(['client_id'], ['clients.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('client_id', 'tool'),
    )
    op.create_table(
        'tool_families',
        sa.Column('home_id', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('family', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('client_id', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('assigned', sa.Boolean(), nullable=False),
        sa.Column('updated_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(['client_id'], ['clients.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['home_id'], ['homes.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('home_id', 'family'),
    )


def downgrade() -> None:
    op.drop_table('tool_families')
    op.drop_table('device_disabled_tools')
