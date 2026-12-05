"""Schéma des profils constructeurs (SSH), partagé par le formulaire, le YAML et l'API."""
from __future__ import annotations

import re
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

# Types Netmiko proposés dans la liste déroulante (à compléter selon le parc)
NETMIKO_TYPES = [
    "hp_procurve", "aruba_aoscx", "aruba_os", "cisco_ios", "cisco_xe", "cisco_nxos", "cisco_s300",
    "dell_os10", "dell_powerconnect", "extreme_exos", "hp_comware", "huawei", "juniper_junos",
    "netgear_prosafe", "ruckus_fastiron", "allied_telesis_awplus", "zyxel_os", "generic",
]


class EtatSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    commande: str = Field(description="Commande qui affiche l'état PoE du port ; {port} est remplacé.")
    expression: str = Field(description="Expression régulière avec un groupe qui capture la valeur d'état.")
    allume: str = Field(description="Valeur capturée quand le PoE est actif.")
    eteint: str = Field(description="Valeur capturée quand le PoE est coupé.")

    @field_validator("expression")
    @classmethod
    def _regex(cls, v: str) -> str:
        try:
            rx = re.compile(v, re.MULTILINE)
        except re.error as e:
            raise ValueError(f"expression invalide : {e}") from e
        if rx.groups < 1:
            raise ValueError("l'expression doit capturer la valeur d'état dans un groupe (…)")
        return v


class PuissanceSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    commande: str | None = Field(None, description="Commande à lancer ; vide = réutiliser la sortie de la commande d'état.")
    expression: str = Field(description="Expression avec un groupe capturant la puissance en watts.")


class ListePortsSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    commande: str = Field(description="Commande qui liste l'état PoE de tous les ports.")
    expression: str = Field(description="Expression (une ligne par port) avec les groupes nommés port, etat et, si possible, puissance.")

    @field_validator("expression")
    @classmethod
    def _groups(cls, v: str) -> str:
        try:
            rx = re.compile(v, re.MULTILINE)
        except re.error as e:
            raise ValueError(f"expression invalide : {e}") from e
        missing = {"port", "etat"} - set(rx.groupindex)
        if missing:
            raise ValueError(f"groupes nommés manquants : {', '.join(sorted(missing))}")
        return v


class ProfilModel(BaseModel):
    """Profil constructeur : commandes SSH pour piloter le PoE d'un modèle de switch."""
    model_config = ConfigDict(extra="forbid", title="Profil constructeur QuietHive")

    nom: str = Field(min_length=2, max_length=200, description="Nom du profil, ex. « Aruba ProCurve 2930F ».")
    constructeur: str = Field("", description="Constructeur.")
    modeles: list[str] = Field(default_factory=list, description="Modèles couverts.")
    netmiko_type: str = Field(description="Type Netmiko qui gère le dialogue SSH.", json_schema_extra={"enum": NETMIKO_TYPES})
    allumer: list[str] = Field(min_length=1, description="Commandes (mode configuration) pour allumer le PoE ; {port} est remplacé.")
    eteindre: list[str] = Field(min_length=1, description="Commandes (mode configuration) pour couper le PoE.")
    etat: EtatSpec
    puissance: PuissanceSpec | None = None
    liste_ports: ListePortsSpec | None = None
    sauvegarder_config: bool = Field(False, description="Lancer la commande de sauvegarde après chaque changement (use la flash).")
    commande_sauvegarde: str = Field("write memory", description="Commande de sauvegarde de la configuration.")
    prompt: str | None = Field(None, description="Expression du prompt (type « generic » uniquement).")
    pagination: str | None = Field(None, description="Commande qui désactive la pagination (type « generic » uniquement).")
    enable: bool = Field(False, description="Passer en mode enable (type « generic » uniquement).")

    @field_validator("netmiko_type")
    @classmethod
    def _type(cls, v: str) -> str:
        from netmiko.ssh_dispatcher import CLASS_MAPPER
        if v not in CLASS_MAPPER:
            raise ValueError(f"type Netmiko inconnu : {v}")
        return v

    @model_validator(mode="after")
    def _ports(self):
        for c in self.allumer + self.eteindre + [self.etat.commande]:
            if "{" in c.replace("{port}", ""):
                raise ValueError(f"seul {{port}} est substitué : « {c} »")
        if not any("{port}" in c for c in self.allumer):
            raise ValueError("au moins une commande d'allumage doit contenir {port}")
        if not any("{port}" in c for c in self.eteindre):
            raise ValueError("au moins une commande d'extinction doit contenir {port}")
        if self.netmiko_type != "generic" and (self.prompt or self.pagination or self.enable):
            raise ValueError("prompt, pagination et enable ne servent qu'avec le type « generic »")
        return self

    def parse_etat(self, sortie: str) -> bool:
        m = re.search(self.etat.expression, sortie, re.MULTILINE)
        if not m:
            raise ValueError("l'expression d'état ne trouve rien dans la sortie")
        val = m.group(1).strip()
        if val.lower() == self.etat.allume.lower():
            return True
        if val.lower() == self.etat.eteint.lower():
            return False
        raise ValueError(f"valeur d'état inattendue : « {val} »")

    def parse_puissance(self, sortie: str) -> float | None:
        if not self.puissance:
            return None
        m = re.search(self.puissance.expression, sortie, re.MULTILINE)
        try:
            return float(m.group(1)) if m else None
        except ValueError:
            return None


