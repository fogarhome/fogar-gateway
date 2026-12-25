"""roles: los propios y los de serie ajustados; memberships.role_id

Nadie cambia al actualizar: sin filas en `roles`, dueño, admin y miembro valen lo de siempre.

Revision ID: 50a0e1f0000f
Revises: 50a0e1f0000e
Create Date: 2026-12-25
"""
from typing import Sequence, Union

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = '50a0e1f0000f'
down_revision: Union[str, None] = '50a0e1f0000e'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_text = sqlmodel.sql.sqltypes.AutoString


def upgrade() -> None:
    op.create_table(
        'roles',
        sa.Column('id', _text(), nullable=False),
        sa.Column('home_id', _text(), nullable=False),
        sa.Column('builtin', _text(), nullable=True),
        sa.Column('name', _text(), nullable=False),
        sa.Column('permissions', _text(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['home_id'], ['homes.id'], name='fk_roles_home_id_homes', ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('home_id', 'builtin', name='uq_roles_home_builtin'),
    )
    with op.batch_alter_table('memberships') as batch_op:
        batch_op.add_column(sa.Column('role_id', _text(), nullable=True))
        batch_op.create_foreign_key(
            'fk_memberships_role_id_roles', 'roles', ['role_id'], ['id'], ondelete='RESTRICT'
        )


def downgrade() -> None:
    # La versión de antes solo conoce los tres de serie: quien tenga uno propio queda como miembro.
    with op.batch_alter_table('memberships') as batch_op:
        batch_op.drop_constraint('fk_memberships_role_id_roles', type_='foreignkey')
        batch_op.drop_column('role_id')
    op.drop_table('roles')
