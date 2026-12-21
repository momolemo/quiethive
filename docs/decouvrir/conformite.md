# Loi Abeille et conformité

## Ce que dit la loi

L'article 7 de la loi n° 2015-136 du 9 février 2015 relative à la sobriété, à la transparence, à l'information
et à la concertation en matière d'exposition aux ondes électromagnétiques (dite **loi Abeille**) prévoit que,
dans les classes des écoles primaires, les accès sans fil à Internet sont **désactivés lorsqu'ils ne sont pas
utilisés** pour les activités numériques pédagogiques. Les recommandations académiques demandent en pratique
un moyen simple, à la main de l'enseignant.

QuietHive s'adresse d'abord aux écoles, et reste utilisable en collège et en lycée, où les salles ne sont pas
attitrées.

## Comment QuietHive applique la règle

| Exigence | Ce que fait QuietHive |
|---|---|
| Le Wi-Fi est coupé par défaut | Une borne n'émet que si une demande, un créneau ou un test le justifie ; sinon son port PoE (ou sa radio) est coupé. |
| L'enseignant décide | Allumage en un clic pour une durée, ou créneau planifié ; extinction automatique à la fin. |
| Pas d'émission hors temps scolaire | Plages autorisées par établissement (jours, heures) et fermetures (vacances, jours fériés) : en dehors, rien ne s'allume, même planifié. |
| La règle tient dans la durée | Chaque minute, l'état réel de chaque borne est relu et corrigé (redémarrage de switch, manipulation manuelle…). Chaque correction est journalisée. |
| On peut le prouver | Journal horodaté et lisible, statistiques d'émission, heures hors plage, rapport mensuel en PDF, export CSV, API. |

## Les indicateurs à suivre

Le tableau de bord et la page Statistiques donnent, par collectivité, par établissement et par salle :

- **les heures d'émission** sur la période, par jour, par semaine et par salle ;
- **les heures hors des plages autorisées**, dont l'objectif est zéro ;
- **les corrections automatiques**, c'est-à-dire les fois où une borne émettait sans raison et a été coupée ;
- **la part du temps contrôlé**, puisqu'un switch injoignable ou un service arrêté ne permet plus de rien affirmer ;
- **l'énergie estimée non consommée** par les bornes éteintes.

## Le rapport mensuel

Chaque mois, un PDF par école ou pour toute la collectivité, à présenter en conseil d'école ou aux élus :
verdict (« Conforme : aucune émission hors des horaires autorisés », ou les heures à examiner), chiffres clés,
heures d'émission jour par jour (week-ends et vacances grisés), détail par salle, horaires autorisés, vacances
et fermetures du mois, incidents. Il se télécharge depuis la page Statistiques ou par l'API, et peut être
envoyé automatiquement le 1er du mois.

Le verdict ne dit « conforme » que si l'état des bornes a été contrôlé au moins 99 % du temps ; en dessous, il dit
que les relevés sont incomplets et donne la part de temps contrôlée. En fin de plage, une extinction dans les deux
minutes n'est pas comptée comme une émission hors horaires : c'est le délai normal de la boucle.

## Le journal, une preuve lisible

Le journal enregistre tout : allumages et extinctions, demandes et créneaux, corrections automatiques, alertes,
changements de réglages, connexions, imports, appels à l'API, accès de l'opérateur de la plateforme. Chaque ligne
est une phrase qu'un élu, un directeur ou un parent peut lire :

> **14/12/2026 · 8 h 25** — Le Wi-Fi de Salle 01 s'est allumé. *QuietHive, créneau planifié.*
>
> **14/12/2026 · 20 h 46** — Le Wi-Fi de Salle 02 a été éteint automatiquement. La borne émettait alors que rien
> ne le demandait : QuietHive a corrigé.

Les données brutes restent disponibles pour un contrôle (export CSV, API). La durée de conservation se règle par
collectivité, à fixer avec le délégué à la protection des données.

![Journal filtré sur le Wi-Fi et le matériel](../assets/captures/admin-journal.webp)

!!! note "QuietHive n'est pas un avis juridique"
    QuietHive est un outil pour appliquer la règle et la documenter. L'interprétation de la loi pour une situation
    donnée relève de la collectivité et de ses conseils.
