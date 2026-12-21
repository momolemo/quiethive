# Architecture

```
navigateur ──HTTPS──> Caddy ──> web (FastAPI + Jinja/HTMX, API /api/v1) ──┐
                                                                          ├── PostgreSQL (RLS par collectivité)
            switchs / contrôleurs <──SNMP/SSH/REST── worker ──────────────┤
                 (VPN des collectivités)                                  └── OpenBao (KV v2 + Transit, AppRole)
```

## Deux processus, une image

`quiethive web` et `quiethive worker` viennent de la même image. Seul le worker parle aux équipements. Le code du
web ne les contacte jamais, mais Docker ne lui interdit pas le réseau : c'est à l'exploitant de réserver la route
vers les écoles au worker ([exploitation](exploitation.md#raccorder-de-vrais-equipements)).

## État voulu, puis réconciliation

Chaque minute, le worker calcule l'état voulu de chaque borne (demandes, créneaux avec pré-allumage, plages,
fermetures, tests) et corrige l'écart. Un clic déclenche un passage immédiat (`LISTEN`/`NOTIFY`). Après un
redémarrage de switch, les ports reviennent à leur configuration sauvegardée et la boucle les remet dans l'état
voulu ; c'est journalisé comme une correction automatique et compté dans les écarts corrigés.

Un seul passage à la fois par équipement, et il relit l'état voulu une fois son tour venu : un clic pendant un
passage n'est jamais annulé par lui. Une borne en échec (port faux, commande refusée) ouvre une alerte sans
empêcher les autres d'être pilotées. Une borne supprimée ou changée de port est éteinte une dernière fois à son
ancien emplacement.

## Plusieurs workers

Les workers se répartissent les switchs par baux (`SELECT … FOR UPDATE SKIP LOCKED`) ; la tâche de nuit
(partitions de mesures, agrégats, rétention) prend un verrou consultatif.

## Isolation

Sécurité au niveau des lignes de PostgreSQL (`app.tenant_id`), rôle applicatif sans `BYPASSRLS`. Les secrets
d'équipement sont dans OpenBao : le web les écrit sans pouvoir les relire, le worker les lit sans pouvoir les
écrire. Les secrets TOTP sont chiffrés par Transit.

## Drivers

Les drivers sont déclarés par points d'entrée Python (`quiethive.drivers`) : `snmp_rfc3621`, `ssh_profil`
(Netmiko + profil constructeur), `labsim_wlc` (contrôleur REST du labo). Ajouter un driver : voir
[Développement](developpement.md#structure).

## Pile technique

| Couche | Choix |
|---|---|
| Web | FastAPI, Uvicorn, Jinja2, HTMX ; Tabler 1.8 et Tabler Icons servis par l'application (aucun CDN) |
| Données | PostgreSQL 17, SQLAlchemy 2 (asynchrone, psycopg 3), Alembic |
| Secrets | OpenBao (KV v2, Transit, AppRole) |
| Équipements | pysnmp (SNMPv3), Netmiko (SSH), API REST des contrôleurs |
| Authentification | argon2, TOTP, ldap3, Authlib (OIDC) |
| Exploitation | Docker Compose, Caddy (TLS à la demande), métriques Prometheus |
