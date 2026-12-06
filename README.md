# QuietHive

Pilotage du Wi-Fi des écoles (loi n° 2015-136 dite « loi Abeille », art. 7) : le Wi-Fi d'une classe
n'émet que lorsque l'enseignant l'a demandé, pendant les plages autorisées. QuietHive coupe et rétablit
l'alimentation PoE des bornes sur les switchs (SNMP RFC 3621 ou SSH), ou leur radio via un contrôleur, et
prouve la conformité (journal, statistiques).

- **Enseignant** : une carte par salle, un clic pour allumer (30, 60, 90 min…) ou éteindre, des créneaux
  ponctuels ou hebdomadaires.
- **Directeur** : droits des enseignants sur les salles, tableau de bord, journal, statistiques de son école.
- **Admin collectivité** : établissements, salles, plages et vacances, switchs et contrôleurs, profils
  constructeurs (formulaire ou YAML, panneau de test), authentification (local + TOTP, LDAP/AD, OIDC),
  import/export CSV-XLSX, jetons d'API, alertes.
- **Admin plateforme** : collectivités, profils partagés, vue agrégée ; chaque accès aux données d'une
  collectivité est journalisé et visible par elle.

Interface : [Tabler](https://tabler.io) 1.8 (Bootstrap 5) et Tabler Icons, servis par l'application (aucun
CDN), HTMX pour les mises à jour ; thème clair ou sombre, aux couleurs de la charte QuietHive (bleu nuit et
miel, Space Grotesk et Inter, logos officiels). Les cartes des salles sont grisées hors des plages autorisées
et pendant les fermetures, avec l'heure à partir de laquelle le Wi-Fi pourra s'allumer ; les créations
(comptes, établissements, salles, plages, droits, jetons…) se font dans des fenêtres modales.

## Architecture

```
navigateur ──HTTPS──> Caddy ──> web (FastAPI + Jinja/HTMX, API /api/v1) ──┐
                                                                          ├── PostgreSQL (RLS par collectivité)
            switchs / contrôleurs <──SNMP/SSH/REST── worker ──────────────┤
                 (VPN des collectivités)                                  └── OpenBao (KV v2 + Transit, AppRole)
```

- **Deux processus, une image** : `quiethive web` et `quiethive worker`. Seul le worker a une route vers
  les équipements ; le web n'en a aucune.
- **Réconciliation** : chaque minute, le worker calcule l'état voulu de chaque borne (demandes, créneaux
  avec pré-allumage, plages, fermetures, tests) et corrige l'écart. Un clic déclenche un passage immédiat
  (LISTEN/NOTIFY). Après un redémarrage de switch, les ports reviennent à leur config sauvegardée et la
  boucle les remet dans l'état voulu (journalisé « boucle », compté dans les écarts corrigés).
- **Plusieurs workers** se répartissent les switchs par baux (`SELECT … FOR UPDATE SKIP LOCKED`) ; la
  tâche de nuit (partitions de mesures, agrégats, rétention) prend un verrou consultatif.
- **Isolation** : sécurité au niveau des lignes de PostgreSQL (`app.tenant_id`), rôle applicatif sans
  `BYPASSRLS`. Les secrets d'équipement sont dans OpenBao : le web les écrit sans pouvoir les relire, le
  worker les lit sans pouvoir les écrire. Les secrets TOTP sont chiffrés par Transit.
- **Drivers** par points d'entrée Python (`quiethive.drivers`) : `snmp_rfc3621`, `ssh_profil` (Netmiko +
  profil constructeur), `labsim_wlc` (contrôleur REST du labo).

## Démarrage (installation autonome)

```sh
deploy/gen-env.sh quiethive.exemple.fr  # crée .env avec des secrets aléatoires
docker compose up -d --build            # Postgres, OpenBao, migrations, web, worker, Caddy
docker compose exec web quiethive create-platform-admin recia
docker compose exec web quiethive create-tenant ville-exemple "Ville d'Exemple"
```

