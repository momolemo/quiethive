#!/bin/sh
# Crée .env avec des secrets aléatoires (une seule fois).
# Usage : deploy/gen-env.sh <domaine> [adresse du serveur]
#   <domaine> : chaque collectivité est servie sur <slug>.<domaine>, la plateforme sur admin.<domaine>.
set -eu
cd "$(dirname "$0")/.."
[ -f .env ] && { echo ".env existe déjà : rien à faire"; exit 0; }
r() { head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n'; }
DOMAINE=${1:-quiethive.localhost}
SITE=${2:-$(hostname -I 2>/dev/null | awk '{print $1}')}
umask 077
cat > .env <<ENV
QH_DOMAIN=${DOMAINE}
QH_SITE=${SITE:-localhost}
POSTGRES_PASSWORD=$(r)
QH_APP_PASSWORD=$(r)
QH_SECRET_KEY=$(r)
# QH_TLS=internal (autorité interne de Caddy) ou un courriel pour Let's Encrypt avec un nom de domaine public
QH_TLS=internal
SMTP_HOST=
SMTP_FROM=quiethive@localhost
ENV
echo ".env créé : https://<collectivité>.${DOMAINE}, administration https://admin.${DOMAINE}"
