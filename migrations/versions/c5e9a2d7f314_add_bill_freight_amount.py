"""add freight amount to bills

Revision ID: c5e9a2d7f314
Revises: b4d8f27a6c19
Create Date: 2026-12-22 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'c5e9a2d7f314'
down_revision: Union[str, Sequence[str], None] = 'b4d8f27a6c19'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('bills', sa.Column('freight_amount', sa.Numeric(14, 2), server_default='0', nullable=False))


def downgrade() -> None:
    op.drop_column('bills', 'freight_amount')
