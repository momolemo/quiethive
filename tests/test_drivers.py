"""Conformité des drivers contre le labo simulé (vrais protocoles : SNMPv3, SSH Cisco IOS / ProCurve, REST).

Nécessite labsim joignable (pile Compose avec compose.sim.yml, ou labsim lancé localement) ; sinon ignorés.
Seuls des ports sans borne sont modifiés, pour ne pas gêner un worker qui tournerait à côté.
"""
import os
import socket

import pytest

from quiethive.drivers import profil as pm
from quiethive.drivers import registry
from quiethive.drivers.base import EquipementInfo

SNMP = {"utilisateur": "quiethive", "auth_proto": "SHA", "auth_cle": "labsim-auth-2026",
        "priv_proto": "AES", "priv_cle": "labsim-priv-2026"}
SSH = {"utilisateur": "quiethive", "mot_de_passe": "labsim-ssh-2026"}
SNMP_PORT = int(os.environ.get("LABSIM_SNMP_PORT", 161))
SSH_PORT = int(os.environ.get("LABSIM_SSH_PORT", 22))


def _joignable(ip, port):
    try:
        socket.create_connection((ip, port), timeout=2).close()
        return True
    except OSError:
        return False


pytestmark = pytest.mark.skipif(not _joignable("10.99.12.2", SSH_PORT), reason="labsim injoignable")


def _profil(nt):
    return next(d for d in pm.PROFILS_PLATEFORME if d["netmiko_type"] == nt)


CAS = [
    ("snmp_rfc3621", "10.99.12.3", {"port_udp": SNMP_PORT}, None, None, SNMP, "20"),
    ("ssh_profil", "10.99.12.2", {"port_tcp": SSH_PORT}, "hp_procurve", _profil("hp_procurve"), SSH, "20"),
    ("ssh_profil", "10.99.12.10", {"port_tcp": SSH_PORT}, "cisco_ios", _profil("cisco_ios"),
     {**SSH, "enable": "labsim-enable"}, "Gi1/0/20"),
]


@pytest.mark.parametrize("driver,ip,params,nt,profil,secret,port", CAS, ids=["snmp", "procurve", "cisco"])
async def test_lecture_ecriture_poe(driver, ip, params, nt, profil, secret, port):
    d = registry.get(driver)(EquipementInfo(nom="t", ip=ip, params=params, netmiko_type=nt, profil=profil), secret)
    async with d:
        ports = await d.list_ports()
        assert len(ports) >= 24
        initial = (await d.read_ports([port]))[port].poe
        await d.set_poe(port, not initial)
        assert (await d.read_ports([port]))[port].poe is (not initial)
        await d.set_poe(port, initial)
        assert (await d.read_ports([port]))[port].poe is initial


async def test_port_inexistant_n_empeche_pas_de_lire_les_autres():
    from quiethive.drivers.base import DriverError
    for driver, ip, params, nt, profil, secret, _ in CAS:
        d = registry.get(driver)(EquipementInfo(nom="t", ip=ip, params=params, netmiko_type=nt, profil=profil), secret)
        prefixe = "Gi1/0/" if nt == "cisco_ios" else ""
        async with d:
            lus, erreurs = await d.lire_ports([f"{prefixe}{n}" for n in (21, 22, 23, 99)])
            assert set(lus) == {f"{prefixe}{n}" for n in (21, 22, 23)} and set(erreurs) == {f"{prefixe}99"}, driver
            with pytest.raises(DriverError):
                await d.lire_ports([f"{prefixe}99"])


async def test_controleur_rest():
    d = registry.get("labsim_wlc")(EquipementInfo(nom="wlc", ip="10.99.12.50", params={"url": "https://10.99.12.50"}),
                                   {"jeton": "labsim-wlc-token-beaulieu"})
    async with d:
        aps = await d.list_aps()
        assert {a.ref for a in aps} == {"ap-fer-cp", "ap-fer-ce1", "ap-fer-ce2"}


async def test_mauvais_secret_refuse():
    d = registry.get("snmp_rfc3621")(EquipementInfo(nom="t", ip="10.99.12.3", params={"port_udp": SNMP_PORT,
                                                                                    "timeout_s": 1, "retries": 0}),
                                     {**SNMP, "auth_cle": "mauvaise-cle-2026"})
    from quiethive.drivers.base import DriverError
    with pytest.raises(DriverError):
        async with d:
            await d.read_ports(["1"])
