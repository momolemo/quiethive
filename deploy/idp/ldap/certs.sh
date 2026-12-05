#!/bin/sh
# Autorité et certificat LDAPS de test (l'image fournit un certificat expiré). Générés une fois dans le volume.
# Les fichiers intermédiaires (clé de l'autorité, demande) restent dans le /tmp jetable du conteneur.
set -eu
[ -s /certs/ldap.crt ] && { echo "certificats présents"; exit 0; }
T=$(mktemp -d)
openssl req -x509 -newkey rsa:2048 -nodes -keyout "$T/ca.key" -out /certs/ca.crt -days 3650 \
  -subj "/CN=Autorite de test QuietHive" 2>/dev/null
openssl req -newkey rsa:2048 -nodes -keyout /certs/ldap.key -out "$T/ldap.csr" -subj "/CN=openldap" 2>/dev/null
printf "subjectAltName=DNS:openldap\nextendedKeyUsage=serverAuth\n" > "$T/ext"
openssl x509 -req -in "$T/ldap.csr" -CA /certs/ca.crt -CAkey "$T/ca.key" -CAcreateserial -CAserial "$T/ca.srl" \
  -out /certs/ldap.crt -days 825 -extfile "$T/ext" 2>/dev/null
cp /container/service/slapd/assets/certs/dhparam.pem /certs/
chmod 644 /certs/ldap.crt /certs/ca.crt /certs/dhparam.pem /certs/ldap.key
echo "certificats LDAPS de test générés"
