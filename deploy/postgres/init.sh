#!/bin/sh
# Rôle applicatif soumis à la sécurité au niveau des lignes (RLS) : ni superutilisateur, ni BYPASSRLS.
set -eu
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<SQL
CREATE ROLE ${QH_APP_ROLE:-quiethive_app} LOGIN PASSWORD '${QH_APP_PASSWORD}' NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
GRANT CONNECT ON DATABASE ${POSTGRES_DB} TO ${QH_APP_ROLE:-quiethive_app};
SQL
