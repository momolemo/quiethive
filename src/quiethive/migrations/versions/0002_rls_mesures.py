"""Row Level Security, rôle applicatif, table Mesure partitionnée

Revision ID: 0002
Revises: 0001
"""
import os

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

TENANT_TABLES = [
    "auth_provider", "etablissement", "utilisateur", "groupe_utilisateurs", "groupe_utilisateurs_membre",
    "salle", "groupe_salles", "groupe_salles_membre", "droit", "plage_autorisee", "fermeture",
    "creneau", "demande", "equipement", "borne", "salle_borne", "bail", "tache", "journal", "alerte",
    "jeton_api", "agregat_jour",
]
CUR = "NULLIF(current_setting('app.tenant_id', true), '')::uuid"


def upgrade() -> None:
    app_role = os.environ.get("QH_APP_ROLE", "quiethive_app")
    for t in TENANT_TABLES:
        op.execute(f"ALTER TABLE {t} ENABLE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY tenant_isolation ON {t} USING (tenant_id = {CUR}) WITH CHECK (tenant_id = {CUR})")

    # Profils : ceux de la plateforme (tenant_id NULL) sont visibles par tous,
    # mais seul un admin plateforme (app.platform = on) peut les écrire.
    op.execute("ALTER TABLE profil_constructeur ENABLE ROW LEVEL SECURITY")
    op.execute(f"""CREATE POLICY profil_lecture ON profil_constructeur FOR SELECT
        USING (tenant_id IS NULL OR tenant_id = {CUR} OR current_setting('app.platform', true) = 'on')""")
    op.execute(f"""CREATE POLICY profil_ecriture ON profil_constructeur FOR ALL
        USING (tenant_id = {CUR} OR (current_setting('app.platform', true) = 'on' AND tenant_id IS NULL))
        WITH CHECK (tenant_id = {CUR} OR (current_setting('app.platform', true) = 'on' AND tenant_id IS NULL))""")

    op.execute(f"""
        CREATE TABLE mesure (
            tenant_id uuid NOT NULL DEFAULT {CUR},
            borne_id uuid NOT NULL,
            ts timestamptz NOT NULL,
            clients integer,
            puissance_w double precision
        ) PARTITION BY RANGE (ts)""")
    op.execute("CREATE INDEX ix_mesure_borne_ts ON mesure (borne_id, ts)")
    op.execute("ALTER TABLE mesure ENABLE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY tenant_isolation ON mesure USING (tenant_id = {CUR}) WITH CHECK (tenant_id = {CUR})")
    op.execute("""
        CREATE OR REPLACE FUNCTION qh_ensure_mesure_partition(d date) RETURNS void
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
        DECLARE
            start date := date_trunc('month', d)::date;
            stop date := (date_trunc('month', d) + interval '1 month')::date;
            name text := 'mesure_' || to_char(start, 'YYYY_MM');
        BEGIN
            IF to_regclass(name) IS NULL THEN
                EXECUTE format('CREATE TABLE %I PARTITION OF mesure FOR VALUES FROM (%L) TO (%L)', name, start, stop);
            END IF;
        END $$""")
    op.execute("""
        CREATE OR REPLACE FUNCTION qh_drop_old_mesure_partitions(keep_months int) RETURNS int
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
        DECLARE r record; n int := 0;
        BEGIN
            FOR r IN SELECT c.relname FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid
                     JOIN pg_class p ON p.oid = i.inhparent WHERE p.relname = 'mesure' LOOP
                IF to_date(substring(r.relname from 8), 'YYYY_MM')
                   < (date_trunc('month', now()) - make_interval(months => keep_months))::date THEN
                    EXECUTE format('DROP TABLE %I', r.relname); n := n + 1;
                END IF;
            END LOOP;
            RETURN n;
        END $$""")
    op.execute("SELECT qh_ensure_mesure_partition(now()::date)")
    op.execute("SELECT qh_ensure_mesure_partition((now() + interval '1 month')::date)")

    op.execute(f"""
        DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{app_role}') THEN
            EXECUTE 'GRANT USAGE ON SCHEMA public TO {app_role}';
            EXECUTE 'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {app_role}';
            EXECUTE 'GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {app_role}';
            EXECUTE 'GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA public TO {app_role}';
            EXECUTE 'ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {app_role}';
            EXECUTE 'ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO {app_role}';
            EXECUTE 'REVOKE ALL ON alembic_version FROM {app_role}';
          END IF;
        END $$""")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS mesure CASCADE")
    op.execute("DROP FUNCTION IF EXISTS qh_ensure_mesure_partition(date)")
    op.execute("DROP FUNCTION IF EXISTS qh_drop_old_mesure_partitions(int)")
    for t in TENANT_TABLES:
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {t}")
        op.execute(f"ALTER TABLE {t} DISABLE ROW LEVEL SECURITY")
    op.execute("DROP POLICY IF EXISTS profil_lecture ON profil_constructeur")
    op.execute("DROP POLICY IF EXISTS profil_ecriture ON profil_constructeur")
