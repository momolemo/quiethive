# Processus web : écrit les secrets d'équipement sans pouvoir les relire.
path "kv/data/tenants/+/switches/*" {
  capabilities = ["create", "update"]
}
# Secrets des fournisseurs d'authentification (bind LDAP, secret client OIDC) : le web s'en sert pour authentifier.
path "kv/data/tenants/+/auth/*" {
  capabilities = ["create", "update", "read"]
}
path "kv/metadata/tenants/*" {
  capabilities = ["delete"]
}
# Secrets TOTP chiffrés par Transit : la base ne contient que du chiffré.
path "transit/encrypt/totp" {
  capabilities = ["update"]
}
path "transit/decrypt/totp" {
  capabilities = ["update"]
}
