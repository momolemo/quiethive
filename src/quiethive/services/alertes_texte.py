"""Alertes en phrases : ce qui se passe, où (salles, écoles), pourquoi si on le sait, et quoi faire.

Le message brut de la boucle (avec l'erreur technique) reste disponible en « détail technique ».
"""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ..models import Alerte, Borne, Equipement, Salle

# cause probable, d'après le texte de l'erreur (pilotes SSH, SNMP, HTTP)
CAUSES: list[tuple[str, str]] = [
    (r"auth|permission denied|access denied|login|password|\b401\b|\b403\b|credential",
     "les identifiants de connexion sont refusés"),
    (r"secret|openbao|vault|coffre", "les identifiants sont introuvables dans le coffre-fort"),
    (r"timed? ?out|timeout|délai|no response|request timed|pas de réponse", "il ne répond pas dans le délai (éteint, débranché ou "
     "bloqué par un pare-feu)"),
    (r"refused|refusée|reset by peer", "la connexion est refusée (service SSH, SNMP ou HTTPS désactivé, ou port "
     "différent)"),
    (r"no route|unreachable|injoignable|network is down", "le réseau ne permet pas de le joindre (route ou VLAN)"),
    (r"name or service not known|getaddrinfo|nodename|resolve", "son nom ne se résout pas (DNS)"),
    (r"certificate|ssl|tls", "son certificat est refusé"),
    (r"invalid input|unknown command|% invalid|syntax", "il refuse une commande du profil constructeur (modèle ou "
     "version différents)"),
    (r"port .*(introuvable|not found|inconnu)|no such (port|interface)", "le port déclaré n'existe pas sur cet "
     "équipement"),
]


def cause(message: str) -> str | None:
    m = message.lower()
    for motif, texte in CAUSES:
        if re.search(motif, m):
            return texte
    return None


@dataclass
class AlerteTexte:
    titre: str
    explication: str
    conseil: str
    lieu: str               # salles et écoles concernées, ou ""
    technique: str          # message brut de la boucle


def _type_eq(e: Equipement | None) -> str:
    return "le contrôleur Wi-Fi" if e is not None and e.type == "controleur" else "le switch"


def _lieu(salles: list[Salle]) -> str:
    if not salles:
        return ""
    par_etab: dict[str, list[str]] = {}
    for s in sorted(salles, key=lambda x: (x.etablissement.nom, x.nom)):
        par_etab.setdefault(s.etablissement.nom, []).append(s.nom)
    return " ; ".join(f"{e} : {', '.join(ss)}" for e, ss in par_etab.items())


def rediger(a: Alerte, eq: Equipement | None, borne: Borne | None, salles: list[Salle]) -> AlerteTexte:
    lieu = _lieu(salles)
    pourquoi = cause(a.message)
    nom_eq = f"{_type_eq(eq)} « {eq.nom} »" if eq else "un équipement"
    if a.type == "injoignable":
        titre = f"{nom_eq[0].upper()}{nom_eq[1:]} ne répond pas"
        expl = ("Ses bornes ne peuvent plus être pilotées : leur Wi-Fi reste dans l'état où il était."
                + (f" Cause probable : {pourquoi}." if pourquoi else ""))
        conseil = ("Vérifiez qu'il est allumé et relié au réseau"
                   + (f", puis son adresse ({eq.ip}) et ses identifiants" if eq else "")
                   + " dans Parc → Switchs et contrôleurs. L'alerte se ferme toute seule dès qu'il répond.")
    elif a.type == "hors_plage":
        nom = f"La borne « {borne.libelle} »" if borne else "Une borne"
        titre = f"{nom} émet en dehors des horaires autorisés"
        expl = ("Elle était allumée au dernier relevé, et son extinction a échoué ou son équipement ne répond plus. "
                "QuietHive essaie de l'éteindre à chaque passage." + (f" Cause probable : {pourquoi}." if pourquoi else ""))
        conseil = ("Si l'alerte reste ouverte, vérifiez le port de la borne sur le switch, et utilisez « Tester » sur "
                   "la fiche de la salle.")
    elif a.cle.startswith("retiree:"):
        titre = "Une borne retirée de QuietHive n'a pas pu être éteinte"
        expl = ("Elle émet peut-être encore, sans que rien ne la pilote."
                + (f" Cause probable : {pourquoi}." if pourquoi else ""))
        conseil = f"Coupez son port PoE directement sur {nom_eq}, ou débranchez la borne."
    elif a.cle.startswith("identite:"):
        titre = f"{nom_eq[0].upper()}{nom_eq[1:]} n'est peut-être plus le même"
        expl = ("Il ne présente plus l'identité que QuietHive connaît. Par sécurité, son mot de passe ne lui a pas été "
                "envoyé, et ses bornes ne sont plus pilotées.")
        conseil = ("S'il vient d'être remplacé, réinitialisé ou mis à jour, acceptez sa nouvelle identité sur sa fiche, "
                   "dans Parc → Switchs et contrôleurs. Sinon, n'acceptez pas et prévenez votre service informatique : "
                   "une autre machine a pu prendre sa place.")
    elif a.cle.startswith("erreur:"):
        titre = f"Le pilotage de {nom_eq} a échoué"
        expl = ("QuietHive n'a pas pu lire ou changer l'état de ses bornes."
                + (f" Cause probable : {pourquoi}." if pourquoi else ""))
        conseil = ("Vérifiez son profil constructeur et ses identifiants dans Parc → Switchs et contrôleurs ; "
                   "« Lire les ports réels » permet de tester la connexion.")
    else:   # écart non corrigé sur une borne
        nom = f"La borne « {borne.libelle} »" if borne else "Une borne"
        titre = f"{nom} n'a pas pu être remise dans l'état voulu"
        expl = ("QuietHive a demandé de l'allumer ou de l'éteindre, sans succès."
                + (f" Cause probable : {pourquoi}." if pourquoi else ""))
        conseil = "Utilisez « Tester » sur la fiche de la salle ; si le port refuse, vérifiez le profil constructeur."
    return AlerteTexte(titre, expl, conseil, lieu, a.message)


async def rediger_toutes(db: AsyncSession, alertes: list[Alerte]) -> dict[uuid.UUID, AlerteTexte]:
    """Textes de plusieurs alertes, en chargeant d'un coup équipements, bornes et salles concernés."""
    eq_ids = {a.equipement_id for a in alertes if a.equipement_id}
    b_ids = {a.borne_id for a in alertes if a.borne_id}
    eqs = {e.id: e for e in (await db.scalars(select(Equipement).where(Equipement.id.in_(eq_ids)))).all()} \
        if eq_ids else {}
    opts = selectinload(Borne.salles).selectinload(Salle.etablissement)
    bornes = {b.id: b for b in (await db.scalars(select(Borne).options(opts).where(Borne.id.in_(b_ids)))).all()} \
        if b_ids else {}
    # salles servies par un équipement (alerte sans borne)
    par_eq: dict[uuid.UUID, list[Salle]] = {}
    if eq_ids:
        for b in (await db.scalars(select(Borne).options(opts).where(
                (Borne.switch_id.in_(eq_ids)) | (Borne.controleur_id.in_(eq_ids))))).all():
            for e in {b.switch_id, b.controleur_id} & eq_ids:
                par_eq.setdefault(e, []).extend(b.salles)
    out = {}
    for a in alertes:
        b = bornes.get(a.borne_id)
        salles = list(b.salles) if b else list({s.id: s for s in par_eq.get(a.equipement_id, [])}.values())
        out[a.id] = rediger(a, eqs.get(a.equipement_id), b, salles)
    return out
