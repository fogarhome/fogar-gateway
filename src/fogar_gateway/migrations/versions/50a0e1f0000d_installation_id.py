"""installation id: clients.installation_id

El identificador opaco que una instalación (un navegador, un Mac) manda en `POST /auth/login` para
volver a su mismo aparato en vez de crear otro. NULL en las filas de antes y en quien no lo manda;
único por persona (en SQLite los NULL no chocan entre sí).

Revision ID: 50a0e1f0000d
Revises: 50a0e1f0000c
Create Date: 2026-12-23
"""
from typing import Sequence, Union

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = '50a0e1f0000d'
down_revision: Union[str, None] = '50a0e1f0000c'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        'clients', sa.Column('installation_id', sqlmodel.sql.sqltypes.AutoString(), nullable=True)
    )
    op.create_index(
        'uq_clients_user_installation', 'clients', ['user_id', 'installation_id'], unique=True
    )


def downgrade() -> None:
    # La versión de antes no espera un aparato de avisos retirado (cerrar sesión lo quitaba).
    for table in ('homes', 'memberships'):
        op.execute(
            f"UPDATE {table} SET notify_client_id = NULL WHERE notify_client_id IN "
            "(SELECT id FROM clients WHERE retired_at IS NOT NULL)"
        )
    op.drop_index('uq_clients_user_installation', table_name='clients')
    with op.batch_alter_table('clients') as batch_op:
        batch_op.drop_column('installation_id')
