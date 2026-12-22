# Guide de l'administrateur de la collectivité

L'administrateur gère tout ce qui concerne sa collectivité : établissements, salles, horaires, matériel,
comptes, authentification et réglages. Il peut y avoir plusieurs administrateurs ; le compte **admin de
secours** créé avec la collectivité ne peut être ni supprimé ni désactivé.

## 1. Les établissements et leurs horaires

**Parc → Établissements et salles** → **Nouvel établissement** : nom, profil et horaires autorisés, choisis
parmi des modèles :

| Modèle | Horaires autorisés |
|---|---|
| École, semaine de 4 jours | lundi, mardi, jeudi, vendredi, 8 h – 17 h |
| École avec mercredi matin | les mêmes, plus le mercredi 8 h – 12 h |
| Collège ou lycée | lundi au vendredi 7 h 45 – 18 h, mercredi jusqu'à 12 h 30 |
| Personnalisé | vos jours et vos heures |
| Aucun pour l'instant | le Wi-Fi ne s'allume pas tant qu'aucune plage n'est ajoutée |

Puis, sur sa fiche :

- **Profil** : *primaire* (le directeur attribue les salles) ou *secondaire* (tous les enseignants de
  l'établissement allument toutes ses salles).
- **Plages autorisées** : les jours et heures où le Wi-Fi peut émettre. En dehors, rien ne s'allume. Ajoutez
  ou retirez des plages une à une, ou **Appliquer un modèle** pour toutes les remplacer.
- **Vacances et fermetures** : périodes où rien ne s'allume. Une fermeture peut valoir pour toute la
  collectivité. Les vacances scolaires et les jours fériés s'ajoutent tout seuls une fois l'académie choisie
  (voir ci-dessous) ; la fiche liste ceux des douze prochains mois.
- **Suivre le calendrier officiel** : activé par défaut. À décocher pour un accueil de loisirs ouvert pendant
  les vacances : seules ses fermetures saisies s'appliquent alors.

### Le calendrier scolaire officiel

**Réglages → Paramètres → Calendrier scolaire** : choisissez l'académie (la zone A, B ou C en découle) et la
zone des jours fériés (métropole, Alsace-Moselle, outre-mer). Pendant les vacances et les jours fériés, le
Wi-Fi reste éteint, créneaux réguliers compris, et les cartes des enseignants disent quand il pourra se
rallumer. Le calendrier vient de data.education.gouv.fr et de calendrier.api.gouv.fr, mis à jour chaque jour.

Par prudence, QuietHive ne ferme que les jours où **tout le monde** est en congé : quand élèves et enseignants
n'ont pas les mêmes dates, c'est la période la plus courte qui compte (le jour de la pré-rentrée reste
ouvert). Les congés propres à une partie du territoire (Saint-Martin, Saint-Barthélemy…) sont à saisir en
fermeture.

![Un établissement : salles, plages et fermetures](../assets/captures/admin-etablissement.webp)

## 2. Les switchs et contrôleurs

**Parc → Switchs et contrôleurs** → **Déclarer un équipement** :

- **SNMP** (RFC 3621) : SNMPv3 authPriv recommandé.
- **SSH** : avec un profil constructeur (Cisco IOS, HP ProCurve fournis). **Détecter le type** interroge le
  switch ; confirmez le profil proposé.
- **Contrôleur** : coupe la radio des bornes par l'API du contrôleur.

Les secrets saisis partent dans le coffre et ne sont plus jamais affichés. **Tester la connexion** vérifie
l'accès. Seul le processus de pilotage joint le switch : le réseau des écoles doit lui être routé (voir
[Exploitation](../technique/exploitation.md#raccorder-de-vrais-equipements)).

![Switchs et contrôleurs](../assets/captures/admin-equipements.webp)

## 3. Les salles et leurs bornes

Sur la fiche d'une salle, **Ajouter une borne** : choisissez le switch et le port (**Lire les ports réels**
affiche l'état et la puissance de chaque port), ou la borne du contrôleur. Puis **Tester** : la borne est
coupée 30 s, pour vérifier sur place que c'est la bonne.

QuietHive ne devine rien : chaque association salle–borne est déclarée par vous.

La carte **Affiche QR** de la fiche montre le QR code de la salle, à imprimer ou à télécharger ;
**Parc → Affiches QR des salles** imprime toutes les salles d'un établissement d'un coup (voir le
[guide du directeur](directeur.md#les-affiches-qr-des-salles)).

![Une salle et ses bornes](../assets/captures/admin-salle.webp)

## 4. Un modèle de switch non couvert

**Parc → Profils constructeurs** : dupliquez un profil proche, adaptez les commandes (formulaire ou YAML), et
vérifiez-le sur un vrai port avec le panneau de test avant de l'utiliser.

![Éditeur de profil](../assets/captures/admin-profil.webp)

## 5. Les comptes et l'authentification

- **Réglages → Authentification** : ajoutez un annuaire LDAP / Active Directory ou un fournisseur OIDC (ENT,
  Entra ID, Keycloak, Google), et faites correspondre groupes et rôles (enseignant, directeur, admin).
- **Utilisateurs** : comptes locaux, rattachement aux établissements, rôles.
- **Réglages → Paramètres** : double authentification recommandée ou imposée, calendrier scolaire, durées
  d'allumage proposées et maximum, pré-allumage des créneaux, conservation des données, adresses des alertes, durée de « rester connecté sur
  cet appareil » (30 jours par défaut ; 0 retire la case, et les appareils déjà mémorisés sont déconnectés).

Un compte d'annuaire que l'annuaire ne reconnaît plus passe en **suspendu** dans la liste des utilisateurs, sans rien
faire. Avec un fournisseur OIDC, chacun doit se reconnecter au moins tous les 7 jours, même sur un appareil mémorisé :
c'est ce qui coupe l'accès des personnes parties. Pour un départ immédiat, désactivez le compte dans **Utilisateurs**.

## 6. Tout importer d'un coup

**Réglages → Import / export** : établissements, salles et bornes, switchs, comptes, droits, en CSV ou Excel.
Exportez d'abord pour obtenir le bon format ; **Simuler l'import** montre les erreurs ligne par ligne sans rien
écrire.

![Import et export](../assets/captures/admin-fichiers.webp)

## 7. Surveiller

- **Alertes** : switch injoignable, écart non corrigé, émission hors plage. Chacune dit, en phrases, ce qui se
  passe, quelles salles sont touchées, la cause probable (identifiants refusés, délai dépassé, port
  inexistant…) et quoi faire ; le message technique reste dans « Détail technique ». Envoyées par courriel aux
  admins et aux adresses configurées ; fermées d'elles-mêmes au retour à la normale.
- **« Le switch n'est peut-être plus le même »** : à son adresse, une machine présente une autre identité SSH. Si le
  switch a été remplacé, réinitialisé ou mis à jour, acceptez la nouvelle identité sur sa fiche ; d'ici là ses bornes
  ne sont plus pilotées. Si personne n'y a touché, n'acceptez pas et prévenez le service informatique.
- **Journal** et **Statistiques**, comme pour le directeur, sur toute la collectivité.
- **Rapport de conformité mensuel** (PDF) : pour toute la collectivité ou une école. Dans **Réglages →
  Paramètres**, « Envoyer le rapport de conformité chaque mois » l'envoie le 1er du mois aux admins et aux
  adresses d'alerte (toute la collectivité) et à chaque directeur (son école) ; il faut un serveur SMTP.
- **Jetons d'API** : pour relier QuietHive à d'autres outils (supervision, ENT) ; voir [API](../technique/api.md).

![Alertes](../assets/captures/admin-alertes.webp)
