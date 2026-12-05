# OpenBao en un seul nœud, stockage intégré (Raft) : suffisant pour l'installation autonome.
storage "raft" {
  path    = "/openbao/file"
  node_id = "bao1"
}
listener "tcp" {
  address     = "0.0.0.0:8200"
  tls_disable = true   # réseau interne Compose uniquement ; activer TLS si le coffre est partagé
}
api_addr      = "http://openbao:8200"
cluster_addr  = "http://openbao:8201"
disable_mlock = true
ui            = false
