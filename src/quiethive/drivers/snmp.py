"""Driver SNMP générique, POWER-ETHERNET-MIB (RFC 3621).

Écrit pethPsePortAdminEnable (1.3.6.1.2.1.105.1.1.1.3.<groupe>.<port>, 1 = actif,
2 = coupé) et lit pethPsePortDetectionStatus. Le numéro de port PoE n'est pas
forcément l'ifIndex : on désigne un port par « <port> » (groupe par défaut) ou
« <groupe>.<port> ».
"""
from __future__ import annotations

import hashlib
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from pysnmp.hlapi.v3arch.asyncio import (
    CommunityData, ContextData, Integer32, ObjectIdentity, ObjectType, SnmpEngine,
    UdpTransportTarget, UsmUserData, bulk_walk_cmd, get_cmd, set_cmd,
    usmAesCfb128Protocol, usmDESPrivProtocol, usmHMAC192SHA256AuthProtocol, usmHMACMD5AuthProtocol,
    usmHMACSHAAuthProtocol, usmNoAuthProtocol, usmNoPrivProtocol,
)

from .base import Driver, DriverError, PortInfo, Unreachable

ADMIN = "1.3.6.1.2.1.105.1.1.1.3"
DETECT = "1.3.6.1.2.1.105.1.1.1.6"
DETECT_LABEL = {1: "disabled", 2: "searching", 3: "delivering", 4: "fault", 5: "test", 6: "fault"}
AUTH = {"SHA": usmHMACSHAAuthProtocol, "MD5": usmHMACMD5AuthProtocol,
        "SHA256": usmHMAC192SHA256AuthProtocol, "NONE": usmNoAuthProtocol}
PRIV = {"AES": usmAesCfb128Protocol, "DES": usmDESPrivProtocol, "NONE": usmNoPrivProtocol}


class Moteur:
    """Moteur SNMP gardé d'un passage à l'autre : il retient l'identité et l'horloge SNMPv3 du switch. Un switch
    remplacé ou réinitialisé ne correspond plus à ce souvenir et ses réponses seraient ignorées sans fin : après un
    échec, le moteur est écarté et la connexion suivante repart de zéro."""

    def __init__(self) -> None:
        self.engine = SnmpEngine()
        self.usages = 0         # drivers ouverts : on ne ferme pas la prise réseau sous les pieds d'un autre
        self.ecarte = False

    def rendre(self) -> None:
        self.usages -= 1
        if self.ecarte and self.usages <= 0:
            self.engine.close_dispatcher()


_moteurs: dict[str, Moteur] = {}


class SnmpParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    port_udp: int = Field(161, description="Port UDP SNMP")
    version: Literal["v3", "v2c"] = Field("v3", description="v3 (authPriv) recommandé")
    groupe: int = Field(1, description="Groupe PSE par défaut (pethPsePortGroupIndex)")
    timeout_s: float = 2.0
    retries: int = 1


class SnmpSecret(BaseModel):
    model_config = ConfigDict(extra="forbid")
    utilisateur: str = ""
    auth_proto: Literal["SHA", "SHA256", "MD5", "NONE"] = "SHA"
    auth_cle: str = ""
    priv_proto: Literal["AES", "DES", "NONE"] = "AES"
    priv_cle: str = ""
    communaute: str = ""


