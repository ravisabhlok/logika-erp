"""add dispatch date/comments to sales orders and supplier confirmed date to PO lines

Revision ID: d8b1f4c6e235
Revises: c5e9a2d7f314
Create Date: 2026-12-28 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd8b1f4c6e235'
down_revision: Union[str, Sequence[str], None] = 'c5e9a2d7f314'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('sales_orders', sa.Column('ready_for_dispatch_date', sa.DateTime(), nullable=True))
    op.add_column('sales_orders', sa.Column('dispatch_comments', sa.Text(), nullable=True))
    op.add_column('purchase_order_items', sa.Column('supplier_confirmed_date', sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column('purchase_order_items', 'supplier_confirmed_date')
    op.drop_column('sales_orders', 'dispatch_comments')
    op.drop_column('sales_orders', 'ready_for_dispatch_date')
