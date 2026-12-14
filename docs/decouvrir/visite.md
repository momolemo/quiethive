# Visite en images

Toutes les captures viennent de la démonstration fournie avec le code (deux collectivités fictives, switchs
simulés). Cliquez sur une image pour l'agrandir.

## L'enseignant

### Ses salles

Une carte par salle où l'enseignant a le droit d'allumer. L'état est donné par une couleur, une icône et un
libellé : *Éteint*, *Démarrage…*, *Actif · jusqu'à 10 h 30*, *Planifié 10 h – 11 h*, *Injoignable*.

![Les salles d'une enseignante, une salle allumée](../assets/captures/enseignant-salle-allumee.webp)

### Allumer pour une durée

Un clic sur « Allumer », puis la durée. Le Wi-Fi s'éteindra tout seul. Les durées proposées et le maximum se
règlent par collectivité.

![Choix de la durée](../assets/captures/enseignant-allumer.webp)

Cinq minutes avant l'extinction, la carte prévient et propose **+ 15 min**, sans dépasser les horaires
autorisés.

![Extinction dans 4 minutes, avec le bouton « + 15 min »](../assets/captures/enseignant-extinction.webp)

### Planifier un créneau

Le bouton calendrier de chaque carte planifie un créneau, une fois ou chaque semaine jusqu'à une date. La
borne est allumée un peu avant le début, le temps qu'elle démarre.

![Planifier un créneau](../assets/captures/enseignant-planifier.webp)

![Les créneaux à venir](../assets/captures/enseignant-creneaux.webp)

### Hors des horaires autorisés

Le soir, le week-end et pendant les vacances, les cartes sont grisées et disent à partir de quand le Wi-Fi
pourra s'allumer. Planifier reste possible.

![Salle grisée hors des horaires autorisés](../assets/captures/enseignant-hors-plage.webp)

### Sur téléphone, en thème sombre

<div class="qh-mobiles" markdown>
![Téléphone, thème clair](../assets/captures/mobile-clair.webp)
![Téléphone, thème sombre](../assets/captures/mobile-sombre.webp)
</div>

![Ordinateur, thème sombre](../assets/captures/enseignant-sombre.webp)

### L'affiche QR de la salle

Le QR code collé près de la porte ouvre la page de cette salle seule, avec les durées en gros boutons. Il faut
toujours se connecter (une fois, avec « rester connecté sur cet appareil » sur son téléphone) et avoir un droit
sur la salle.

<div class="qh-mobiles" markdown>
![Page d'une salle ouverte depuis son affiche](../assets/captures/enseignant-salle-qr.webp)
</div>

### Son compte

Mot de passe, double authentification (application TOTP) et jetons personnels pour l'API.

![Mon compte](../assets/captures/enseignant-compte.webp)

## Le directeur

### Tableau de bord

Bornes qui émettent, équipements injoignables, heures d'émission, heures hors des plages autorisées (objectif :
zéro), énergie non consommée, alertes ouvertes et dernières actions.

![Tableau de bord](../assets/captures/directeur-tableau.webp)

### Droits sur les salles

En école primaire, le directeur choisit qui peut allumer et planifier dans chaque salle, par personne ou par
groupe.

![Droits sur les salles](../assets/captures/directeur-droits.webp)

### Affiches QR

Une affiche par page A4 ou une planche d'étiquettes à découper, QR code de 2 à 15 cm avec le logo au centre,
nom de la salle et de l'école en gros, couleur ou noir et blanc. Téléchargement en SVG ou PNG.

![Planche d'étiquettes QR](../assets/captures/directeur-affiches.webp)

### Statistiques

Heures d'émission par jour, par semaine et par salle, disponibilité des équipements, export CSV, et le
**rapport de conformité mensuel** en PDF pour le conseil d'école ou les élus.

![Statistiques](../assets/captures/directeur-stats.webp)

## L'administrateur de la collectivité

### Journal

Chaque événement est rédigé en phrase, avec qui l'a fait et comment. Les corrections automatiques sont
signalées. Le détail technique n'est montré qu'aux administrateurs ; l'export CSV contient les deux.

![Journal](../assets/captures/admin-journal.webp)

### Alertes

Switch injoignable, écart non corrigé, émission hors plage : dans l'interface et par courriel, rédigées en
phrases (ce qui se passe, les salles touchées, la cause probable, quoi faire). Elles se ferment d'elles-mêmes au
retour à la normale.

![Alertes](../assets/captures/admin-alertes.webp)

![Tableau de bord pendant une coupure du réseau](../assets/captures/admin-tableau-alertes.webp)

### Établissements, salles et plages autorisées

Chaque établissement a ses plages autorisées (jours et heures) et ses fermetures. Les vacances scolaires de
l'académie et les jours fériés s'ajoutent tout seuls, d'après le calendrier officiel mis à jour chaque jour.
Chaque salle est associée à ses bornes.

![Un établissement : salles, plages et fermetures](../assets/captures/admin-etablissement.webp)

![Une salle et ses bornes](../assets/captures/admin-salle.webp)

![Toutes les bornes et leur état réel](../assets/captures/admin-bornes.webp)

### Switchs et contrôleurs

Switchs pilotés en SNMP (RFC 3621) ou en SSH, contrôleurs de bornes par leur API. Les secrets partent dans le
coffre OpenBao et ne sont plus jamais affichés.

![Switchs et contrôleurs](../assets/captures/admin-equipements.webp)

![Fiche d'un switch : connexion, ports et bornes](../assets/captures/admin-equipement.webp)

![Déclarer un switch SNMP](../assets/captures/admin-equipement-nouveau.webp)

### Profils constructeurs

Les commandes SSH d'un modèle de switch sont décrites dans un profil (formulaire ou YAML) et vérifiées sur un
vrai port avec le panneau de test.

![Profils constructeurs](../assets/captures/admin-profils.webp)

![Éditeur de profil](../assets/captures/admin-profil.webp)

### Comptes et authentification

Comptes locaux, annuaire LDAP / Active Directory, OIDC ; rôles déduits des groupes.

![Utilisateurs](../assets/captures/admin-utilisateurs.webp)

![Création d'un compte dans une fenêtre](../assets/captures/admin-modale.webp)

![Fournisseurs d'authentification](../assets/captures/admin-fournisseurs.webp)

### Import, export, API et réglages

![Import et export CSV ou Excel](../assets/captures/admin-fichiers.webp)

![Jetons d'API](../assets/captures/admin-jetons.webp)

![Paramètres de la collectivité](../assets/captures/admin-parametres.webp)

## La connexion et l'API

Chaque collectivité a sa propre adresse : la page de connexion ne propose aucun choix et ne révèle pas la liste
des clients.

![Page de connexion](../assets/captures/connexion.webp)

![Documentation de l'API](../assets/captures/api-docs.webp)