def json_schema() -> dict[str, Any]:
    return ProfilModel.model_json_schema()


def from_yaml(text: str) -> ProfilModel:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise ValueError(f"YAML illisible : {e}") from e
    if not isinstance(data, dict):
        raise ValueError("le YAML doit décrire un objet (clé: valeur)")
    return ProfilModel.model_validate(data)


def to_yaml(p: ProfilModel | dict) -> str:
    d = p.model_dump(exclude_none=True, exclude_defaults=False) if isinstance(p, ProfilModel) else p
    return yaml.safe_dump(d, allow_unicode=True, sort_keys=False, width=120)


def erreurs(e: ValidationError) -> list[str]:
    out = []
    for err in e.errors():
        loc = ".".join(str(x) for x in err["loc"]) or "profil"
        msg = err["msg"].removeprefix("Value error, ")
        out.append(f"{loc} : {msg}")
    return out


PROFILS_PLATEFORME: list[dict] = [
    {
        "nom": "Aruba ProCurve 2930F",
        "constructeur": "HPE Aruba",
        "modeles": ["2930F", "2530", "2540"],
        "netmiko_type": "hp_procurve",
        "allumer": ["interface {port}", "power-over-ethernet"],
        "eteindre": ["interface {port}", "no power-over-ethernet"],
        "etat": {"commande": "show power-over-ethernet {port}", "expression": r"Power Enable\s*:\s*(\w+)",
                 "allume": "Yes", "eteint": "No"},
        "puissance": {"expression": r"Power Drawn\s*:\s*([\d.]+)\s*W"},
        "liste_ports": {"commande": "show power-over-ethernet brief",
                        "expression": r"^\s*(?P<port>\d+)\s+(?P<etat>Yes|No)\s+\S+\s+\S+\s+(?P<puissance>[\d.]+) W"},
        "sauvegarder_config": False,
        "commande_sauvegarde": "write memory",
    },
    {
        "nom": "Cisco IOS (Catalyst)",
        "constructeur": "Cisco",
        "modeles": ["Catalyst 2960-X", "Catalyst 9200"],
        "netmiko_type": "cisco_ios",
        "allumer": ["interface {port}", "power inline auto"],
        "eteindre": ["interface {port}", "power inline never"],
        "etat": {"commande": "show power inline {port}", "expression": r"^\S+\s+(auto|off)\s",
                 "allume": "auto", "eteint": "off"},
        "puissance": {"expression": r"^\S+\s+(?:auto|off)\s+\S+\s+([\d.]+)"},
        "liste_ports": {"commande": "show power inline",
                        "expression": r"^(?P<port>(?:Gi|Fa|Te|Tw)\S+)\s+(?P<etat>auto|off)\s+\S+\s+(?P<puissance>[\d.]+)"},
        "sauvegarder_config": False,
        "commande_sauvegarde": "write memory",
    },
]
