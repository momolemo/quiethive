# Guide du directeur

Le directeur (ou référent numérique) gère les droits des enseignants sur les salles de son école et suit
l'activité. Il voit tout ce que voit un enseignant, plus les menus **Tableau de bord**, **Utilisateurs** et
**Suivi**.

## Donner accès à une salle

En école primaire, chaque enseignant n'allume que les salles auxquelles il a droit.

1. Menu **Utilisateurs** → **Droits sur les salles**.
2. **Attribuer un droit** : choisissez l'enseignant (ou un groupe d'enseignants), la salle (ou un groupe de
   salles), et cochez **Allumer** et/ou **Planifier**.
3. Pour un accès limité dans le temps, remplissez **Jusqu'au** (et, si besoin, **À partir du**) : le droit est
   retiré tout seul le lendemain de la date de fin.
4. Pour retirer un droit, cliquez sur **Retirer** sur sa ligne. Les créneaux à venir que la personne avait
   planifiés dans cette salle sont supprimés avec lui.

### Un remplaçant

**Droits sur les salles** → **Remplacement** : choisissez l'enseignant absent, le remplaçant et les dates. Le
remplaçant reçoit les mêmes salles que l'enseignant absent, sa carte affiche « Accès jusqu'au … », et ses
créneaux ne peuvent pas dépasser la date de fin. Le lendemain, tout est retiré automatiquement, et le journal
le note. Le compte du remplaçant doit exister (ou se créer à sa première connexion par l'ENT).

Les groupes évitent de répéter les mêmes droits : un groupe « Cycle 3 » sur un groupe « Salles du 1er étage »,
par exemple.

!!! info "Collèges et lycées"
    Si l'établissement est réglé en profil *secondaire*, tous les enseignants de l'établissement peuvent allumer
    toutes ses salles : il n'y a pas de droits à gérer.

![Droits sur les salles](../assets/captures/directeur-droits.webp)

## Les comptes des enseignants

Si votre collectivité utilise un annuaire ou l'ENT, les comptes se créent à la première connexion. Sinon,
**Utilisateurs** → **Créer un compte local** : un mot de passe provisoire est affiché une seule fois, à
transmettre à l'enseignant. Vous pouvez aussi réinitialiser un mot de passe ou la double authentification d'un
enseignant de votre école.

## Les affiches QR des salles

**Affiches QR** : choisissez les salles, la taille du QR code (de 2 à 15 cm : 4 cm pour une étiquette près de
la porte, 12 cm pour une affiche lisible de loin), une affiche par page A4 ou une planche d'étiquettes à
découper, en couleur ou en noir et blanc, puis **Imprimer**. Chaque affiche porte le nom de la salle et de
l'école, en gros, et l'adresse courte à taper à la main si besoin. **SVG** et **PNG** téléchargent le QR code
seul, pour l'intégrer à vos propres documents.

Une affiche perdue, ou une salle qui change d'usage ? **Nouvelle adresse** : les affiches déjà imprimées de
cette salle ne mènent plus nulle part, imprimez la nouvelle.

![Planche d'étiquettes QR](../assets/captures/directeur-affiches.webp)

## Suivre l'activité

- **Tableau de bord** : bornes qui émettent, équipements injoignables, heures d'émission sur 7 jours, heures
  hors plage (objectif : zéro), alertes ouvertes et dernières actions.
- **Suivi → Journal** : tout ce qui s'est passé dans vos salles, en phrases, avec qui l'a fait et comment.
  Filtrez par type d'événement et par dates, exportez en CSV.
- **Suivi → Statistiques** : heures d'émission par jour, par semaine et par salle.
- **Rapport mensuel (PDF)**, sur la page Statistiques : pour le conseil d'école ou la mairie. Une première page
  lisible par tous (conforme ou non, chiffres clés, heures d'émission jour par jour), puis le détail par salle,
  les horaires autorisés, les vacances et fermetures du mois et les incidents. La collectivité peut aussi vous
  l'envoyer par courriel le 1er de chaque mois.

![Rapport de conformité mensuel](../assets/captures/rapport-conformite.webp)

![Tableau de bord du directeur](../assets/captures/directeur-tableau.webp)

## Ce qui relève de l'administrateur

Les horaires autorisés, les vacances, les salles, les bornes et les switchs sont gérés par l'administrateur de
la collectivité (en général le service informatique de la mairie ou de l'intercommunalité).
