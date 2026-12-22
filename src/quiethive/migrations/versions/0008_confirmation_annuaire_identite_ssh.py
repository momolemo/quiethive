"""Accès des comptes d'annuaire à confirmer ; identité SSH des équipements

Les comptes d'annuaire existants sont réputés confirmés au moment de la mise à jour : personne n'est déconnecté
et aucun jeton ne s'arrête ce jour-là, les délais courent à partir d'ici.

Revision ID: 0008
Revises: 0007
"""
import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("utilisateur", sa.Column("annuaire_ok_at", sa.DateTime(timezone=True)))
    op.add_column("utilisateur", sa.Column("annuaire_refus_at", sa.DateTime(timezone=True)))
    op.execute("UPDATE utilisateur u SET annuaire_ok_at = now() FROM auth_provider p "
               "WHERE p.id = u.provider_id AND p.type <> 'local'")
    op.add_column("equipement", sa.Column("cle_ssh", sa.Text(), nullable=False, server_default=""))
    op.add_column("equipement", sa.Column("cle_ssh_refusee", sa.Text(), nullable=False, server_default=""))


def downgrade() -> None:
    op.drop_column("equipement", "cle_ssh_refusee")
    op.drop_column("equipement", "cle_ssh")
    op.drop_column("utilisateur", "annuaire_refus_at")
    op.drop_column("utilisateur", "annuaire_ok_at")
