"""Schémas d'entrée partagés par l'API JSON et les formulaires de l'interface."""
from __future__ import annotations

import datetime as dt
import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class EtablissementIn(_M):
    nom: str = Field(min_length=2, max_length=200)
    code: str = Field("", max_length=20, description="UAI")
    profil: Literal["primaire", "secondaire"] = "primaire"
    calendrier_officiel: bool = Field(True, description="suivre les vacances et jours fériés officiels de la collectivité")


class Horaire(_M):
    """Une plage horaire autorisée (sans établissement : pour une création ou un modèle)."""
    jours: list[int] = Field(min_length=1, description="0 = lundi … 6 = dimanche")
    debut: dt.time
    fin: dt.time

    @field_validator("jours")
    @classmethod
    def _jours(cls, v):
        if any(j < 0 or j > 6 for j in v):
            raise ValueError("jours de 0 (lundi) à 6 (dimanche)")
        return sorted(set(v))


# Modèles d'horaires autorisés proposés à la création d'un établissement
MODELES_HORAIRES: dict[str, tuple[str, str, list[tuple[list[int], str, str]]]] = {
    "ecole": ("École, semaine de 4 jours", "Lundi, mardi, jeudi, vendredi, 8 h – 17 h",
              [([0, 1, 3, 4], "08:00", "17:00")]),
    "ecole_mercredi": ("École avec mercredi matin", "Lundi, mardi, jeudi, vendredi 8 h – 17 h ; mercredi 8 h – 12 h",
                       [([0, 1, 3, 4], "08:00", "17:00"), ([2], "08:00", "12:00")]),
    "college": ("Collège ou lycée", "Lundi au vendredi 7 h 45 – 18 h, mercredi jusqu'à 12 h 30",
                [([0, 1, 3, 4], "07:45", "18:00"), ([2], "07:45", "12:30")]),
}


def horaires_du_modele(nom: str) -> list[Horaire]:
    if nom not in MODELES_HORAIRES:
        raise ValueError(f"modèle inconnu : {nom}")
    return [Horaire(jours=j, debut=dt.time.fromisoformat(a), fin=dt.time.fromisoformat(b))
            for j, a, b in MODELES_HORAIRES[nom][2]]


class EtablissementCreation(EtablissementIn):
    horaires: list[Horaire] | None = Field(
        None, description="plages autorisées ; absent : modèle selon le profil (école 4 jours, collège) ; [] : aucune")
    modele_horaires: str | None = Field(None, description="ecole | ecole_mercredi | college (à la place de horaires)")


class SalleIn(_M):
    etablissement_id: uuid.UUID
    nom: str = Field(min_length=1, max_length=200)


class PlageIn(_M):
    etablissement_id: uuid.UUID
    jours: list[int] = Field(min_length=1)
    debut: dt.time
    fin: dt.time

    @field_validator("jours")
    @classmethod
    def _jours(cls, v):
        if any(j < 0 or j > 6 for j in v):
            raise ValueError("jours de 0 (lundi) à 6 (dimanche)")
        return sorted(set(v))


class FermetureIn(_M):
    etablissement_id: uuid.UUID | None = None
    libelle: str = Field(min_length=2, max_length=200)
    debut: dt.date
    fin: dt.date


class IdentiteIn(_M):
    empreinte: str = Field(description="Empreinte présentée par l'équipement, à confirmer (SHA256:…)")


class EquipementIn(_M):
    nom: str = Field(min_length=1, max_length=200)
    ip: str = Field(min_length=3, max_length=100)
    methode: Literal["snmp", "ssh", "api"]
    driver: str | None = None
    netmiko_type: str | None = None
    profil_id: uuid.UUID | None = None
    params: dict = Field(default_factory=dict)
    max_ops: int = Field(2, ge=1, le=8)


class SecretIn(_M):
    """Champs en écriture seule ; jamais renvoyés."""
    model_config = ConfigDict(extra="allow")


class BorneIn(_M):
    libelle: str = Field(min_length=1, max_length=200)
    switch_id: uuid.UUID | None = None
    # inséré dans les commandes du switch : identifiant d'interface seulement (1, 1/0/12, Gi1/0/3, A1…)
    port: str | None = Field(None, max_length=50, pattern=r"^[A-Za-z0-9][A-Za-z0-9/._:-]*$")
    controleur_id: uuid.UUID | None = None
    ap_ref: str | None = Field(None, max_length=100)
    pilotage: Literal["poe", "radio"] = "poe"
    puissance_w: float | None = Field(None, ge=0, le=100)
    salle_ids: list[uuid.UUID] = Field(default_factory=list)


