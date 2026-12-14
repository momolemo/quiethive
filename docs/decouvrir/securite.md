# Sécurité et données

QuietHive pilote des équipements réseau d'écoles : il est conçu pour qu'une faille de l'interface web ne donne
pas la main sur les switchs, et pour qu'une collectivité ne voie jamais les données d'une autre.

## Deux processus, des droits séparés

- **web** sert l'interface et l'API. Il n'a **aucune route** vers le réseau des écoles et **ne peut pas relire**
  les secrets des switchs : il les écrit dans le coffre, c'est tout.
- **worker** pilote les équipements. Lui seul joint les switchs, lui seul lit leurs secrets, et il n'exécute
  qu'un jeu fermé d'opérations (lire l'état d'un port, l'allumer, l'éteindre).

## Isolation des collectivités

- Une adresse par collectivité (`https://<collectivité>.<domaine>`) ; une session ou un jeton ne vaut que sur son
  adresse. La page de connexion ne révèle pas la liste des clients.
- Isolation dans la base par la **sécurité au niveau des lignes** de PostgreSQL : le rôle applicatif n'a pas le
  droit de la contourner, et chaque requête est limitée à la collectivité courante.
- L'administrateur de la plateforme accède aux données d'une collectivité par une action **journalisée et
  visible par la collectivité**.

## Secrets

Les identifiants des switchs et des annuaires sont dans **OpenBao** (KV v2), avec une politique par processus.
Les secrets de double authentification sont chiffrés par OpenBao Transit. Un secret n'est jamais renvoyé par
l'interface ni par l'API.

## Comptes et connexion

- Mots de passe argon2 (12 caractères, 3 types), limite de tentatives, double authentification TOTP
  recommandée ou imposée, obligatoire pour l'opérateur de la plateforme.
- LDAP / Active Directory en LDAPS uniquement ; OIDC avec PKCE.
- Un compte « admin de secours » local par collectivité, qui ne peut être ni supprimé ni désactivé, pour garder
  la main si l'annuaire tombe.
- Protection CSRF, cookies `Secure` et `HttpOnly`, politique de sécurité du contenu stricte (aucun script en
  ligne, aucun CDN : toutes les ressources sont servies par l'application).

## Données personnelles

QuietHive traite des noms, identifiants et adresses de connexion des personnels, et l'historique de leurs
actions. Les statistiques s'arrêtent à la salle. Les durées de conservation (mesures, journal) se règlent par
collectivité ; elles sont à fixer avec le DPO et à reporter au registre des traitements.

## Signaler une vulnérabilité

Voir [SECURITY.md](https://github.com/momolemo/quiethive/blob/main/SECURITY.md) : merci de ne pas ouvrir de
ticket public.
