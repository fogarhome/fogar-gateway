"""vocabulary: vocabulary_terms, vocabulary_replacements

Per-person and per-household speech vocabulary (G1): the words the transcriber should expect
and the replacement rules it applies. `user_id` NULL = the household's. Personal data: the
tables hold the text, nothing else ever does. `term_key`/`from_key` are the case-folded text a
duplicate is judged by; the unique index uses `coalesce(user_id, '')` because NULLs never
collide in SQLite. `ON DELETE CASCADE` on the person and the home: deleting either deletes
their vocabulary. Both tables start empty.

Revision ID: 50a0e1f0000b
Revises: 50a0e1f0000a
Create Date: 2026-12-15
"""
from typing import Sequence, Union

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = '50a0e1f0000b'
down_revision: Union[str, None] = '50a0e1f0000a'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'vocabulary_terms',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('home_id', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('user_id', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('term', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('term_key', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('source', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('hits', sa.Integer(), nullable=False),
        sa.Column('created_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
        sa.Column('last_used_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=True),
        sa.CheckConstraint("source IN ('manual', 'learned')", name='ck_vocabulary_terms_source'),
        sa.ForeignKeyConstraint(['home_id'], ['homes.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_vocabulary_terms_home_id', 'vocabulary_terms', ['home_id'])
    op.create_index('ix_vocabulary_terms_user_id', 'vocabulary_terms', ['user_id'])
    op.create_index(
        'uq_vocabulary_terms_owner_key', 'vocabulary_terms',
        ['home_id', sa.text("coalesce(user_id, '')"), 'term_key'], unique=True,
    )
    op.create_table(
        'vocabulary_replacements',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('home_id', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('user_id', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('from_text', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('from_key', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('to_text', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('source', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('undo_count', sa.Integer(), nullable=False),
        sa.Column('created_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
        sa.Column('last_used_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=True),
        sa.CheckConstraint(
            "source IN ('manual', 'learned')", name='ck_vocabulary_replacements_source'
        ),
        sa.ForeignKeyConstraint(['home_id'], ['homes.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_vocabulary_replacements_home_id', 'vocabulary_replacements', ['home_id'])
    op.create_index('ix_vocabulary_replacements_user_id', 'vocabulary_replacements', ['user_id'])
    op.create_index(
        'uq_vocabulary_replacements_owner_key', 'vocabulary_replacements',
        ['home_id', sa.text("coalesce(user_id, '')"), 'from_key'], unique=True,
    )


def downgrade() -> None:
    op.drop_table('vocabulary_replacements')
    op.drop_table('vocabulary_terms')
