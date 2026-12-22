"""Switch SNMPv3 remplacé ou réinitialisé à la même adresse : relu sans redémarrer le worker (vrai agent SNMP)."""
import socket
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "labsim"))

from labsim import snmp_agent  # noqa: E402
from labsim.model import Lab, Switch  # noqa: E402

from quiethive.drivers import registry, snmp  # noqa: E402
from quiethive.drivers.base import DriverError, EquipementInfo, Unreachable  # noqa: E402

SECRET = {"utilisateur": "quiethive", "auth_cle": "labsim-auth-2026", "priv_cle": "labsim-priv-2026"}


def _agent(port: int, identifiant: str | None = None):
    """Agent du labo sur 127.0.0.1 ; un autre `identifiant` (snmpEngineID) : une autre machine."""
    lab = Lab()
    sw = Switch(name="SW", ip="127.0.0.1", kind="snmp", nports=4, tenant="t", model="", snmp_community=None,
                snmp_users=[{"user": "quiethive", "auth_key": "labsim-auth-2026", "priv_key": "labsim-priv-2026"}],
                ssh_users={}, enable_secret=None)
    lab.switches["SW"] = sw
    vrai = snmp_agent.engine.SnmpEngine
    if identifiant:
        from pyasn1.type import univ
        snmp_agent.engine.SnmpEngine = lambda _: vrai(univ.OctetString(hexValue=identifiant))
    try:
        return snmp_agent.start_switch_agent(lab, sw, port)
    finally:
        snmp_agent.engine.SnmpEngine = vrai


def _driver(port):
    return registry.get("snmp_rfc3621")(EquipementInfo(nom="t", ip="127.0.0.1", params={
        "port_udp": port, "timeout_s": 0.5, "retries": 0}), SECRET)


async def _lire(port):
    async with _driver(port) as d:
        return len(await d.list_ports())


def _port_libre() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def test_switch_remplace_relu_au_passage_suivant():
    port = _port_libre()
    a = _agent(port)
    try:
        assert await _lire(port) == 4
        gardes = set(snmp._moteurs.values())
        assert await _lire(port) == 4 and set(snmp._moteurs.values()) == gardes     # réutilisé tant que tout va bien
        a.close_dispatcher()
        a = _agent(port, identifiant="8000c53f04c0a80a0a")
        try:
            n = await _lire(port)
        except (Unreachable, DriverError):
            n = await _lire(port)           # au plus un passage perdu
        assert n == 4
    finally:
        a.close_dispatcher()


async def test_switch_eteint_longtemps_ne_laisse_pas_de_prise_ouverte(monkeypatch):
    port = _port_libre()                    # personne n'écoute
    fermes = []
    vrai = snmp.SnmpEngine.close_dispatcher
    monkeypatch.setattr(snmp.SnmpEngine, "close_dispatcher", lambda e: (fermes.append(e), vrai(e)))
    async with _driver(port) as autre:      # un autre échange en cours avec le même switch
        for _ in range(2):
            with pytest.raises(Unreachable):
                await _lire(port)
        assert len(fermes) == 1             # le premier moteur sert encore à `autre`
        assert autre.engine not in fermes
        with pytest.raises(Unreachable):
            await autre.list_ports()
    assert autre.engine in fermes and len(fermes) == 2
