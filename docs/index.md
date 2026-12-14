---
title: Le Wi-Fi des classes, seulement quand il sert
hide:
  - navigation
  - toc
---

<div class="qh-hero" markdown>
<div markdown>
<span class="qh-surtitre">Loi Abeille · écoles, collèges, lycées</span>

# Le Wi-Fi des classes, seulement quand il sert.

<p class="qh-accroche">QuietHive coupe et rallume le Wi-Fi de chaque salle à distance, en pilotant les switchs et
les bornes déjà installés. L'enseignant l'allume en un clic ; il s'éteint tout seul. La collectivité garde la
preuve que la loi est respectée.</p>

[Visite en images](decouvrir/visite.md){ .md-button .md-button--primary }
[Installer la démo](technique/installation.md){ .md-button }
</div>

![Les salles d'une école dans QuietHive : une carte par salle, un bouton pour allumer](assets/captures/salles-hero.webp)
</div>

<div class="qh-chiffres">
<div><strong>0</strong>boîtier à acheter ou à poser</div>
<div><strong>1 clic</strong>pour allumer une salle</div>
<div><strong>1 min</strong>entre deux vérifications de chaque borne</div>
<div><strong>100 %</strong>des actions dans le journal</div>
</div>

## Pourquoi QuietHive

L'article 7 de la loi n° 2015-136 du 9 février 2015, dite **loi Abeille**, impose de désactiver le Wi-Fi des
classes des écoles primaires lorsqu'il ne sert pas aux activités pédagogiques. Les solutions habituelles
ajoutent un boîtier entre le switch et chaque borne : du matériel à acheter, à poser et à maintenir, salle par
salle.

QuietHive part d'un constat simple : **les switchs et les contrôleurs Wi-Fi savent déjà couper une borne.** Il
suffit de leur demander au bon moment, et de le prouver.

<div class="grid cards qh-deux" markdown>

-   :material-access-point-off:{ .lg } **Aucun matériel ajouté**

    ---

    QuietHive coupe l'alimentation PoE du port de la borne (SNMP ou SSH) ou sa radio par le contrôleur. Cisco,
    HP/Aruba et tout switch PoE standard ; un nouveau modèle s'ajoute par un profil, sans programmer.

-   :material-gesture-tap:{ .lg } **Deux clics pour l'enseignant**

    ---

    Une carte par salle, un bouton « Allumer », une durée. Le Wi-Fi s'éteint tout seul à la fin. Des créneaux
    peuvent être planifiés à l'avance, une fois ou chaque semaine.

-   :material-shield-check:{ .lg } **La règle tient toute seule**

    ---

    Chaque minute, QuietHive vérifie l'état réel de chaque borne et corrige l'écart : une borne rallumée par un
    redémarrage de switch est recoupée, hors des horaires autorisés rien ne s'allume.

-   :material-file-document-check:{ .lg } **La preuve, en clair**

    ---

    Journal lisible par tous (« Le Wi-Fi de la Salle 01 s'est éteint, fin du créneau »), statistiques
    d'émission, heures hors plage (objectif zéro), alertes, export CSV.

</div>

<div class="qh-bloc" markdown>
<div markdown>
## Pour l'enseignant : allumer, c'est tout

L'enseignant voit les salles où il a le droit d'allumer. Il choisit une durée (30 min, 1 h, 1 h 30, 2 h) ;
la borne démarre et la carte l'indique. Le Wi-Fi s'éteint tout seul à la fin de la durée, ou plus tôt si la
plage autorisée se termine. Cinq minutes avant, la carte prévient : un clic sur **+ 15 min** suffit pour
finir l'activité.

Hors des horaires autorisés et pendant les vacances, la carte est grisée et dit **à partir de quand** le
Wi-Fi pourra s'allumer. Planifier un créneau reste possible.

[Guide de l'enseignant](guides/enseignant.md)
</div>

![Choix de la durée d'allumage](assets/captures/enseignant-allumer.webp)
</div>

<div class="qh-bloc inverse" markdown>
<div markdown>
## Pour le directeur : qui allume quoi, et quand

Le directeur attribue les salles aux enseignants (allumer, planifier), suit l'activité de son école sur un
tableau de bord et consulte le journal et les statistiques de ses salles. En collège ou en lycée, où les
salles ne sont pas attitrées, tous les enseignants de l'établissement peuvent allumer toutes ses salles.

[Guide du directeur](guides/directeur.md)
</div>

![Tableau de bord du directeur](assets/captures/directeur-tableau.webp)
</div>

<div class="qh-bloc" markdown>
<div markdown>
## Pour la collectivité : un journal qui prouve

Tout est enregistré : allumages, extinctions, créneaux, corrections automatiques, changements de réglages,
connexions. Le journal est écrit **pour être lu par un élu, un directeur ou un parent**, sans identifiant
technique. Les statistiques donnent les heures d'émission par salle et par semaine, et l'énergie non consommée.

[Loi Abeille et conformité](decouvrir/conformite.md)
</div>

![Journal des changements d'état du Wi-Fi, avec une correction automatique](assets/captures/admin-journal.webp)
</div>

<div class="qh-bloc inverse" markdown>
<div markdown>
## Sur le téléphone, en clair ou en sombre

L'interface s'adapte au téléphone et à la tablette, en thème clair ou sombre. Chaque état est signalé par une
couleur, une icône **et** un libellé, jamais par la couleur seule.
</div>

<div class="qh-mobiles" markdown>
![QuietHive sur téléphone, thème clair](assets/captures/mobile-clair.webp)
![QuietHive sur téléphone, thème sombre](assets/captures/mobile-sombre.webp)
</div>
</div>

## Pensé pour les services informatiques

<div class="grid cards" markdown>

-   :material-domain:{ .lg } **Plusieurs collectivités, une instance**

    ---

    Une adresse par collectivité, isolation des données par PostgreSQL (sécurité au niveau des lignes), accès
    de l'opérateur journalisé et visible par la collectivité. Ou une instance autonome chez vous.

-   :material-account-key:{ .lg } **Vos comptes, vos annuaires**

    ---

    Comptes locaux avec double authentification, LDAP / Active Directory, OIDC (ENT, Entra ID, Keycloak,
    Google). Rôles déduits des groupes.

-   :material-lock:{ .lg } **Secrets à part**

    ---

    Les identifiants des switchs sont dans OpenBao. L'interface web les écrit sans pouvoir les relire ; seul le
    processus de pilotage les lit, et lui seul joint le réseau des écoles.

-   :material-api:{ .lg } **API d'abord**

    ---

    Tout ce que fait l'interface, l'API REST le fait aussi (un test le vérifie) : jetons à portée limitée,
    OIDC client credentials, documentation OpenAPI.

-   :material-file-import:{ .lg } **Import et export**

    ---

    Établissements, salles, bornes, switchs, comptes et droits en CSV ou Excel, avec simulation avant écriture
    et erreurs ligne par ligne.

-   :material-chart-line:{ .lg } **Supervision**

    ---

    Métriques Prometheus, alertes par courriel (switch injoignable, écart non corrigé, émission hors plage),
    haute disponibilité avec plusieurs nœuds.

</div>

<div class="qh-galerie" markdown>
<figure markdown>
[![Switchs et contrôleurs](assets/captures/admin-equipements.webp)](assets/captures/admin-equipements.webp)
<figcaption>Switchs et contrôleurs, avec leur état</figcaption>
</figure>
<figure markdown>
[![Profil constructeur](assets/captures/admin-profil.webp)](assets/captures/admin-profil.webp)
<figcaption>Un nouveau modèle de switch par un profil, testé sur un vrai port</figcaption>
</figure>
<figure markdown>
[![Alertes](assets/captures/admin-alertes.webp)](assets/captures/admin-alertes.webp)
<figcaption>Alertes ouvertes, fermées d'elles-mêmes au retour à la normale</figcaption>
</figure>
</div>

<div class="qh-cta" markdown>
## Logiciel libre, prêt à essayer

QuietHive est publié sous licence **AGPL-3.0**. Une démonstration complète tourne sur un seul serveur avec
Docker : deux collectivités fictives, des switchs Cisco et HP simulés, un annuaire et un fournisseur OIDC de
test.

[Installer la démo](technique/installation.md){ .md-button .md-button--primary }
[Voir le code](https://github.com/momolemo/quiethive){ .md-button }
</div>
