"""password chosen by each person

`users.must_change_password`: NULL = la eligió la persona; `at_login` = la puso otra (alta, la máquina) y
la persona elige la suya al entrar; `from_device` = una de antes de esta versión en una cuenta que ya
se usaba: la cambia desde una sesión abierta suya o se recupera con la CLI, porque quien la puso podría
adelantarse y ahí ya hay cosas suyas.

Al subir: sin ningún aparato personal (tampoco retirado), `at_login`; con alguno, `from_device`. También
quien ya la cambió con `PUT /auth/me/password` (5.38, #649): quien conocía la de antes pudo «cambiarla»
por la misma haciéndose pasar por ella, y la auditoría no lo distingue. Las sesiones abiertas no cambian. Bajar quita la
columna: cada contraseña vuelve a valer como antes.

Revision ID: 50a0e1f00019
Revises: 50a0e1f00018
Create Date: 2026-12-27
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlmodel.sql.sqltypes import AutoString

revision: str = '50a0e1f00019'
down_revision: Union[str, Sequence[str], None] = '50a0e1f00018'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('users') as batch_op:
        batch_op.add_column(sa.Column('must_change_password', AutoString(), nullable=True))
        batch_op.create_check_constraint(
            'ck_users_must_change_password', "must_change_password IN ('at_login', 'from_device')"
        )
    op.execute(
        "UPDATE users SET must_change_password = CASE WHEN EXISTS "
        "(SELECT 1 FROM clients WHERE clients.user_id = users.id) THEN 'from_device' ELSE 'at_login' END"
    )


def downgrade() -> None:
    with op.batch_alter_table('users') as batch_op:
        batch_op.drop_constraint('ck_users_must_change_password', type_='check')
        batch_op.drop_column('must_change_password')
