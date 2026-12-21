"""Métriques Prometheus du worker."""
from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram

LOOP = Histogram("quiethive_boucle_duree_secondes", "Durée d'un passage complet de la boucle",
                 buckets=(0.1, 0.5, 1, 2, 5, 10, 20, 30, 60, 120))
DERNIER_PASSAGE = Gauge("quiethive_dernier_passage_timestamp_secondes",
                        "Dernier passage réussi de la boucle, en secondes depuis 1970 (0 : aucun depuis le démarrage)")
LOOP_EQUIP = Histogram("quiethive_equipement_duree_secondes", "Durée du passage sur un équipement",
                       buckets=(0.05, 0.1, 0.5, 1, 2, 5, 10, 30))
INJOIGNABLES = Gauge("quiethive_equipements_injoignables", "Équipements injoignables", ["tenant"])
BORNES_ON = Gauge("quiethive_bornes_emettant", "Bornes qui émettent", ["tenant"])
ECARTS_OUVERTS = Gauge("quiethive_ecarts_non_corriges", "Bornes dont l'état réel diffère de l'état voulu", ["tenant"])
CORRECTIONS = Counter("quiethive_ecarts_corriges_total", "Écarts corrigés par la boucle")
ECARTS = Counter("quiethive_ecarts_echecs_total", "Échecs de correction d'un écart")
TACHES = Counter("quiethive_taches_total", "Tâches exécutées", ["type", "statut"])


def update_tenant(slug: str, equips, bornes) -> None:
    INJOIGNABLES.labels(slug).set(sum(1 for e in equips if e.etat == "injoignable"))
    BORNES_ON.labels(slug).set(sum(1 for b in bornes if b.etat_reel))
    ECARTS_OUVERTS.labels(slug).set(sum(1 for b in bornes if b.etat_voulu is not None
                                        and b.etat_reel is not None and b.etat_voulu != b.etat_reel))
CALENDRIER_MAJ = Gauge("quiethive_calendrier_maj_timestamp_secondes",
                       "Dernier téléchargement réussi du calendrier officiel, en secondes depuis 1970")
CERTIFICAT_EXPIRE = Gauge("quiethive_certificat_expiration_timestamp_secondes",
                          "Expiration du certificat HTTPS fourni (QH_TLS_CERT_FILE), en secondes depuis 1970")
