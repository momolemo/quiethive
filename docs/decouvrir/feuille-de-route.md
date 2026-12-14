# Feuille de route

La version 1.0 couvre le pilotage, la planification, la conformité et l'exploitation multi-collectivités.
Prochaines étapes envisagées :

## Pour les écoles

- **Calendrier scolaire officiel** : importer automatiquement les vacances de la zone (A, B, C) et les jours
  fériés, au lieu de les saisir à la main.
- **Prévenir avant l'extinction** : un bandeau « Le Wi-Fi s'éteint dans 5 min » avec un bouton « + 15 min ».
- **Un QR code par salle** : une affiche dans la classe, qui mène directement à la carte de la salle.
- **Droits temporaires** pour les remplaçants, retirés automatiquement à la date prévue.
- **Rapport de conformité** mensuel en PDF, pour le conseil d'école ou les élus.
- **Plages horaires choisies à la création** d'un établissement, avec des modèles (école, collège, mercredi
  libéré), au lieu d'une plage par défaut.

## Pour l'exploitation

- Essais sur du matériel réel (Cisco, HP/Aruba) en plus du labo simulé.
- Coupure programmée sur le switch lui-même la nuit, en filet de sécurité si QuietHive est arrêté.
- Limite des tentatives de connexion partagée entre les nœuds en haute disponibilité.
- Tableaux de bord Grafana et règles d'alerte Prometheus prêts à l'emploi.
- Audit d'accessibilité (RGAA) et de sécurité.

Les idées et retours sont les bienvenus dans les
[tickets du dépôt](https://github.com/momolemo/quiethive/issues).
