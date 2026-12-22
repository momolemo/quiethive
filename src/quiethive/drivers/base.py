"""Interface commune des drivers.

Un driver traduit les opérations communes (lire/écrire le PoE d'un port, la radio
d'une borne, compter ses clients) en commandes d'un constructeur. Le worker est
le seul à instancier des drivers ; le web n'en charge jamais.
"""
from __future__ import annotations

import base64
import hashlib
from dataclasses import dataclass, field
from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict


class DriverError(Exception):
    """Erreur de pilotage (commande refusée, sortie illisible…)."""


class Unreachable(DriverError):
    """Équipement injoignable (délai dépassé, connexion refusée)."""


class Unsupported(DriverError):
    pass


class IdentiteChangee(DriverError):
    """L'équipement ne présente plus l'identité (clé d'hôte SSH) connue : aucun mot de passe ne lui est envoyé."""

    def __init__(self, message: str, cle: str):
        super().__init__(message)
        self.cle = cle          # identité présentée, « type base64 »


def empreinte(cle: str) -> str:
    """Empreinte d'une clé d'hôte « type base64 », telle que l'affichent ssh et les switchs (SHA256:…)."""
    if " " not in (cle or ""):
        return ""
    return "SHA256:" + base64.b64encode(hashlib.sha256(base64.b64decode(cle.split()[1])).digest()).decode().rstrip("=")


@dataclass
class EquipementInfo:
    nom: str
    ip: str
    params: dict[str, Any] = field(default_factory=dict)
    netmiko_type: str | None = None
    profil: Any = None          # ProfilModel pour le driver SSH
    cle_ssh: str = ""           # identité SSH connue ; vide : première connexion


@dataclass
class PortInfo:
    port: str
    poe: bool | None
    statut: str | None = None          # delivering | searching | disabled | fault
    puissance_w: float | None = None
    description: str = ""


@dataclass
class ApInfo:
    ref: str
    nom: str
    en_ligne: bool
    radio: bool | None = None
    clients: int | None = None


class NoParams(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Driver:
    name: ClassVar[str] = ""
    label: ClassVar[str] = ""
    methode: ClassVar[str] = ""                 # snmp | ssh | api
    type: ClassVar[str] = "switch"              # switch | controleur
    capabilities: ClassVar[set[str]] = set()    # poe, ports, radio, clients, locate, aps
    Params: ClassVar[type[BaseModel]] = NoParams
    Secret: ClassVar[type[BaseModel]] = NoParams
    cle_apprise: str = ""       # identité SSH découverte à la première connexion, à retenir par l'appelant

    def __init__(self, equip: EquipementInfo, secret: dict[str, Any]):
        self.equip = equip
        self.params = self.Params(**(equip.params or {}))
        self.secret = self.Secret(**(secret or {}))

    async def open(self) -> None:
        pass

    async def close(self) -> None:
        pass

    async def __aenter__(self):
        await self.open()
        return self

    async def __aexit__(self, *exc):
        await self.close()

    # --- PoE (switchs) -----------------------------------------------------
    async def get_poe(self, port: str) -> bool:
        raise Unsupported("poe")

    async def get_poe_many(self, ports: list[str]) -> dict[str, bool]:
        return {p: await self.get_poe(p) for p in ports}

    async def set_poe(self, port: str, on: bool) -> None:
        raise Unsupported("poe")

    async def read_ports(self, ports: list[str]) -> dict[str, PortInfo]:
        """Lecture groupée de l'état de quelques ports (utilisée par la boucle)."""
        etats = await self.get_poe_many(ports)
        return {p: PortInfo(port=p, poe=etats[p]) for p in ports}

    async def lire_ports(self, ports: list[str]) -> tuple[dict[str, PortInfo], dict[str, str]]:
        """(ports lus, erreurs par port). La lecture groupée échoue-t-elle ? On lit port par port : un numéro de
        port faux ne prive pas les autres. Lève l'erreur si aucun port n'est lisible (droits, profil)."""
        try:
            return await self.read_ports(ports), {}
        except Unreachable:
            raise
        except DriverError as ex:
            premiere = ex
        return await self._un_par_un(ports if len(ports) > 1 else [], {}, premiere)

    async def _un_par_un(self, ports: list[str], lus: dict[str, PortInfo],
                         premiere: DriverError | None = None) -> tuple[dict[str, PortInfo], dict[str, str]]:
        erreurs: dict[str, str] = {}
        for p in ports:
            try:
                lus.update(await self.read_ports([p]))
            except Unreachable:
                raise
            except DriverError as ex:
                erreurs[p], premiere = str(ex), premiere or ex
        if not lus and premiere is not None:
            raise premiere
        return lus, erreurs

    async def list_ports(self) -> list[PortInfo]:
        raise Unsupported("ports")

    async def save_config(self) -> None:
        pass

    # --- Radio et clients (contrôleurs) ------------------------------------
    async def list_aps(self) -> list[ApInfo]:
        raise Unsupported("aps")

    async def ap_status(self, ap: str) -> ApInfo:
        raise Unsupported("aps")

    async def get_clients(self, ap: str) -> int:
        st = await self.ap_status(ap)
        return st.clients or 0

    async def set_radio(self, ap: str, on: bool) -> None:
        raise Unsupported("radio")

    async def locate(self, ap: str, seconds: int = 30) -> None:
        raise Unsupported("locate")
