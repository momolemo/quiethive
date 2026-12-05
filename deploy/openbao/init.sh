#!/bin/sh
# Initialise, descelle et configure OpenBao pour l'installation autonome. Idempotent : relancé à chaque démarrage.
# La clé de descellement et le jeton racine restent dans le volume bao-init, monté uniquement ici.
# En production partagée : clés réparties entre opérateurs (key-shares/threshold) ou descellement automatique (KMS).
set -eu
export BAO_ADDR=${BAO_ADDR:-http://openbao:8200}
INIT=/bao-init/init.txt
i=0
until bao status -format=json >/dev/null 2>&1 || [ $? -eq 2 ]; do
  i=$((i+1)); [ $i -gt 60 ] && { echo "OpenBao injoignable"; exit 1; }; sleep 1
done
if bao status 2>/dev/null | grep -q 'Initialized *false'; then
  echo "Initialisation d'OpenBao"
  bao operator init -key-shares=1 -key-threshold=1 > "$INIT"
  chmod 600 "$INIT"
fi
KEY=$(sed -n 's/^Unseal Key 1: //p' "$INIT")
ROOT=$(sed -n 's/^Initial Root Token: //p' "$INIT")
if bao status 2>/dev/null | grep -q 'Sealed *true'; then
  echo "Descellement"
  bao operator unseal "$KEY" >/dev/null
fi
i=0
until bao status 2>/dev/null | grep -q 'HA Mode *active'; do
  i=$((i+1)); [ $i -gt 60 ] && break; sleep 1
done
export BAO_TOKEN="$ROOT"
bao secrets list | grep -q '^kv/' || bao secrets enable -path=kv -version=2 kv
bao secrets list | grep -q '^transit/' || bao secrets enable transit
bao read transit/keys/totp >/dev/null 2>&1 || bao write -f transit/keys/totp >/dev/null
bao auth list | grep -q '^approle/' || bao auth enable approle
bao policy write quiethive-web /policies/web.hcl >/dev/null
bao policy write quiethive-worker /policies/worker.hcl >/dev/null
for r in web worker; do
  bao write auth/approle/role/quiethive-$r token_policies=quiethive-$r token_ttl=1h token_max_ttl=4h \
    secret_id_ttl=0 secret_id_num_uses=0 >/dev/null
  mkdir -p /out/$r
  if [ ! -s /out/$r/secret_id ]; then
    bao read -field=role_id auth/approle/role/quiethive-$r/role-id > /out/$r/role_id
    bao write -f -field=secret_id auth/approle/role/quiethive-$r/secret-id > /out/$r/secret_id
  fi
  chown -R 10001:10001 /out/$r; chmod 400 /out/$r/role_id /out/$r/secret_id
done
echo "OpenBao prêt"
touch /tmp/pret
# Veille : si OpenBao redémarre (scellé), on le descelle à nouveau.
while true; do
  sleep 15
  if bao status 2>/dev/null | grep -q 'Sealed *true'; then
    echo "OpenBao scellé : descellement"; bao operator unseal "$KEY" >/dev/null || true
  fi
done
