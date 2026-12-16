"""vocabulary_candidates

Counters for the corrections a person makes (G2): the transcriber proposes `heard` → `term`, the
gateway counts how often and learns it at the threshold (a term at 2, a rule at 3). Personal
data like the rest of the vocabulary: the table holds the texts, nothing else ever does.
`blocked_until` is set when a learned rule was undone twice. `ON DELETE CASCADE` on the person
and the home. The table starts empty.

Revision ID: 50a0e1f0000c
Revises: 50a0e1f0000b
Create Date: 2026-12-15
"""
from typing import Sequence, Union

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = '50a0e1f0000c'
down_revision: Union[str, None] = '50a0e1f0000b'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'vocabulary_candidates',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('home_id', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('user_id', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('kind', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('heard', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('heard_key', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('term', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('term_key', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('count', sa.Integer(), nullable=False),
        sa.Column('first_seen', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
        sa.Column('last_seen', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
        sa.Column('blocked_until', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=True),
        sa.CheckConstraint(
            "kind IN ('vocabulary', 'replacement')", name='ck_vocabulary_candidates_kind'
        ),
        sa.ForeignKeyConstraint(['home_id'], ['homes.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint(
            'home_id', 'user_id', 'kind', 'heard_key', 'term_key',
            name='uq_vocabulary_candidates_key',
        ),
    )
    op.create_index('ix_vocabulary_candidates_home_id', 'vocabulary_candidates', ['home_id'])
    op.create_index('ix_vocabulary_candidates_user_id', 'vocabulary_candidates', ['user_id'])


def downgrade() -> None:
    op.drop_table('vocabulary_candidates')