class UtilisateurIn(_M):
    login: str = Field(min_length=2, max_length=255)
    nom: str = ""
    email: str = ""
    role: Literal["enseignant", "directeur", "admin", "service"] = "enseignant"
    etablissement_id: uuid.UUID | None = None
    mot_de_passe: str | None = None
    actif: bool = True
    client_oidc: str | None = Field(None, max_length=200,
                                    description="Compte de service : client_id OIDC autorisé en client credentials")
    fournisseur_id: uuid.UUID | None = Field(None, description="Fournisseur OIDC du client (compte de service)")


class UtilisateurMaj(_M):
    nom: str | None = None
    email: str | None = None
    role: Literal["enseignant", "directeur", "admin", "service"] | None = None
    etablissement_id: uuid.UUID | None = None
    actif: bool | None = None
    mot_de_passe: str | None = None


class DroitIn(_M):
    utilisateur_id: uuid.UUID | None = None
    groupe_utilisateurs_id: uuid.UUID | None = None
    salle_id: uuid.UUID | None = None
    groupe_salles_id: uuid.UUID | None = None
    allumer: bool = True
    planifier: bool = True
    debut: dt.date | None = Field(None, description="droit temporaire : premier jour (vide : tout de suite)")
    fin: dt.date | None = Field(None, description="droit temporaire : dernier jour inclus (vide : sans limite)")
    motif: str = Field("", max_length=200, description="par exemple « remplacement de Mme Martin »")


class RemplacementIn(_M):
    """Donne au remplaçant les mêmes salles que l'enseignant remplacé, pour une période."""
    remplacant_id: uuid.UUID
    remplace_id: uuid.UUID
    debut: dt.date | None = None
    fin: dt.date
    motif: str = Field("", max_length=200)


class GroupeIn(_M):
    etablissement_id: uuid.UUID
    nom: str = Field(min_length=1, max_length=200)
    membres: list[uuid.UUID] = Field(default_factory=list)


class ProviderIn(_M):
    type: Literal["local", "ldap", "oidc"]
    nom: str = Field(min_length=2, max_length=100)
    slug: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,48}$")
    actif: bool = True
    ordre: int = 0
    config: dict = Field(default_factory=dict)
    role_map: list[dict] = Field(default_factory=list)


class JetonIn(_M):
    nom: str = Field(min_length=1, max_length=100)
    portees: list[Literal["lecture", "pilotage", "admin"]] = Field(min_length=1)
    expire_le: dt.date | None = None
    utilisateur_id: uuid.UUID | None = Field(None, description="Compte de service (admin uniquement)")


class TenantParams(_M):
    nom: str | None = None
    totp_politique: Literal["recommande", "admins", "tous"] | None = None
    prealumage_min: int | None = Field(None, ge=0, le=30)
    demarrage_s: int | None = Field(None, ge=0, le=600)
    duree_max_min: int | None = Field(None, ge=15, le=480)
    durees_min: list[int] | None = None
    retention_mesures_j: int | None = Field(None, ge=7, le=730)
    retention_journal_j: int | None = Field(None, ge=30, le=3650)
    alertes_emails: list[str] | None = None
    academie: str | None = Field(None, max_length=60, description="académie dont suivre les vacances ; vide : aucune")
    feries_zone: str | None = Field(None, max_length=40, description="zone des jours fériés (metropole, alsace-moselle…) ; vide : aucune")
    session_appareil_j: int | None = Field(None, ge=0, le=90, description="« rester connecté sur cet appareil » : jours (0 : désactivé)")
    rapport_mensuel: bool | None = Field(None, description="le 1er du mois, envoyer le rapport de conformité par courriel")


class AllumageIn(_M):
    duree_min: int = Field(60, ge=1, le=600)


class ProlongationIn(_M):
    minutes: int = Field(15, ge=1, le=600, description="minutes ajoutées à l'heure d'extinction prévue")


class CreneauIn(_M):
    debut: dt.datetime
    fin: dt.datetime
    hebdo: bool = False
    jusqu_au: dt.date | None = None
    commentaire: str = ""


class TenantIn(_M):
    slug: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,61}[a-z0-9]$",
                      description="Sous-domaine de la collectivité : <slug>.<domaine>")
    nom: str = Field(min_length=2, max_length=200)
    admin_login: str = Field("admin", min_length=2)
    admin_email: str = ""

    @field_validator("slug")
    @classmethod
    def _pas_reserve(cls, v: str) -> str:
        from ..web.site import slug_reserve
        if slug_reserve(v):
            raise ValueError("ce sous-domaine est réservé")
        return v
