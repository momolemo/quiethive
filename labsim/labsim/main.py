"""Point d'entrée du laboratoire simulé.

    python -m labsim.main --config topology.yaml

Chaque switch et contrôleur reçoit sa propre adresse IP (alias ajouté sur
l'interface du conteneur si LABSIM_MANAGE_IPS=1, ce qui demande NET_ADMIN).
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import hashlib
import ipaddress
import logging
import os
import subprocess
import tempfile

import asyncssh
import uvicorn
import yaml

from .model import AccessPoint, Controller, Lab, Switch
from .snmp_agent import start_switch_agent
from .ssh_cli import start_ssh_server
from .web import controller_app, panel_app

log = logging.getLogger("labsim")


def load_topology(path: str) -> Lab:
    lab = Lab()
    with open(path) as f:
        topo = yaml.safe_load(f)
    defaults = topo.get("defaults", {})
    for t in topo["tenants"]:
        for c in t.get("controllers", []):
            lab.controllers[c["name"]] = Controller(c["name"], c["ip"], c["token"], tenant=t["name"])
        for s in t["switches"]:
            sw = Switch(
                name=s["name"], ip=s["ip"], kind=s["kind"], nports=s.get("ports", 24),
                tenant=t["name"], model=s.get("model", ""),
                snmp_community=s.get("snmp_community", defaults.get("snmp_community")),
                snmp_users=s.get("snmp_users", defaults.get("snmp_users", [])),
                ssh_users=s.get("ssh_users", defaults.get("ssh_users", {})),
                enable_secret=s.get("enable_secret"),
            )
            lab.switches[sw.name] = sw
            for a in s.get("aps", []):
                ap = AccessPoint(
                    id=a.get("id", a["name"].lower()), name=a["name"],
                    mac=a.get("mac", "02:00:%02x:%02x:%02x:%02x" % tuple(
                        int(x) for x in (sw.ip.split(".")[2:] + [a["port"], len(lab.aps)]))),
                    switch=sw.name, port=a["port"], boot_seconds=a.get("boot", 40),
                    clients_max=a.get("clients_max", 25), controller=a.get("controller"),
                )
                lab.aps[ap.id] = ap
                sw.ports[ap.port].ap_id = ap.id
    return lab


def add_ip_aliases(lab: Lab, dev: str) -> None:
    ips = [s.ip for s in lab.switches.values()] + [c.ip for c in lab.controllers.values()]
    for ip in ips:
        r = subprocess.run(["ip", "addr", "add", f"{ip}/32", "dev", dev], capture_output=True, text=True)
        if r.returncode and "File exists" not in r.stderr:
            log.error("alias %s : %s", ip, r.stderr.strip())
        else:
            log.info("alias IP %s sur %s", ip, dev)


def cle_hote(nom: str):
    """Clé d'hôte SSH propre à chaque switch et stable d'un démarrage à l'autre, comme sur un vrai équipement.
    Changer LABSIM_SSH_GRAINE simule des switchs remplacés. Clé prévisible : pour le labo seulement."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    graine = hashlib.sha256(f"{os.environ.get('LABSIM_SSH_GRAINE', 'labsim')}:{nom}".encode()).digest()
    return asyncssh.import_private_key(Ed25519PrivateKey.from_private_bytes(graine).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))


def self_signed(ips: list[str]) -> tuple[str, str]:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "labsim-controller")])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(dt.datetime.now(dt.UTC) - dt.timedelta(days=1))
            .not_valid_after(dt.datetime.now(dt.UTC) + dt.timedelta(days=3650))
            .add_extension(x509.SubjectAlternativeName(
                [x509.IPAddress(ipaddress.ip_address(i)) for i in ips]), critical=False)
            .sign(key, hashes.SHA256()))
    d = tempfile.mkdtemp()
    kp, cp = os.path.join(d, "key.pem"), os.path.join(d, "cert.pem")
    with open(kp, "wb") as f:
        f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                  serialization.NoEncryption()))
    with open(cp, "wb") as f:
        f.write(cert.public_bytes(serialization.Encoding.PEM))
    return kp, cp


async def amain(args) -> None:
    lab = load_topology(args.config)
    if os.environ.get("LABSIM_MANAGE_IPS") == "1":
        add_ip_aliases(lab, os.environ.get("LABSIM_DEV", "eth0"))

    snmp_port = int(os.environ.get("LABSIM_SNMP_PORT", 161))
    ssh_port = int(os.environ.get("LABSIM_SSH_PORT", 22))
    https_port = int(os.environ.get("LABSIM_HTTPS_PORT", 443))
    for sw in lab.switches.values():
        if sw.kind == "snmp" or sw.snmp_users or sw.snmp_community:
            start_switch_agent(lab, sw, snmp_port)
        if sw.kind in ("cisco_ios", "hp_procurve"):
            await start_ssh_server(lab, sw, cle_hote(sw.name), ssh_port)

    servers = [uvicorn.Server(uvicorn.Config(panel_app(lab), host="0.0.0.0", port=args.panel_port,
                                             log_level="warning"))]
    if lab.controllers:
        kp, cp = self_signed([c.ip for c in lab.controllers.values()])
        for c in lab.controllers.values():
            servers.append(uvicorn.Server(uvicorn.Config(
                controller_app(lab, c.name), host=c.ip, port=https_port, log_level="warning",
                ssl_keyfile=kp, ssl_certfile=cp)))
    lab.log(f"labo démarré : {len(lab.switches)} switchs, {len(lab.aps)} bornes, "
            f"{len(lab.controllers)} contrôleurs")
    await asyncio.gather(*(s.serve() for s in servers))


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    logging.getLogger("asyncssh").setLevel(logging.WARNING)
    p = argparse.ArgumentParser()
    p.add_argument("--config", default=os.environ.get("LABSIM_CONFIG", "topology.yaml"))
    p.add_argument("--panel-port", type=int, default=8081)
    asyncio.run(amain(p.parse_args()))


if __name__ == "__main__":
    main()
