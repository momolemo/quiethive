"""Mise en mots du journal pour des lecteurs non techniques (directeurs, admins de collectivité).

Le journal reste stocké tel quel (catégorie, action, origine, identifiants, détails JSON) : c'est la preuve
de conformité et ce que lit l'API. Ce module en tire, pour l'affichage et l'export CSV :
- un type d'événement compréhensible (« Wi-Fi et matériel », « Demandes et créneaux »…) ;
- une phrase (« Le Wi-Fi de Salle 01 s'est allumé. ») et une précision éventuelle ;
- qui a agi, en clair (« Mme Martin », « QuietHive, automatiquement ») et comment (« depuis l'application ») ;
- un détail technique (adresse IP, port, message d'erreur, requête API), réservé aux admins.
Aucun identifiant interne (UUID) n'apparaît dans le texte : ils sont remplacés par des noms.
"""
from __future__ import annotations

import datetime as dt
import re
import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select

from ..models import (Borne, Equipement, GroupeSalles, GroupeUtilisateurs, JetonApi, Journal, Salle, SalleBorne,
                      Utilisateur)
from .ctx import Ctx
from .temps import JOURS, MOIS, fmt_h, local

# Catégorie : libellé, icône Tabler, couleur de badge
CATEGORIES: dict[str, tuple[str, str, str]] = {
    "etat": ("Wi-Fi et matériel", "wifi", "secondary"),
    "pilotage": ("Demandes et créneaux", "hand-click", "blue"),
    "config": ("Réglages", "settings", "secondary"),
    "auth": ("Connexions", "login-2", "secondary"),
    "plateforme": ("Administration de la plateforme", "building-community", "secondary"),
    "alerte": ("Alertes", "alert-triangle", "red"),
    "import": ("Imports de fichiers", "file-import", "secondary"),
    "api": ("Applications connectées (API)", "plug-connected", "secondary"),
}

ROLES = {"enseignant": "enseignant", "directeur": "directeur", "admin": "administrateur de la collectivité",
         "service": "compte de service"}
METHODES_CONNEXION = {"local": "mot de passe", "ldap": "l'annuaire", "oidc": "l'ENT"}
TYPES_FOURNISSEUR = {"local": "comptes locaux", "ldap": "annuaire LDAP / Active Directory", "oidc": "ENT / OpenID Connect"}
PORTEES = {"lecture": "lecture", "pilotage": "pilotage", "admin": "administration"}
CHAMPS_UTILISATEUR = {"nom": "nom", "email": "adresse e-mail", "role": "rôle", "etablissement_id": "établissement",
                      "actif": "activation", "mot_de_passe": "mot de passe", "totp_exige": "double authentification",
                      "role_force": "rôle imposé", "provider_id": "mode de connexion", "login": "identifiant"}
PARAMETRES = {"nom": "nom de la collectivité", "totp_politique": "double authentification",
              "prealumage_min": "pré-allumage", "demarrage_s": "temps de démarrage des bornes",
              "duree_max_min": "durée maximale d'allumage", "durees_min": "durées proposées",
              "retention_mesures_j": "conservation des mesures", "retention_journal_j": "conservation du journal",
              "alertes_emails": "destinataires des alertes", "academie": "académie (vacances scolaires)",
              "feries_zone": "jours fériés", "session_appareil_j": "durée « rester connecté »",
              "rapport_mensuel": "envoi du rapport mensuel"}
IMPORTS = {"salles-bornes": "salles et bornes", "utilisateurs-droits": "comptes et droits", "switchs": "switchs"}
TESTS_PROFIL = {"etat": "lecture de l'état d'un port", "couper": "coupure d'un port", "rallumer": "rallumage d'un port"}

# Comment l'action a été faite (colonne « Par », seconde ligne), selon l'origine enregistrée
COMMENT = {"ui": "depuis l'application", "api": "par l'API", "cli": "en ligne de commande",
           "import": "par import de fichier", "auth": "", "plateforme": "console de la plateforme",
           "test": "test depuis les réglages", "worker": "automatiquement"}