Chaque collectivité a son adresse, `https://<collectivité>.<domaine>` (ici
`https://ville-exemple.quiethive.exemple.fr`) ; l'administration de la plateforme est sur
`https://admin.<domaine>`. La page de connexion ne propose donc aucun choix de collectivité et ne révèle pas
la liste des clients. DNS : `*.<domaine>` vers le serveur ; avec `QH_TLS=<courriel>`, Caddy obtient un
certificat Let's Encrypt par adresse à la première visite (sinon son autorité interne). Voir
`docs/exploitation.md` (Adresses).

### Démonstration avec le labo simulé

```sh
docker compose -f compose.yml -f compose.sim.yml -f compose.idp.yml up -d --build
docker compose exec web quiethive demo
```

`compose.sim.yml` ajoute **labsim**, un labo qui émule de vrais protocoles : agents SNMPv3 (MIB
POWER-ETHERNET, RFC 3621), CLI SSH Cisco IOS et HP ProCurve, contrôleur de bornes REST ; les bornes
démarrent en 40 s et reçoivent des clients aux heures de classe. Il est sur un réseau que seul le worker
rejoint. `compose.idp.yml` ajoute un annuaire OpenLDAP (LDAPS) et un Keycloak (OIDC) de test.

Sur la VM de démonstration, le domaine est `quiethive.test` ; sans DNS, ajouter au fichier hosts du poste :

```
10.10.10.246  quiethive.test admin.quiethive.test beaulieu.quiethive.test valdeloire.quiethive.test
```

| Accès | Adresse |
|---|---|
| Beaulieu-sur-Loire | `https://beaulieu.quiethive.test` |
| Communauté de communes du Val | `https://valdeloire.quiethive.test` |
| Administration de la plateforme | `https://admin.quiethive.test` |
| Panneau du labo (redémarrer un switch, couper un VPN…) | `http://<QH_SITE>:8081` |
| Courriels d'alerte reçus | `http://<QH_SITE>:8025` |
| Keycloak de test | `https://<QH_SITE>:8443` |

Comptes de démonstration (mot de passe `Demo-QuietHive-2026`, modifiable par `QH_DEMO_PASSWORD`) :

| Collectivité | Identifiant | Rôle |
|---|---|---|
| Commune de Beaulieu-sur-Loire | `admin` | admin collectivité (compte de secours) |
| | `dir.jaures`, `dir.ferry` | directeurs |
| | `mme.martin` (Salle 01, BCD), `m.durand`, `mme.petit`, `mme.roux` | enseignants (primaire) |
| Communauté de communes du Val | `admin`, `dir.moulin`, `ref.college` | admin, directeurs |
| | `m.leroy` (école), `prof.dupont` (collège, profil secondaire) | enseignants |
| Plateforme | `recia` | admin plateforme (TOTP demandé à la 1re connexion) |

Beaulieu a une plage autorisée de 7 h à 23 h 30 tous les jours pour pouvoir essayer à toute heure ; le Val
a de vrais horaires scolaires (le Wi-Fi y est refusé hors temps scolaire). Annuaire de test :
`prof.ldap` / `Ldap-Prof-2026`, `dir.ldap` / `Ldap-Dir-2026` ; Keycloak : `prof.oidc` / `Oidc-Prof-2026`,
`dir.oidc` / `Oidc-Dir-2026` (fournisseurs à déclarer dans Réglages → Authentification, voir
`docs/exploitation.md`).

## Haute disponibilité

`compose.ha.yml` ne contient que le web et le worker, à lancer sur au moins deux nœuds derrière un
répartiteur ; PostgreSQL et OpenBao sont externes et redondés. Les migrations se lancent une fois par
mise à jour (`quiethive migrate`).

## API

Toute action de l'interface existe dans l'API REST `/api/v1` (un test le vérifie), documentée sur
`/api/docs`. Authentification : jetons personnels ou de compte de service (`Authorization: Bearer qh_…`,
portées lecture / pilotage / admin, expiration, révocation, limite de débit, journal avec l'identifiant du
jeton), ou jetons OIDC client credentials rattachés à un compte de service.

## Documentation

- `docs/exploitation.md` : configuration, OpenBao, sauvegardes, raccorder de vrais switchs, supervision.
- `docs/developpement.md` : environnement de développement, tests, structure du code.
- `docs/spec-extrait.txt` : spécification technique.

Licence : AGPL-3.0-or-later.
