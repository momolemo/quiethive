"""Calendrier scolaire officiel : périodes publiques, académie de la collectivité, choix par établissement

Revision ID: 0003
Revises: 0002
"""
import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

PLATEFORME = "current_setting('app.platform', true) = 'on'"


def upgrade() -> None:
    op.create_table(
        "periode_officielle",
        sa.Column("source", sa.String(10), nullable=False),
        sa.Column("cle", sa.String(60), nullable=False),
        sa.Column("debut", sa.Date(), nullable=False),
        sa.Column("libelle", sa.String(200), nullable=False),
        sa.Column("fin", sa.Date(), nullable=False),
        sa.Column("zone", sa.String(60), nullable=False, server_default=""),
        sa.PrimaryKeyConstraint("source", "cle", "debut", "libelle"),
    )
    op.create_table(
        "source_externe",
        sa.Column("nom", sa.String(20), primary_key=True),
        sa.Column("essai_at", sa.DateTime(timezone=True)),
        sa.Column("ok_at", sa.DateTime(timezone=True)),
        sa.Column("nb", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("erreur", sa.Text(), nullable=False, server_default=""),
    )
    for t in ("periode_officielle", "source_externe"):
        op.execute(f"ALTER TABLE {t} ENABLE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY lecture ON {t} FOR SELECT USING (true)")
        op.execute(f"CREATE POLICY ecriture_plateforme ON {t} FOR ALL USING ({PLATEFORME}) WITH CHECK ({PLATEFORME})")
    op.add_column("tenant", sa.Column("academie", sa.String(60), nullable=False, server_default=""))
    op.add_column("tenant", sa.Column("feries_zone", sa.String(40), nullable=False, server_default=""))
    op.add_column("etablissement", sa.Column("calendrier_officiel", sa.Boolean(), nullable=False,
                                             server_default=sa.text("true")))


def downgrade() -> None:
    op.drop_column("etablissement", "calendrier_officiel")
    op.drop_column("tenant", "feries_zone")
    op.drop_column("tenant", "academie")
    op.drop_table("source_externe")
    op.drop_table("periode_officielle")