# Pour les changements d'état faits par la boucle : pourquoi la borne a changé d'état
POURQUOI = {"clic": "suite à une demande dans l'application", "api": "suite à une demande par l'API",
            "creneau": "créneau planifié", "plage": "hors des horaires autorisés",
            "fin": "fin de l'allumage ou du créneau", "test": "test de la borne",
            "boucle": "automatiquement"}

UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)


@dataclass
class Ligne:
    j: Journal
    type: str
    icone: str
    couleur: str
    phrase: str
    precision: str = ""
    qui: str = ""
    comment: str = ""
    technique: str = ""
    correction: bool = False     # la boucle a corrigé un écart : mis en évidence

    @property
    def ts(self) -> dt.datetime:
        return self.j.ts


@dataclass
class _Noms:
    users: dict[uuid.UUID, Utilisateur] = field(default_factory=dict)
    salles: dict[uuid.UUID, str] = field(default_factory=dict)
    bornes: dict[uuid.UUID, str] = field(default_factory=dict)
    equipements: dict[uuid.UUID, Equipement] = field(default_factory=dict)
    groupes_u: dict[uuid.UUID, str] = field(default_factory=dict)
    groupes_s: dict[uuid.UUID, str] = field(default_factory=dict)
    jetons: dict[uuid.UUID, str] = field(default_factory=dict)
    salles_de_borne: dict[uuid.UUID, list[str]] = field(default_factory=dict)

    def salle(self, v: Any, defaut: str = "une salle supprimée") -> str:
        u = _uuid(v)
        return self.salles.get(u, defaut) if u else defaut

    def user(self, v: Any) -> str:
        u = self.users.get(_uuid(v)) if _uuid(v) else None
        return _nom_user(u) if u else "un compte supprimé"


def _uuid(v: Any) -> uuid.UUID | None:
    if isinstance(v, uuid.UUID):
        return v
    try:
        return uuid.UUID(str(v))
    except (TypeError, ValueError):
        return None


def _nom_user(u: Utilisateur) -> str:
    return u.nom or u.login


def _date(v: Any) -> str:
    """« lundi 7 décembre 2026 » depuis une date ou un datetime ISO."""
    try:
        s = str(v)
        d = local(dt.datetime.fromisoformat(s)).date() if "T" in s else dt.date.fromisoformat(s)
    except (TypeError, ValueError):
        return str(v)
    return f"{JOURS[d.weekday()]} {d.day}{'er' if d.day == 1 else ''} {MOIS[d.month - 1]} {d.year}"


def _heure(v: Any) -> str:
    try:
        s = str(v)
        if "T" in s:
            return fmt_h(dt.datetime.fromisoformat(s))
        t = dt.time.fromisoformat(s)
        return f"{t.hour} h {t.minute:02d}" if t.minute else f"{t.hour} h"
    except (TypeError, ValueError):
        return str(v)


def _jours(js: Any) -> str:
    try:
        js = sorted(int(x) for x in js)
    except (TypeError, ValueError):
        return ""
    if js == list(range(7)):
        return "tous les jours"
    if len(js) > 2 and js == list(range(js[0], js[-1] + 1)):
        return f"du {JOURS[js[0]]} au {JOURS[js[-1]]}"
    noms = [JOURS[x] for x in js]
    return "le " + (", ".join(noms[:-1]) + " et " + noms[-1] if len(noms) > 1 else noms[0])


def _duree(minutes: Any) -> str:
    try:
        m = int(minutes)
    except (TypeError, ValueError):
        return ""
    h, r = divmod(m, 60)
    if not h:
        return f"{m} min"
    return f"{h} h" + (f" {r:02d}" if r else "")


