<p align="center"><img src="docs/assets/marque/quiethive-horizontal-clair.svg" alt="QuietHive" width="320"></p>

<p align="center">
<a href="https://github.com/momolemo/quiethive/actions/workflows/ci.yml"><img src="https://github.com/momolemo/quiethive/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
<a href="https://momolemo.github.io/quiethive/"><img src="https://img.shields.io/badge/documentation-site-14213D" alt="Documentation"></a>
<a href="LICENSE"><img src="https://img.shields.io/badge/licence-AGPL--3.0-F2A900" alt="Licence AGPL-3.0"></a>
</p>

# QuietHive

**Le Wi-Fi des classes, seulement quand il sert.** QuietHive pilote le Wi-Fi des écoles pour appliquer la loi
n° 2015-136 dite « loi Abeille » (art. 7) : le Wi-Fi d'une classe n'émet que lorsque l'enseignant l'a demandé,
pendant les plages autorisées. QuietHive coupe et rétablit l'alimentation PoE des bornes sur les switchs (SNMP
RFC 3621 ou SSH), ou leur radio via un contrôleur, **sans matériel ajouté**, et prouve la conformité (journal
lisible, statistiques, alertes).

📖 **Documentation, visite en images et guides : <https://momolemo.github.io/quiethive/>**

![Les salles d'une école dans QuietHive](docs/assets/captures/salles-hero.webp)

- **Enseignant** : une carte par salle, un clic pour allumer (30, 60, 90 min…) ou éteindre, des créneaux
  ponctuels ou hebdomadaires.
- **Directeur** : droits des enseignants sur les salles, tableau de bord, journal, statistiques de son école.
- **Admin collectivité** : établissements, salles, plages, vacances scolaires et jours fériés officiels,
  switchs et contrôleurs, profils constructeurs, authentification (local + TOTP, LDAP/AD, OIDC),
  import/export CSV-XLSX, jetons d'API, alertes.
- **Admin plateforme** : collectivités, profils partagés, vue agrégée ; chaque accès aux données d'une
  collectivité est journalisé et visible par elle.

## Essayer

```sh
git clone https://github.com/momolemo/quiethive.git && cd quiethive
deploy/gen-env.sh quiethive.test
docker compose -f compose.yml -f compose.sim.yml -f compose.idp.yml up -d --build
docker compose exec web quiethive demo
```

La démonstration crée deux collectivités fictives, avec des switchs Cisco et HP simulés, un annuaire LDAP et un
Keycloak de test. Adresses et comptes : [Installation et démonstration](https://momolemo.github.io/quiethive/technique/installation/).
Les mots de passe de démonstration sont publics : ne les utilisez que pour un labo.

## Documentation

| | |
|---|---|
| [Visite en images](https://momolemo.github.io/quiethive/decouvrir/visite/) | toutes les fonctionnalités en captures |
| [Guides](https://momolemo.github.io/quiethive/guides/enseignant/) | enseignant, directeur, administrateur |
| [Architecture](docs/technique/architecture.md) | web, worker, réconciliation, isolation |
| [Exploitation](docs/technique/exploitation.md) | configuration, OpenBao, sauvegardes, vrais switchs, supervision |
| [Développement](docs/technique/developpement.md) | environnement, tests, structure du code |

## Contribuer

Les tickets et demandes de fusion sont les bienvenus. Les tests (`python -m pytest`) tournent sur une base
PostgreSQL de développement ; voir [Développement](docs/technique/developpement.md). Pour une vulnérabilité, voir
[SECURITY.md](SECURITY.md).

## Licence

[GNU Affero General Public License v3.0 ou ultérieure](LICENSE). Composants tiers servis par l'application :
voir `src/quiethive/web/static/vendor/LICENCES.md`.
