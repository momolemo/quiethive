"""Agrégats déjà calculés : délai normal d'extinction en fin de plage (2 min) plus compté hors horaires

Un total d'au plus 120 s dans la journée ne contient que des dépassements d'au plus 120 s : la règle appliquée
depuis la 1.1.1 (stats.TOLERANCE_S) les compte pour zéro. Le journal, lui, n'est pas modifié.

Revision ID: 0007
Revises: 0006
"""
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("UPDATE agregat_jour SET hors_plage_s = 0 WHERE hors_plage_s BETWEEN 1 AND 120")


def downgrade() -> None:
    pass        # recalculable depuis le journal