def _liste(xs: list[str]) -> str:
    xs = [x for x in xs if x]
    return ", ".join(xs[:-1]) + " et " + xs[-1] if len(xs) > 1 else (xs[0] if xs else "")


def _pluriel(n: int, mot: str, pl: str | None = None) -> str:
    return f"{n} {mot if n <= 1 else (pl or mot + 's')}"


async def _noms(ctx: Ctx, entries: list[Journal]) -> _Noms:
    ids: dict[str, set[uuid.UUID]] = {k: set() for k in ("u", "s", "b", "e", "gu", "gs", "j")}
    for j in entries:
        d = j.details or {}
        for k, v in (("u", j.utilisateur_id), ("s", j.salle_id), ("b", j.borne_id), ("e", j.equipement_id),
                     ("j", j.jeton_id), ("u", d.get("utilisateur_id")), ("s", d.get("salle_id")),
                     ("gu", d.get("groupe_utilisateurs_id")), ("gs", d.get("groupe_salles_id"))):
            if (u := _uuid(v)) is not None:
                ids[k].add(u)
        for v in d.get("salles") or []:
            if (u := _uuid(v)) is not None:
                ids["s"].add(u)
        if j.categorie == "api":
            for m in UUID_RE.findall(str(d.get("chemin", j.action))):
                for k in ("s", "b", "e", "u"):
                    ids[k].add(uuid.UUID(m))
    n, db = _Noms(), ctx.db
    if ids["u"]:
        n.users = {u.id: u for u in (await db.scalars(select(Utilisateur).where(Utilisateur.id.in_(ids["u"])))).all()}
    if ids["s"]:
        n.salles = dict((await db.execute(select(Salle.id, Salle.nom).where(Salle.id.in_(ids["s"])))).all())
    if ids["b"]:
        n.bornes = dict((await db.execute(select(Borne.id, Borne.libelle).where(Borne.id.in_(ids["b"])))).all())
        for bid, nom in (await db.execute(select(SalleBorne.borne_id, Salle.nom).join(
                Salle, Salle.id == SalleBorne.salle_id).where(SalleBorne.borne_id.in_(ids["b"])))).all():
            n.salles_de_borne.setdefault(bid, []).append(nom)
    if ids["e"]:
        n.equipements = {e.id: e for e in (await db.scalars(select(Equipement).where(Equipement.id.in_(ids["e"])))).all()}
    if ids["gu"]:
        n.groupes_u = dict((await db.execute(select(GroupeUtilisateurs.id, GroupeUtilisateurs.nom).where(
            GroupeUtilisateurs.id.in_(ids["gu"])))).all())
    if ids["gs"]:
        n.groupes_s = dict((await db.execute(select(GroupeSalles.id, GroupeSalles.nom).where(
            GroupeSalles.id.in_(ids["gs"])))).all())
    if ids["j"]:
        n.jetons = dict((await db.execute(select(JetonApi.id, JetonApi.nom).where(JetonApi.id.in_(ids["j"])))).all())
    return n


def _qui(j: Journal, n: _Noms) -> tuple[str, str]:
    """(qui, comment) en clair."""
    a = j.acteur or ""
    if a == "worker":
        return "QuietHive", POURQUOI.get(j.origine, "automatiquement") if j.categorie == "etat" else "automatiquement"
    if a.startswith("plateforme:"):
        return "Administrateur de la plateforme", a.split(":", 1)[1]
    if j.action == "echec_connexion":
        return f"« {a} »", "identifiant saisi"
    if a in ("demo", "cli"):
        return "Installation", "en ligne de commande"
    u = n.users.get(j.utilisateur_id) if j.utilisateur_id else None
    qui = _nom_user(u) if u else a
    comment = COMMENT.get(j.origine, "")
    if j.action == "connexion":
        m = str((j.details or {}).get("methode", ""))
        par = METHODES_CONNEXION.get(m.split("+")[0], "")
        comment = (f"par {par}" if par else "") + (" et double authentification" if "+totp" in m else "")
    if (j.details or {}).get("canal") == "api" or j.origine == "api":
        comment = "par l'API"
        if j.jeton_id and j.jeton_id in n.jetons:
            comment += f" (jeton « {n.jetons[j.jeton_id]} »)"
    return qui, comment


