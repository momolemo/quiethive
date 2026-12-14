"""Code court des salles (affiches QR), sessions longues « rester connecté sur cet appareil »

Revision ID: 0004
Revises: 0003
"""
import secrets

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"


def upgrade() -> None:
    op.add_column("salle", sa.Column("code", sa.String(12), nullable=True))
    conn = op.get_bind()
    vus: set[tuple] = set()
    for sid, tid in conn.execute(sa.text("SELECT id, tenant_id FROM salle")).all():
        while True:
            code = "".join(secrets.choice(ALPHABET) for _ in range(6))
            if (tid, code) not in vus:
                break
        vus.add((tid, code))
        conn.execute(sa.text("UPDATE salle SET code = :c WHERE id = :i"), {"c": code, "i": sid})
    op.alter_column("salle", "code", nullable=False)
    op.create_unique_constraint("uq_salle_tenant_code", "salle", ["tenant_id", "code"])
    op.add_column("tenant", sa.Column("session_appareil_j", sa.Integer(), nullable=False, server_default="30"))
    op.add_column("web_session", sa.Column("expire_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("web_session", "expire_at")
    op.drop_column("tenant", "session_appareil_j")
    op.drop_constraint("uq_salle_tenant_code", "salle")
    op.drop_column("salle", "code")
