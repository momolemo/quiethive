# API

Toute action de l'interface existe dans l'API REST `/api/v1` ; un test le vérifie. La documentation OpenAPI
est servie par chaque instance sur `/api/docs`.

![Documentation de l'API](../assets/captures/api-docs.webp)

## Authentification

- **Jetons personnels ou de compte de service** : `Authorization: Bearer qh_…`, créés dans *Mon compte* ou
  *Réglages → Jetons d'API*. Portées *lecture*, *pilotage*, *admin* ; date d'expiration ; révocation ; limite de
  débit. Chaque appel est journalisé avec le nom du jeton.
- **OIDC client credentials** : un jeton émis par le fournisseur d'identité de la collectivité, rattaché à un
  compte de service.

Un jeton ne vaut que sur l'adresse de sa collectivité.

Le jeton personnel d'un compte d'annuaire répond `401` (« jeton suspendu ») quand l'annuaire LDAP ne reconnaît plus son
propriétaire, ou quand celui-ci ne s'est pas connecté depuis 30 jours (OIDC). Pour un outil permanent, utilisez un
jeton de **compte de service**, qui ne dépend de personne.

Un switch SSH remplacé ou réinitialisé expose sa nouvelle identité dans `empreinte_ssh_refusee`
(`GET /equipements/{id}`) ; `POST /equipements/{id}/identite` avec cette `empreinte` l'accepte.

## Exemples

```sh
# Salles visibles et leur état
curl -H "Authorization: Bearer $QH_JETON" https://ma-commune.quiethive.fr/api/v1/salles

# Allumer une salle pendant 60 minutes (portée « pilotage »)
curl -X POST -H "Authorization: Bearer $QH_JETON" -H "Content-Type: application/json" \
     -d '{"duree_min": 60}' https://ma-commune.quiethive.fr/api/v1/salles/<id>/allumage

# Vacances et jours fériés officiels à venir pour la collectivité
curl -H "Authorization: Bearer $QH_JETON" https://ma-commune.quiethive.fr/api/v1/calendrier-officiel

# Repousser l'extinction de 15 minutes (ou {"minutes": 30}), sans dépasser la plage autorisée
curl -X POST -H "Authorization: Bearer $QH_JETON" https://ma-commune.quiethive.fr/api/v1/salles/<id>/prolongation

# QR code de l'affiche d'une salle (SVG, logo au centre), et nouvelle adresse si une affiche est perdue
curl -H "Authorization: Bearer $QH_JETON" "https://ma-commune.quiethive.fr/api/v1/salles/<id>/qr.svg?taille_cm=7" -o salle.svg
curl -X POST -H "Authorization: Bearer $QH_JETON" https://ma-commune.quiethive.fr/api/v1/salles/<id>/code

# Remplaçant : mêmes salles que l'enseignant absent jusqu'au 19 décembre inclus
curl -X POST -H "Authorization: Bearer $QH_JETON" -H "Content-Type: application/json" \
     -d '{"remplacant_id": "<id>", "remplace_id": "<id>", "fin": "2026-12-19"}' \
     https://ma-commune.quiethive.fr/api/v1/droits/remplacement

# Rapport de conformité de novembre 2026 en PDF (vide : le mois précédent)
curl -H "Authorization: Bearer $QH_JETON" -o rapport.pdf \
     "https://ma-commune.quiethive.fr/api/v1/rapport-conformite?mois=2026-11"

# Journal, avec le texte lisible de chaque événement
curl -H "Authorization: Bearer $QH_JETON" "https://ma-commune.quiethive.fr/api/v1/journal?categorie=etat"
```
