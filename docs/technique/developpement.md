# Développement

## Environnement

```sh
python3 -m venv .venv && .venv/bin/pip install -e ".[test]"
docker run -d --name qh-pg-dev -p 127.0.0.1:15432:5432 -e POSTGRES_USER=quiethive \
  -e POSTGRES_PASSWORD=quiethive -e POSTGRES_DB=quiethive postgres:17-alpine
```

En local, `quiethive web` sert chaque collectivité sur `http://<collectivité>.localhost:8000` et la
plateforme sur `http://admin.localhost:8000` (les navigateurs résolvent `*.localhost` vers la machine).

## Tests

```sh
.venv/bin/python -m pytest -q
```

Chaque session crée et migre une base `quiethive_test` (variable `QH_TEST_ADMIN_URL`, par défaut le
PostgreSQL de développement ci-dessus), charge la démonstration par les services et utilise un coffre en
mémoire qui applique les mêmes règles que les politiques OpenBao.

| Fichier | Vérifie |
|---|---|
| `test_rls.py` | isolation des collectivités, rôle applicatif sans `BYPASSRLS` |
| `test_temps.py` | créneaux hebdomadaires à travers le changement d'heure, exceptions, chevauchements |
| `test_pilotage.py` | droits primaire / secondaire, allumage, fin automatique, plages, pré-allumage, fermetures |
| `test_profils.py` | profils fournis, YAML, extraction de l'état depuis une sortie Cisco réelle |
| `test_api.py` | chaque action de l'interface a son point d'API ; connexion, CSRF, portées des jetons, secrets jamais renvoyés |
| `test_adresses.py` | une adresse par collectivité : page neutre, sous-domaines inconnus ou réservés, session et jetons liés à leur adresse, certificats à la demande |
| `test_pages.py` | parcourt toutes les pages accessibles par les menus, pour chaque rôle et pour la plateforme |
| `test_fichiers.py` | export → import identique, simulation sans écriture, erreurs par ligne |
| `test_secrets.py` | le web écrit sans relire, le worker lit sans écrire |
| `test_identites.py` | comptes supprimés, désactivés ou sans groupe dans l'annuaire (sessions, jetons, panne), Active Directory simulé ; clé d'hôte SSH retenue, changée, acceptée, aucun mot de passe envoyé à une autre machine |
| `test_snmp_remplace.py` | switch SNMPv3 remplacé à la même adresse, relu sans redémarrer le worker (vrai agent SNMP local) |
| `test_drivers.py` | SNMPv3, SSH ProCurve, SSH Cisco et contrôleur REST contre le labo (ignorés s'il est injoignable) |
| `test_journal.py` | chaque entrée du journal de démo se lit en phrase, sans identifiant technique |
| `test_cartes.py` | cartes des salles grisées hors des plages autorisées : motif et prochaine ouverture |
| `test_calendrier.py` | lecture du calendrier du ministère (reprise exclue, ponts, populations, « début des »), téléchargement simulé et échec, écriture réservée à la plateforme, fermetures et établissement qui ne suit pas le calendrier |
| `test_prolongation.py` | avertissement 5 min avant l'extinction, « + 15 min » (demande prolongée, créneau relayé), limite de la plage autorisée, salle éteinte ou d'un collègue |
| `test_tls.py` | certificat fourni (expiration, noms couverts), `/_tls/ask` coupé, proxys de confiance, HSTS |
| `test_securite.py` | double authentification (essais par compte, rejeu, désactivation), messages de connexion, formules dans les exports, ports de borne, destinations OIDC / LDAP, périmètre du directeur, taille des imports, sessions closes après réinitialisation |

Pour les tests de drivers, lancer le labo : `docker compose -f compose.yml -f compose.sim.yml up -d labsim`
(l'hôte joint les adresses 10.99.x par le pont Docker), ou en local avec des alias sur `lo` :
`LABSIM_SNMP_PORT=10161 LABSIM_SSH_PORT=10022 LABSIM_HTTPS_PORT=10443 python -m labsim.main` depuis
`labsim/` et les variables correspondantes pour les tests.

## Structure

```
src/quiethive/
  config.py, db.py, models.py, secrets.py   configuration, sessions (RLS), modèle, coffre
  migrations/                                Alembic (schéma, politiques RLS, partitions de mesures)
  services/                                  logique métier partagée par l'interface et l'API
  drivers/                                   SNMP, SSH + profils, contrôleur ; registre par points d'entrée
  worker/                                    boucle, baux, tâches, nuit, alertes, métriques
  auth/                                      mots de passe, TOTP, sessions, LDAP, OIDC
  web/                                       interface (ui/, templates/, static/) et API (api/v1.py) ;
                                             site.py : collectivité déduite du nom d'hôte
                                             static/vendor : Tabler 1.8.1 et Tabler Icons 3.55 (MIT)
                                             static/marque : logos et polices de la charte ;
                                             jetons de la charte en tête de static/app.css
  demo.py, cli.py
labsim/                                      labo simulé (switchs PoE, contrôleur)
deploy/                                      OpenBao, PostgreSQL, Caddy, fournisseurs d'identité de test
```

Ajouter un driver : une classe qui hérite de `quiethive.drivers.base.Driver`, déclarée dans le groupe de
points d'entrée `quiethive.drivers` de son paquet ; elle apparaît dans la liste des équipements.

## Formulaires en modale

Les formulaires de création sont des modales déclarées dans la page avec la macro `ui.modale(id, titre,
action, csrf)` et ouvertes par `ui.bouton_modale(id, libellé)`. Sans JavaScript, c'est un POST classique.
Avec HTMX, le formulaire vise sa zone `#<id>-erreur` : le gestionnaire répond par `echec(request, message,
url)`, qui rend l'alerte dans la modale (la saisie reste) ou, hors modale, ajoute un message et redirige.
Un secret affiché une seule fois (mot de passe, jeton) passe par `secret_modale(...)`, qui remplace le
contenu de la modale ; sa fermeture recharge la page.

## Journal lisible

Le journal est stocké brut (catégorie, action, origine, identifiants, détails JSON) : c'est la preuve de
conformité, et l'API le renvoie tel quel. `services/journal_texte.py` le met en mots pour l'affichage, l'export
CSV et le champ `texte` de l'API : type d'événement, phrase, précision, qui (nom de la personne ou
« QuietHive ») et comment (« depuis l'application », « créneau planifié », « par l'API (jeton « … ») »). Aucun
UUID n'apparaît : les identifiants sont remplacés par des noms ; le détail technique (IP, port, erreur,
requête) n'est montré qu'aux admins. Une nouvelle action journalisée doit recevoir sa phrase dans
`_phrase()` et mettre dans ses détails les noms utiles (salle, borne, personne) au moment de l'écriture ;
`tests/test_journal.py` vérifie que tout le journal de démo reste lisible.
