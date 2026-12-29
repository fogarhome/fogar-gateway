"""login failures

El freno de intentos de cada cuenta que existe (`users.failed_logins`, `login_blocked_until`): antes
vivía solo en memoria y un reinicio lo ponía a cero. Lo de una IP o un nombre que no existe sigue en
memoria (lo tecleado como usuario puede ser una contraseña: no se guarda). Bajar quita las columnas.

Revision ID: 50a0e1f00020
Revises: 50a0e1f00019
Create Date: 2026-12-27
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlmodel.sql.sqltypes import UTCDateTime

revision: str = '50a0e1f00020'
down_revision: Union[str, None] = '50a0e1f00019'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('users') as batch_op:
        batch_op.add_column(sa.Column('failed_logins', sa.Integer(), nullable=False, server_default='0'))
        batch_op.add_column(sa.Column('login_blocked_until', UTCDateTime(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('users') as batch_op:
        batch_op.drop_column('login_blocked_until')
        batch_op.drop_column('failed_logins')