def _mot_eq(j: Journal, n: _Noms) -> str:
    e = n.equipements.get(j.equipement_id) if j.equipement_id else None
    return "contrôleur de bornes" if e is not None and e.type == "controleur" else "switch"


def _salles_borne(j: Journal, n: _Noms) -> str:
    noms = n.salles_de_borne.get(j.borne_id, []) if j.borne_id else []
    return _liste(sorted(noms))


def _phrase(j: Journal, n: _Noms) -> tuple[str, str, str]:
    """(phrase, précision, technique)."""
    d: dict[str, Any] = j.details or {}
    a = j.action
    salle = d.get("salle") or (n.salle(j.salle_id) if j.salle_id else "")
    nom = d.get("nom", "")

    # --- Wi-Fi et matériel -------------------------------------------------
    if a in ("allumage", "extinction"):
        ou = _salles_borne(j, n)
        borne = d.get("borne") or n.bornes.get(j.borne_id, "")
        cible = f"de {ou}" if ou else f"de la borne {borne}"
        tech = " ; ".join(x for x in (f"borne {borne}" if borne else "", f"port {d['port']}" if d.get("port") else "",
                                      f"switch {d['equipement']}" if d.get("equipement") else "") if x)
        if j.origine == "boucle":
            if a == "allumage":
                return (f"Le Wi-Fi {cible} a été rallumé automatiquement.",
                        "La borne était éteinte alors qu'elle devait émettre : QuietHive a corrigé.", tech)
            return (f"Le Wi-Fi {cible} a été éteint automatiquement.",
                    "La borne émettait alors que rien ne le demandait : QuietHive a corrigé.", tech)
        if a == "allumage":
            return f"Le Wi-Fi {cible} s'est allumé.", "", tech
        if j.origine == "test":
            return f"Le Wi-Fi {cible} a été coupé pour un test.", "", tech
        return f"Le Wi-Fi {cible} s'est éteint.", "", tech
    if a == "equipement_injoignable":
        eq = d.get("equipement") or ""
        return (f"Le {_mot_eq(j, n)} {eq} ne répond plus.",
                "Les bornes qui y sont branchées ne peuvent plus être allumées ni éteintes.", str(d.get("erreur", "")))
    if a == "equipement_joignable":
        return f"Le {_mot_eq(j, n)} {d.get('equipement', '')} répond de nouveau.", "", ""

    # --- Demandes et créneaux ----------------------------------------------
    if a == "allumage_demande":
        fin = f", jusqu'à {_heure(d['jusqu_a'])}" if d.get("jusqu_a") else ""
        return f"Allumage du Wi-Fi demandé pour {salle}, pendant {_duree(d.get('duree_min'))}{fin}.", "", ""
    if a == "prolongation":
        fin = f", jusqu'à {_heure(d['jusqu_a'])}" if d.get("jusqu_a") else ""
        return f"Wi-Fi prolongé de {_duree(d.get('minutes'))} pour {salle}{fin}.", "", ""
    if a == "extinction_demande":
        return f"Extinction du Wi-Fi demandée pour {salle}.", "", ""
    if a in ("creneau_cree", "creneau_modifie", "creneau_supprime"):
        verbe = {"creneau_cree": "planifié", "creneau_modifie": "modifié", "creneau_supprime": "supprimé"}[a]
        quand = ""
        if d.get("debut"):
            quand = f"{_date(d['debut'])}, de {_heure(d['debut'])} à {_heure(d.get('fin'))}"
        prec = ""
        if d.get("hebdo"):
            prec = "Toutes les semaines" + (f" jusqu'au {_date(d['jusqu_au'])}" if d.get("jusqu_au") else "") + "."
        return f"Créneau {verbe} pour {salle}" + (f" : {quand}." if quand else "."), prec, ""
    if a == "occurrence_annulee":
        return f"Créneau du {_date(d.get('date'))} annulé pour {salle}.", "Les autres semaines sont conservées.", ""

    # --- Réglages -----------------------------------------------------------
    simples = {
        "etablissement_cree": "Établissement créé : {nom}.", "etablissement_modifie": "Établissement modifié : {nom}.",
        "etablissement_supprime": "Établissement supprimé : {nom}.",
        "salle_creee": "Salle créée : {nom}.", "salle_modifiee": "Salle modifiée : {nom}.",
        "salle_supprimee": "Salle supprimée : {nom}.",
        "fournisseur_supprime": "Mode de connexion supprimé : {nom}.",
        "groupe_utilisateurs_supprime": "Groupe d'utilisateurs supprimé : {nom}.",
        "groupe_salles_supprime": "Groupe de salles supprimé : {nom}.",
        "profil_supprime": "Profil de switch supprimé : {profil}.",
        "profil_enregistre": "Profil de switch enregistré : {profil}.",
        "jeton_revoque": "Jeton d'accès à l'API révoqué : « {nom} ».",
        "tenant_cree": "Collectivité créée : {nom}.",
    }
    if a == "code_salle_renouvele":
        return (f"Nouvelle affiche QR pour {d.get('salle', '')}.",
                "Les affiches imprimées avant ne mènent plus à la salle.", "")
    if a == "sessions_fermees":
        return "Déconnexion de tous les appareils.", "Toutes les sessions du compte ont été fermées.", ""
    if a == "etablissement_modifie" and "calendrier_officiel" in d:
        return (f"Établissement modifié : {nom}.",
                "Suit désormais le calendrier officiel (vacances et jours fériés)." if d["calendrier_officiel"]
                else "Ne suit plus le calendrier officiel : le Wi-Fi peut s'allumer pendant les vacances.", "")
    if a in simples:
        return simples[a].format(nom=nom, profil=d.get("profil", "")), "", ""
    if a in ("equipement_modifie", "equipement_supprime", "secret_remplace"):
        mot = _mot_eq(j, n)
        if a == "secret_remplace":
            return f"Identifiants de connexion du {mot} {nom} remplacés.", "", ""
        verbe = "modifié" if a == "equipement_modifie" else "retiré"
        return f"{mot.capitalize()} {verbe} : {nom}.", "", f"adresse {d['ip']}" if d.get("ip") else ""
    if a == "identite_retenue":
        return (f"Identité du switch {nom} enregistrée à la première connexion.",
                "Elle sera vérifiée avant chaque envoi du mot de passe.", str(d.get("empreinte", "")))
    if a == "identite_acceptee":
        return (f"Nouvelle identité du switch {nom} acceptée.", "Il avait été remplacé, réinitialisé ou mis à jour.",
                f"{d.get('avant', '')} → {d.get('empreinte', '')}")
    if a == "pilotage_interrompu":
        return (f"Le pilotage a repris après une interruption, depuis le {_date(d.get('debut'))} à {_heure(d.get('debut'))}.",
                "Pendant ce temps, l'état du Wi-Fi n'a pas été contrôlé.", "")
    if a == "borne_retiree_eteinte":
        return (f"La borne retirée {d.get('borne', '')} a été éteinte.",
                "Elle n'est plus pilotée : son port est coupé une dernière fois.",
                f"port {d.get('port', '')} de {d.get('equipement', '')}")
    if a == "equipement_cree":
        return f"{_mot_eq(j, n).capitalize()} ajouté : {nom}.", "", " ; ".join(x for x in (
            f"adresse {d['ip']}" if d.get("ip") else "", f"méthode {d['methode']}" if d.get("methode") else "",
            f"pilote {d['driver']}" if d.get("driver") else "") if x)
    if a == "type_netmiko_confirme":
        e = n.equipements.get(j.equipement_id) if j.equipement_id else None
        return f"Modèle du switch {e.nom if e else ''} confirmé.", "", f"type {d.get('type', '')}"
    if a in ("borne_creee", "borne_modifiee", "borne_supprimee"):
        verbe = {"borne_creee": "ajoutée", "borne_modifiee": "modifiée", "borne_supprimee": "retirée"}[a]
        salles = _liste([n.salle(s) for s in d.get("salles") or []])
        return (f"Borne {verbe} : {d.get('libelle', '')}" + (f", dans {salles}" if salles else "") + ".", "",
                f"port {d['port']}" if d.get("port") else "")
    if a in ("association", "dissociation"):
        borne = d.get("borne") or n.bornes.get(j.borne_id, "une borne supprimée")
        if a == "association":
            return f"Borne {borne} associée à {salle}.", "", ""
        return f"Borne {borne} retirée de {salle}.", "", ""
    if a == "test_borne":
        return (f"Test de la borne {d.get('libelle', '')} : coupure pendant {_pluriel(int(d.get('secondes', 30)), 'seconde')}.",
                "Pour vérifier sur place quelle borne s'éteint.", "")
    if a.startswith("test_profil_"):
        quoi = TESTS_PROFIL.get(a.removeprefix("test_profil_"), "test")
        ok = {"ok": "réussi", "erreur": "en échec"}.get(str(d.get("statut")), str(d.get("statut", "")))
        return f"Test d'un profil de switch ({quoi}) : {ok}.", "", f"port {d['port']}" if d.get("port") else ""
    if a == "modele_horaires_applique":
        from .schemas import MODELES_HORAIRES
        m = MODELES_HORAIRES.get(str(d.get("modele")), (d.get("modele", ""), "", []))
        return (f"Horaires autorisés de {d.get('etablissement', '')} remplacés par le modèle « {m[0]} ».",
                f"{m[1]}." if m[1] else "", "")
    if a in ("plage_creee", "plage_supprimee"):
        verbe = "ajoutés" if a == "plage_creee" else "retirés"
        etab = f" pour {d['etablissement']}" if d.get("etablissement") else ""
        return (f"Horaires autorisés {verbe}{etab} : {_jours(d.get('jours'))}, de {_heure(d.get('debut'))} "
                f"à {_heure(d.get('fin'))}.", "", "")
    if a == "fermeture_creee":
        return (f"Fermeture ajoutée : {d.get('libelle', '')}, du {_date(d.get('debut'))} au {_date(d.get('fin'))}.",
                "Le Wi-Fi ne pourra pas s'allumer pendant cette période.", "")
    if a == "fermeture_supprimee":
        return f"Fermeture retirée : {d.get('libelle', '')}.", "", ""
    if a == "utilisateur_cree":
        r = ROLES.get(d.get("role", ""), d.get("role", ""))
        return f"Compte créé : {d.get('nom') or d.get('login', '')} ({r}).", f"Identifiant : {d.get('login', '')}.", ""
    if a == "utilisateur_modifie":
        champs = _liste([CHAMPS_UTILISATEUR.get(c, c.replace("_", " ")) for c in d.get("champs") or []])
        return (f"Compte modifié : {d.get('nom') or d.get('login', '')}.",
                f"Modifié : {champs}." if champs else "", "")
    if a == "utilisateur_supprime":
        return f"Compte supprimé : {d.get('nom') or d.get('login', '')}.", "", ""
    if a in ("groupe_utilisateurs_enregistre", "groupe_salles_enregistre"):
        quoi, mot = ("d'utilisateurs", "membre") if "utilisateurs" in a else ("de salles", "salle")
        return f"Groupe {quoi} enregistré : {nom}.", f"{_pluriel(int(d.get('membres', 0)), mot)}.", ""
    if a == "rapport_mensuel_envoye":
        mois = str(d.get("mois", ""))
        try:
            a_, m_ = mois.split("-")
            mois = f"{MOIS[int(m_) - 1]} {a_}"
        except ValueError:
            pass
        return (f"Rapport de conformité de {mois} envoyé par courriel.",
                f"{_pluriel(int(d.get('envois', 0)), 'courriel')}.", "")
    if a == "droit_expire":
        return (f"Droit arrivé à son terme : {d.get('qui', '')} sur {d.get('sur', '')}.",
                f"Valable jusqu'au {_date(d.get('fin'))}" + (f" ({d['motif']})." if d.get("motif") else "."), "")
    if a == "creneau_retire_sans_droit":
        return (f"Créneau retiré : {d.get('qui', '')} n'a plus accès à {d.get('salle', '')}.",
                "Ses créneaux à venir dans cette salle sont supprimés.", "")
    if a in ("droit_cree", "droit_supprime"):
        qui = d.get("qui") or (n.user(d["utilisateur_id"]) if d.get("utilisateur_id") else
                               f"le groupe {n.groupes_u.get(_uuid(d.get('groupe_utilisateurs_id')), 'supprimé')}"
                               if d.get("groupe_utilisateurs_id") else "")
        quoi = d.get("sur") or (n.salle(d["salle_id"]) if d.get("salle_id") else
                                f"le groupe de salles {n.groupes_s.get(_uuid(d.get('groupe_salles_id')), 'supprimé')}"
                                if d.get("groupe_salles_id") else "")
        peut = _liste([x for x, k in (("allumer", "allumer"), ("planifier", "planifier"))
                       if str(d.get(k, "True")).lower() == "true"])
        if a == "droit_cree":
            periode = ""
            if d.get("fin"):
                periode = (f"Du {_date(d['debut'])} au {_date(d['fin'])}" if d.get("debut")
                           else f"Jusqu'au {_date(d['fin'])}")
            elif d.get("debut"):
                periode = f"À partir du {_date(d['debut'])}"
            if periode and d.get("motif"):
                periode += f" ({d['motif']})"
            return (f"Droit accordé : {qui} peut {peut or 'voir'} {quoi}." if qui and quoi
                    else "Droit d'accès à des salles accordé."), (periode + "." if periode else ""), ""
        return (f"Droit retiré : {qui} sur {quoi}." if qui and quoi else "Droit d'accès à des salles retiré."), "", ""
    if a == "fournisseur_enregistre":
        t = TYPES_FOURNISSEUR.get(d.get("type", ""), d.get("type", ""))
        return f"Mode de connexion enregistré : {nom} ({t}).", "", ""
    if a == "jeton_cree":
        portees = _liste([PORTEES.get(p, p) for p in d.get("portees") or []])
        return (f"Jeton d'accès à l'API créé : « {nom} », pour {d.get('proprietaire', '')}.",
                f"Autorise : {portees}." if portees else "", "")
    if a == "parametres_modifies":
        champs = _liste([PARAMETRES.get(k, k.replace("_", " ")) for k in d])
        return "Paramètres de la collectivité modifiés.", f"Modifié : {champs}." if champs else "", ""

    # --- Connexions ---------------------------------------------------------
    if a == "connexion":
        return "Connexion réussie.", "", f"adresse IP {d['ip']}" if d.get("ip") else ""
    if a == "echec_connexion":
        return "Échec de connexion : identifiant ou mot de passe incorrect.", "", f"adresse IP {d['ip']}" if d.get("ip") else ""
    if a == "acces_suspendu":
        return (f"Accès suspendu : {d.get('fournisseur') or 'l’annuaire'} ne reconnaît plus ce compte.",
                f"Motif : {d.get('motif', '')}.", "")
    if a == "compte_cree":
        r = ROLES.get(d.get("role", ""), d.get("role", ""))
        return (f"Compte créé à la première connexion ({r}).",
                f"Par {d['fournisseur']}." if d.get("fournisseur") else "", "")
    if a == "totp_active":
        return "Double authentification activée.", "", ""
    if a == "totp_desactive":
        return "Double authentification désactivée.", "", ""
    if a == "totp_reinitialise":
        return f"Double authentification réinitialisée pour {d.get('nom') or d.get('login', '')}.", "", ""
    if a == "mot_de_passe_change":
        return "Mot de passe changé.", "", ""

    # --- Plateforme ---------------------------------------------------------
    if a == "acces_plateforme":
        return ("Un administrateur de la plateforme a consulté la collectivité.",
                "Cet accès est enregistré pour que vous puissiez le contrôler.", str(d.get("ressource", "")))
    if a == "tenant_modifie":
        etat = "" if d.get("actif", True) else " Elle est désactivée."
        return f"Collectivité modifiée : {nom}.{etat}", "", ""

    # --- Alertes ------------------------------------------------------------
    if a.startswith("alerte_"):
        msg = str(d.get("message", ""))
        if a == "alerte_close":
            return "Alerte close.", msg, ""
        quoi = {"alerte_injoignable": "un équipement réseau ne répond plus",
                "alerte_ecart": "une borne n'a pas pu être remise dans l'état voulu",
                "alerte_hors_plage": "une borne émet en dehors des horaires autorisés"}.get(a, "anomalie")
        court, _, reste = msg.partition(" : ")
        from .alertes_texte import cause
        pourquoi = cause(msg)
        return (f"Alerte : {quoi}.", court + "." + (f" Cause probable : {pourquoi}." if pourquoi else ""),
                msg if reste else "")

    # --- Imports ------------------------------------------------------------
    if a.startswith("import_"):
        t = IMPORTS.get(a.removeprefix("import_"), a.removeprefix("import_"))
        compte = _liste([_pluriel(int(d.get(k) or 0), k) for k in ("ajout", "modification", "suppression", "erreur")
                         if int(d.get(k) or 0)])
        return f"Import d'un fichier de {t}.", f"{compte}." if compte else "Aucun changement.", ""

    # --- API ----------------------------------------------------------------
    if j.categorie == "api":
        meth, _, chemin = a.partition(" ")
        chemin = str(d.get("chemin", chemin))
        verbe = {"GET": "Consultation", "POST": "Action", "PUT": "Modification", "PATCH": "Modification",
                 "DELETE": "Suppression"}.get(meth, "Requête")
        segs = []
        for s in chemin.removeprefix("/api/v1/").strip("/").split("/"):
            if UUID_RE.fullmatch(s):
                u = uuid.UUID(s)
                s = n.salles.get(u) or n.bornes.get(u) or (n.equipements[u].nom if u in n.equipements else "") or (
                    _nom_user(n.users[u]) if u in n.users else "élément supprimé")
            segs.append(s.replace("_", " "))
        return f"{verbe} par une application connectée : {' › '.join(segs)}.", "", f"{meth} {chemin}"

    # Repli : action inconnue, rendue lisible sans identifiants
    texte = UUID_RE.sub("…", a.replace("_", " "))
    return texte[:1].upper() + texte[1:] + ".", "", ""


async def lignes(ctx: Ctx, entries: list[Journal]) -> list[Ligne]:
    n = await _noms(ctx, entries)
    out = []
    for j in entries:
        lib, icone, couleur = CATEGORIES.get(j.categorie, (j.categorie, "point", "secondary"))
        phrase, precision, technique = _phrase(j, n)
        qui, comment = _qui(j, n)
        out.append(Ligne(j=j, type=lib, icone=icone, couleur=couleur, phrase=phrase, precision=precision,
                         qui=qui, comment=comment, technique=UUID_RE.sub("…", technique),
                         correction=j.origine == "boucle" and j.action in ("allumage", "extinction")))
    return out
