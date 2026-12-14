# Installation et démonstration

## Prérequis

Un serveur Linux avec Docker et Docker Compose, un nom de domaine dont tous les sous-domaines
(`*.<domaine>`) pointent vers le serveur, et une route du serveur vers le réseau des écoles (VPN des
collectivités) pour le pilotage des switchs.

## Installation autonome

```sh
git clone https://github.com/momolemo/quiethive.git && cd quiethive
deploy/gen-env.sh quiethive.exemple.fr  # crée .env avec des secrets aléatoires
docker compose up -d --build            # PostgreSQL, OpenBao, migrations, web, worker, Caddy
docker compose exec web quiethive create-platform-admin operateur
docker compose exec web quiethive create-tenant ville-exemple "Ville d'Exemple"
```

Chaque collectivité a son adresse, `https://<collectivité>.<domaine>` (ici
`https://ville-exemple.quiethive.exemple.fr`) ; l'administration de la plateforme est sur
`https://admin.<domaine>`. Avec `QH_TLS=<courriel>`, Caddy obtient un certificat Let's Encrypt par adresse à
la première visite ; sinon il utilise son autorité interne. Vous pouvez aussi
[fournir votre propre certificat](exploitation.md#certificat-fourni) ou placer QuietHive
[derrière un front existant](exploitation.md#derriere-un-front-existant).

Les images sont aussi publiées sur le registre GitHub :
`ghcr.io/momolemo/quiethive:<version>` et `ghcr.io/momolemo/quiethive-labsim:<version>`.

## Démonstration avec le labo simulé

```sh
docker compose -f compose.yml -f compose.sim.yml -f compose.idp.yml up -d --build
docker compose exec web quiethive demo
```

`compose.sim.yml` ajoute **labsim**, un labo qui émule de vrais protocoles : agents SNMPv3 (MIB
POWER-ETHERNET, RFC 3621), CLI SSH Cisco IOS et HP ProCurve, contrôleur de bornes REST ; les bornes démarrent
en 40 s et reçoivent des clients aux heures de classe. Il est sur un réseau que seul le worker rejoint.
`compose.idp.yml` ajoute un annuaire OpenLDAP (LDAPS) et un Keycloak (OIDC) de test.

Avec le domaine `quiethive.test` et sans DNS, ajoutez au fichier hosts du poste (remplacez l'adresse par celle
du serveur) :

```
192.0.2.10  quiethive.test admin.quiethive.test beaulieu.quiethive.test valdeloire.quiethive.test
```

| Accès | Adresse |
|---|---|
| Commune de Beaulieu-sur-Loire | `https://beaulieu.quiethive.test` |
| Communauté de communes du Val | `https://valdeloire.quiethive.test` |
| Administration de la plateforme | `https://admin.quiethive.test` |
| Panneau du labo (redémarrer un switch, couper un VPN…) | `http://<serveur>:8081` |
| Courriels d'alerte reçus | `http://<serveur>:8025` |
| Keycloak de test | `https://<serveur>:8443` |

!!! warning "Mots de passe de démonstration"
    Les comptes et secrets ci-dessous sont **publics** : ils ne servent qu'au labo. Changez le mot de passe de
    démonstration avec `QH_DEMO_PASSWORD` avant `quiethive demo`, et n'exposez pas une démo sur Internet.

Comptes de démonstration (mot de passe `Demo-QuietHive-2026`) :

| Collectivité | Identifiant | Rôle |
|---|---|---|
| Commune de Beaulieu-sur-Loire | `admin` | admin collectivité (compte de secours) |
| | `dir.jaures`, `dir.ferry` | directeurs |
| | `mme.martin` (Salle 01, BCD), `m.durand`, `mme.petit`, `mme.roux` | enseignants (primaire) |
| Communauté de communes du Val | `admin`, `dir.moulin`, `ref.college` | admin, directeurs |
| | `m.leroy` (école), `prof.dupont` (collège, profil secondaire) | enseignants |
| Plateforme | `operateur` | admin plateforme (TOTP demandé à la 1re connexion) |

Beaulieu a une plage autorisée de 7 h à 23 h 30 tous les jours pour pouvoir essayer à toute heure ; le Val a de
vrais horaires scolaires. Annuaire de test : `prof.ldap` / `Ldap-Prof-2026`, `dir.ldap` / `Ldap-Dir-2026` ;
Keycloak : `prof.oidc` / `Oidc-Prof-2026`, `dir.oidc` / `Oidc-Dir-2026` (fournisseurs à déclarer dans
Réglages → Authentification, voir [Exploitation](exploitation.md#authentification)).

## Haute disponibilité

`compose.ha.yml` ne contient que le web et le worker, à lancer sur au moins deux nœuds derrière un
répartiteur ; PostgreSQL et OpenBao sont externes et redondés. Les migrations se lancent une fois par mise à
jour (`quiethive migrate`).
