"""État simulé du laboratoire : switchs PoE, bornes Wi-Fi et contrôleurs.

Le modèle est volontairement « physique » : une borne n'est alimentée que si le
port PoE de son switch est actif, elle met quelques dizaines de secondes à
démarrer, puis ses clients se connectent selon l'heure de la journée.
"""
from __future__ import annotations

import hashlib
import math
import random
import time
from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Paris")


@dataclass
class Port:
    index: int
    admin_on: bool = True          # running-config
    saved_on: bool = True          # startup-config
    ap_id: str | None = None
    powered_since: float | None = field(default_factory=time.time)


@dataclass
class AccessPoint:
    id: str
    name: str
    mac: str
    switch: str
    port: int
    boot_seconds: int = 40
    radio_on: bool = True
    clients_max: int = 25
    locate_until: float = 0.0
    controller: str | None = None


@dataclass
class Switch:
    name: str
    ip: str
    kind: str                       # snmp | cisco_ios | hp_procurve
    nports: int = 24
    tenant: str = ""
    model: str = ""
    snmp_community: str | None = None
    snmp_users: list[dict] = field(default_factory=list)
    ssh_users: dict[str, str] = field(default_factory=dict)
    enable_secret: str | None = None
    ports: dict[int, Port] = field(default_factory=dict)
    reachable: bool = True
    rebooting_until: float = 0.0
    writes: int = 0

    def __post_init__(self) -> None:
        if not self.ports:
            self.ports = {i: Port(i) for i in range(1, self.nports + 1)}


@dataclass
class Controller:
    name: str
    ip: str
    token: str
    tenant: str = ""
    reachable: bool = True


class Lab:
    def __init__(self) -> None:
        self.switches: dict[str, Switch] = {}
        self.aps: dict[str, AccessPoint] = {}
        self.controllers: dict[str, Controller] = {}
        self.events: list[tuple[float, str]] = []
        self.listeners: list = []   # callbacks(ip, up: bool)

    # ---- journal du labo -------------------------------------------------
    def log(self, msg: str) -> None:
        self.events.append((time.time(), msg))
        del self.events[:-300]

    # ---- accès -----------------------------------------------------------
    def switch_by_ip(self, ip: str) -> Switch | None:
        return next((s for s in self.switches.values() if s.ip == ip), None)

    def ap_on(self, sw: Switch, port: int) -> AccessPoint | None:
        p = sw.ports.get(port)
        return self.aps.get(p.ap_id) if p and p.ap_id else None

    def is_up(self, sw: Switch) -> bool:
        return sw.reachable and time.time() >= sw.rebooting_until

    # ---- PoE -------------------------------------------------------------
    def set_poe(self, sw: Switch, port: int, on: bool, via: str) -> None:
        p = sw.ports[port]
        if p.admin_on != on:
            p.admin_on = on
            p.powered_since = time.time() if on else None
            sw.writes += 1
            ap = self.ap_on(sw, port)
            self.log(f"{sw.name} port {port} PoE {'ON' if on else 'OFF'} via {via}"
                     + (f" ({ap.name})" if ap else ""))

    def save_config(self, sw: Switch) -> None:
        for p in sw.ports.values():
            p.saved_on = p.admin_on
        self.log(f"{sw.name} write memory")

    def reboot(self, sw: Switch, seconds: int = 25) -> None:
        sw.rebooting_until = time.time() + seconds
        now = time.time()
        for p in sw.ports.values():
            p.admin_on = p.saved_on
            p.powered_since = now + seconds if p.admin_on else None
        self.log(f"{sw.name} redémarre ({seconds}s), config de démarrage rechargée")

    # ---- physique des bornes --------------------------------------------
    def port_status(self, sw: Switch, port: int) -> str:
        """disabled | searching | delivering"""
        p = sw.ports[port]
        if not p.admin_on:
            return "disabled"
        if p.ap_id is None:
            return "searching"
        if p.powered_since and time.time() < p.powered_since:
            return "searching"
        return "delivering"

    def ap_state(self, ap: AccessPoint) -> str:
        """off | booting | online"""
        sw = self.switches[ap.switch]
        p = sw.ports[ap.port]
        if not p.admin_on or p.powered_since is None or time.time() < p.powered_since:
            return "off"
        if time.time() - p.powered_since < ap.boot_seconds:
            return "booting"
        return "online"

    def ap_clients(self, ap: AccessPoint) -> int:
        if self.ap_state(ap) != "online" or not ap.radio_on:
            return 0
        now = datetime.now(TZ)
        h = now.hour + now.minute / 60
        # activité de classe : forte 8h30-11h45 et 13h30-16h30
        school = 1.0 if (8.5 <= h <= 11.75 or 13.5 <= h <= 16.5) and now.weekday() < 5 else 0.15
        seed = int(hashlib.md5(f"{ap.id}{int(time.time() // 300)}".encode()).hexdigest(), 16)
        rnd = random.Random(seed)
        since = time.time() - (self.switches[ap.switch].ports[ap.port].powered_since or time.time())
        ramp = min(1.0, max(0.0, (since - ap.boot_seconds) / 180))
        return int(round(ap.clients_max * school * ramp * (0.55 + 0.45 * rnd.random())))

    def port_power_w(self, sw: Switch, port: int) -> float:
        ap = self.ap_on(sw, port)
        if ap is None or self.port_status(sw, port) != "delivering":
            return 0.0
        st = self.ap_state(ap)
        if st == "booting":
            return 4.6
        return round(6.8 + 0.12 * self.ap_clients(ap) + 0.4 * math.sin(time.time() / 60), 1)

    def total_power_w(self, sw: Switch) -> float:
        return round(sum(self.port_power_w(sw, i) for i in sw.ports), 1)
