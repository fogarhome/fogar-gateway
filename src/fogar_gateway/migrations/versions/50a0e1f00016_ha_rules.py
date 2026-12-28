"""ha_rules: qué no puede tocar en la casa cada persona o cada rol

Empieza vacía: nadie pierde nada al subir. Bajar quita la tabla y, con ella, todas las prohibiciones.

Revision ID: 50a0e1f00016
Revises: 50a0e1f00015
Create Date: 2026-12-28
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlmodel.sql.sqltypes import AutoString, UTCDateTime

revision: str = '50a0e1f00016'
down_revision: Union[str, None] = '50a0e1f00015'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'ha_rules',
        sa.Column('id', AutoString(), nullable=False),
        sa.Column('home_id', AutoString(), nullable=False),
        sa.Column('user_id', AutoString(), nullable=True),
        sa.Column('role_id', AutoString(), nullable=True),
        sa.Column('builtin', AutoString(), nullable=True),
        sa.Column('target', AutoString(), nullable=False),
        sa.Column('entity_id', AutoString(), nullable=True),
        sa.Column('registry_id', AutoString(), nullable=True),
        sa.Column('device_id', AutoString(), nullable=True),
        sa.Column('area_id', AutoString(), nullable=True),
        sa.Column('domain', AutoString(), nullable=True),
        sa.Column('effect', AutoString(), nullable=False),
        sa.Column('created_at', UTCDateTime(), nullable=False),
        sa.CheckConstraint(
            '(user_id IS NOT NULL) + (role_id IS NOT NULL) + (builtin IS NOT NULL) = 1', name='ck_ha_rules_subject'
        ),
        sa.CheckConstraint("builtin IN ('admin', 'member')", name='ck_ha_rules_builtin'),
        sa.ForeignKeyConstraint(['home_id'], ['homes.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['role_id'], ['roles.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    # Los NULL no chocan entre sí en un índice único: por eso `coalesce`.
    op.create_index(
        'uq_ha_rules_subject_target', 'ha_rules',
        ['home_id', sa.text("coalesce(user_id, role_id, builtin)"), 'target',
         sa.text("coalesce(registry_id, entity_id, device_id, area_id, '')"), sa.text("coalesce(domain, '')")],
        unique=True,
    )


def downgrade() -> None:
    op.drop_table('ha_rules')
