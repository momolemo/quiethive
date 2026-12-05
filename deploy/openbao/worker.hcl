# Worker : lit les secrets d'équipement, rien d'autre.
path "kv/data/tenants/+/switches/*" {
  capabilities = ["read"]
}