class SnmpRfc3621Driver(Driver):
    name = "snmp_rfc3621"
    label = "SNMP générique (RFC 3621)"
    methode = "snmp"
    type = "switch"
    capabilities = {"poe", "ports"}
    Params = SnmpParams
    Secret = SnmpSecret
    moteur: Moteur | None = None

    async def open(self) -> None:
        s, p = self.secret, self.params
        if p.version == "v3":
            if not s.utilisateur:
                raise DriverError("utilisateur SNMPv3 manquant")
            self.auth = UsmUserData(s.utilisateur, s.auth_cle or None, s.priv_cle or None,
                                    authProtocol=AUTH[s.auth_proto], privProtocol=PRIV[s.priv_proto])
        else:
            if not s.communaute:
                raise DriverError("communauté SNMP manquante")
            self.auth = CommunityData(s.communaute, mpModel=1)
        try:
            self.target = await UdpTransportTarget.create((self.equip.ip, p.port_udp), timeout=p.timeout_s,
                                                          retries=p.retries)
        except Exception as e:  # résolution DNS, etc.
            raise Unreachable(str(e)) from e
        # Un moteur par jeu d'identifiants : deux switchs peuvent avoir le même
        # utilisateur SNMPv3 avec des clés différentes.
        self.cle_moteur = hashlib.sha256(f"{self.equip.ip}|{s.model_dump_json()}".encode()).hexdigest()
        if self.cle_moteur not in _moteurs:
            _moteurs[self.cle_moteur] = Moteur()
        self.moteur = _moteurs[self.cle_moteur]
        self.moteur.usages += 1
        self.engine = self.moteur.engine

    async def close(self) -> None:
        if self.moteur is not None:
            m, self.moteur = self.moteur, None
            m.rendre()

    def _ecarter_moteur(self) -> None:
        if self.moteur is not None:
            self.moteur.ecarte = True
            if _moteurs.get(self.cle_moteur) is self.moteur:
                del _moteurs[self.cle_moteur]

    def _oid(self, base: str, port: str) -> str:
        port = str(port).strip()
        if "." in port:
            g, n = port.split(".", 1)
        else:
            g, n = self.params.groupe, port
        if not str(g).isdigit() or not str(n).isdigit():
            raise DriverError(f"port SNMP invalide : « {port} » (attendu <port> ou <groupe>.<port>)")
        return f"{base}.{int(g)}.{int(n)}"

    def _check(self, err_ind, err_status, err_idx, what: str) -> None:
        if err_ind:
            self._ecarter_moteur()
            msg = str(err_ind)
            if "timeout" in msg.lower() or "no snmp response" in msg.lower():
                raise Unreachable(f"pas de réponse SNMP de {self.equip.ip}")
            raise DriverError(f"{what} : {msg}")
        if err_status:
            raise DriverError(f"{what} : {err_status.prettyPrint()} (index {int(err_idx)})")

    async def get_poe(self, port: str) -> bool:
        r = await get_cmd(self.engine, self.auth, self.target, ContextData(),
                          ObjectType(ObjectIdentity(self._oid(ADMIN, port))))
        self._check(r[0], r[1], r[2], "lecture PoE")
        val = r[3][0][1]
        try:
            v = int(val)
        except (TypeError, ValueError):
            raise DriverError(f"port {port} absent de la table PoE") from None
        return v == 1

    async def get_poe_many(self, ports: list[str]) -> dict[str, bool]:
        if not ports:
            return {}
        out: dict[str, bool] = {}
        for i in range(0, len(ports), 20):
            chunk = ports[i:i + 20]
            r = await get_cmd(self.engine, self.auth, self.target, ContextData(),
                              *[ObjectType(ObjectIdentity(self._oid(ADMIN, p))) for p in chunk])
            self._check(r[0], r[1], r[2], "lecture PoE")
            for p, (_, val) in zip(chunk, r[3]):
                try:
                    out[p] = int(val) == 1
                except (TypeError, ValueError):
                    raise DriverError(f"port {p} absent de la table PoE") from None
        return out

    async def set_poe(self, port: str, on: bool) -> None:
        r = await set_cmd(self.engine, self.auth, self.target, ContextData(),
                          ObjectType(ObjectIdentity(self._oid(ADMIN, port)), Integer32(1 if on else 2)))
        self._check(r[0], r[1], r[2], "écriture PoE")

    async def _walk(self, base: str) -> dict[tuple[int, int], int]:
        out = {}
        async for err_ind, err_status, err_idx, vbs in bulk_walk_cmd(
                self.engine, self.auth, self.target, ContextData(), 0, 25,
                ObjectType(ObjectIdentity(base)), lexicographicMode=False):
            self._check(err_ind, err_status, err_idx, "parcours PoE")
            for oid, val in vbs:
                t = tuple(oid)
                out[(t[-2], t[-1])] = int(val)
        return out

    async def list_ports(self) -> list[PortInfo]:
        admin = await self._walk(ADMIN)
        detect = await self._walk(DETECT)
        res = []
        for (g, n), v in sorted(admin.items()):
            name = str(n) if g == self.params.groupe else f"{g}.{n}"
            res.append(PortInfo(port=name, poe=v == 1, statut=DETECT_LABEL.get(detect.get((g, n), 0))))
        return res

    async def read_ports(self, ports: list[str]) -> dict[str, PortInfo]:
        out: dict[str, PortInfo] = {}
        for i in range(0, len(ports), 10):
            chunk = ports[i:i + 10]
            oids = []
            for p in chunk:
                oids += [ObjectType(ObjectIdentity(self._oid(ADMIN, p))), ObjectType(ObjectIdentity(self._oid(DETECT, p)))]
            r = await get_cmd(self.engine, self.auth, self.target, ContextData(), *oids)
            self._check(r[0], r[1], r[2], "lecture PoE")
            vals = [v for _, v in r[3]]
            for j, p in enumerate(chunk):
                try:
                    adm = int(vals[2 * j])
                except (TypeError, ValueError):
                    raise DriverError(f"port {p} absent de la table PoE") from None
                try:
                    det = DETECT_LABEL.get(int(vals[2 * j + 1]))
                except (TypeError, ValueError):
                    det = None
                out[p] = PortInfo(port=p, poe=adm == 1, statut=det)
        return out

    async def port_status(self, port: str) -> str | None:
        r = await get_cmd(self.engine, self.auth, self.target, ContextData(),
                          ObjectType(ObjectIdentity(self._oid(DETECT, port))))
        self._check(r[0], r[1], r[2], "lecture détection")
        try:
            return DETECT_LABEL.get(int(r[3][0][1]))
        except (TypeError, ValueError):
            return None
