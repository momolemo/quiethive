"""Droits temporaires (remplaçants) : période de validité d'un droit

Revision ID: 0005
Revises: 0004
"""
import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("droit", sa.Column("debut", sa.Date(), nullable=True))
    op.add_column("droit", sa.Column("fin", sa.Date(), nullable=True))
    op.add_column("droit", sa.Column("motif", sa.String(200), nullable=False, server_default=""))
    op.create_index("ix_droit_fin", "droit", ["fin"], postgresql_where=sa.text("fin IS NOT NULL"))


def downgrade() -> None:
    op.drop_index("ix_droit_fin", "droit")
    op.drop_column("droit", "motif")
    op.drop_column("droit", "fin")
    op.drop_column("droit", "debut")
