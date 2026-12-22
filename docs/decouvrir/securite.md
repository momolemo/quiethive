# Sécurité et données

QuietHive pilote des équipements réseau d'écoles : il est conçu pour qu'une faille de l'interface web ne donne
pas la main sur les switchs, et pour qu'une collectivité ne voie jamais les données d'une autre.

## Deux processus, des droits séparés

- **web** sert l'interface et l'API. Il ne contacte jamais un switch et **ne peut pas relire** leurs secrets : il
  les écrit dans le coffre, c'est tout. Pour qu'il ne puisse pas non plus les joindre par le réseau, l'exploitant
  réserve la route vers les écoles au worker, ou la ferme par un pare-feu
  ([comment faire](../technique/exploitation.md#raccorder-de-vrais-equipements)).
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
- Codes de double authentification : 5 essais par quart d'heure et par compte (une reconnexion ne remet pas le
  compteur à zéro), un code ne sert qu'une fois. La désactiver demande un code valide ; un appareil perdu se
  règle par une réinitialisation du directeur ou de l'admin.
- Un mot de passe changé ou réinitialisé, un compte désactivé : les autres sessions du compte sont fermées.
- Sessions côté serveur (le navigateur ne garde qu'un identifiant aléatoire) : fermées après 30 min
  d'inactivité, 12 h au plus. « Rester connecté sur cet appareil » est une case **décochée par défaut** ; cochée,
  la session dure le nombre de jours réglé par la collectivité (30 par défaut, 90 au plus, 0 retire l'option).
  **Se déconnecter partout** (page Mon compte) ferme toutes les sessions du compte.
- **Personne partie, compte d'annuaire** : l'accès doit rester confirmé, même sur un appareil mémorisé.
    - LDAP / Active Directory : le compte est revérifié dans l'annuaire à l'usage, au plus une fois par heure. S'il
      est supprimé, désactivé ou sorti des groupes, ses sessions se ferment et ses jetons d'API sont suspendus ; un
      changement de rôle s'applique au même moment.
    - OIDC : le fournisseur ne peut pas être interrogé sans la personne. Elle doit donc s'être connectée depuis moins
      de **7 jours** pour garder une session, et moins de **30 jours** pour que ses jetons personnels fonctionnent.
      Pour couper tout de suite, désactivez aussi le compte dans QuietHive.
    - Annuaire en panne : personne n'est coupé tant que la dernière confirmation respecte ces mêmes délais.
    - Les comptes locaux et les comptes de service ne dépendent d'aucun annuaire : désactivez-les à la main.
- Les affiches QR ne donnent aucun droit : elles mènent à une adresse courte (`/s/K7P2QX`, code aléatoire de
  6 caractères), qui demande la connexion puis vérifie les droits sur la salle. Après la connexion, le retour
  vers la page demandée n'accepte que les adresses de l'application. Une affiche perdue se remplace par une
  nouvelle adresse : l'ancienne ne mène plus à rien.
- La page de connexion n'affiche que des messages prévus : un lien piégé ne peut pas y faire écrire un texte.
- LDAP / Active Directory en LDAPS uniquement ; OIDC avec PKCE. Les adresses saisies par une collectivité ne
  peuvent viser ni la machine elle-même, ni une adresse réservée (métadonnées cloud), ni les services internes
  de la plateforme ; les réseaux privés restent permis (annuaire ou Keycloak interne).
- Un compte « admin de secours » local par collectivité, qui ne peut être ni supprimé ni désactivé, pour garder
  la main si l'annuaire tombe.
- Protection CSRF, cookies `Secure` et `HttpOnly`, politique de sécurité du contenu stricte (aucun script en
  ligne, aucun CDN : toutes les ressources sont servies par l'application, documentation de l'API comprise).

## Fichiers et équipements

- Imports limités à 5 Mo et 20 000 lignes ; les exports CSV et Excel neutralisent les cellules qui seraient
  lues comme des formules par un tableur.
- Le port d'une borne n'accepte qu'un identifiant d'interface (`1`, `1/0/12`, `Gi1/0/3`…) : rien ne peut s'ajouter
  aux commandes envoyées au switch.
- **Identité SSH des switchs** : elle est retenue à la première connexion, puis vérifiée avant chaque envoi du mot de
  passe. Si une autre machine répond à l'adresse du switch, elle ne reçoit rien : une alerte s'ouvre et un admin
  accepte ou non la nouvelle identité. La première connexion, elle, fait confiance à ce qui répond : comparez
  l'empreinte affichée sur la fiche avec celle du switch.
- Un directeur ne voit que les bornes et les alertes qui concernent son établissement.

## Données personnelles

QuietHive traite des noms, identifiants et adresses de connexion des personnels, et l'historique de leurs
actions. Les statistiques s'arrêtent à la salle. Les durées de conservation (mesures, journal) se règlent par
collectivité ; elles sont à fixer avec le DPO et à reporter au registre des traitements.

## Signaler une vulnérabilité

Voir [SECURITY.md](https://github.com/momolemo/quiethive/blob/main/SECURITY.md) : merci de ne pas ouvrir de
ticket public.
