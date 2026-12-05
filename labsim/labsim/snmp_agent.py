"""Agent SNMP simulé : un moteur pysnmp par switch, MIB POWER-ETHERNET (RFC 3621).

Seuls les objets utiles au pilotage PoE sont servis :
  system (sysDescr, sysUpTime, sysName), ifDescr,
  pethPsePortTable (.3 AdminEnable en écriture, .6 DetectionStatus, .10 Classification),
  pethMainPseTable (.2 Power, .3 OperStatus, .4 ConsumptionPower).
"""
from __future__ import annotations

import bisect
import logging
import time

from pysnmp.carrier.asyncio.dgram import udp
from pysnmp.entity import config, engine
from pysnmp.entity.rfc3413 import cmdrsp, context
from pysnmp.proto import rfc1902, rfc1905
from pysnmp.smi import error as smi_error
from pysnmp.smi.instrum import AbstractMibInstrumController
from pyasn1.type import univ

from .model import Lab, Switch

log = logging.getLogger("labsim.snmp")

SYS = (1, 3, 6, 1, 2, 1, 1)
IFDESCR = (1, 3, 6, 1, 2, 1, 2, 2, 1, 2)
PSE_PORT = (1, 3, 6, 1, 2, 1, 105, 1, 1, 1)
PSE_MAIN = (1, 3, 6, 1, 2, 1, 105, 1, 3, 1, 1)
ADMIN_COL = 3
DETECT = {"disabled": 1, "searching": 2, "delivering": 3}

AUTH = {"SHA": config.USM_AUTH_HMAC96_SHA, "MD5": config.USM_AUTH_HMAC96_MD5,
        "SHA256": config.USM_AUTH_HMAC192_SHA256, "NONE": config.USM_AUTH_NONE}
PRIV = {"AES": config.USM_PRIV_CFB128_AES, "DES": config.USM_PRIV_CBC56_DES,
        "NONE": config.USM_PRIV_NONE}


class SwitchMib(AbstractMibInstrumController):
    def __init__(self, lab: Lab, sw: Switch):
        self.lab, self.sw = lab, sw
        self.boot = time.time()

    # -- construction de la vue -------------------------------------------
    def _table(self) -> dict[tuple, object]:
        sw, lab = self.sw, self.lab
        t: dict[tuple, object] = {
            SYS + (1, 0): rfc1902.OctetString(f"LabSim PoE switch {sw.model or sw.kind} - {sw.name}"),
            SYS + (3, 0): rfc1902.TimeTicks(int((time.time() - self.boot) * 100) % 2**32),
            SYS + (5, 0): rfc1902.OctetString(sw.name),
        }
        for i in sw.ports:
            t[IFDESCR + (i,)] = rfc1902.OctetString(f"port {i}")
            st = lab.port_status(sw, i)
            t[PSE_PORT + (ADMIN_COL, 1, i)] = rfc1902.Integer32(1 if sw.ports[i].admin_on else 2)
            t[PSE_PORT + (6, 1, i)] = rfc1902.Integer32(DETECT[st])
            t[PSE_PORT + (10, 1, i)] = rfc1902.Integer32(5 if st == "delivering" else 1)
        t[PSE_MAIN + (2, 1)] = rfc1902.Gauge32(370)
        t[PSE_MAIN + (3, 1)] = rfc1902.Integer32(1)
        t[PSE_MAIN + (4, 1)] = rfc1902.Gauge32(int(lab.total_power_w(sw)))
        return t

    # -- opérations ---------------------------------------------------------
    def read_variables(self, *varBinds, **context):
        t = self._table()
        out = []
        for oid, _ in varBinds:
            key = tuple(oid)
            out.append((oid, t.get(key, rfc1905.noSuchInstance)))
        return out

    def read_next_variables(self, *varBinds, **context):
        t = self._table()
        keys = sorted(t)
        out = []
        for oid, _ in varBinds:
            i = bisect.bisect_right(keys, tuple(oid))
            if i < len(keys):
                out.append((rfc1902.ObjectName(keys[i]), t[keys[i]]))
            else:
                out.append((oid, rfc1905.endOfMibView))
        return out

    def write_variables(self, *varBinds, **context):
        out = []
        for idx, (oid, val) in enumerate(varBinds):
            key = tuple(oid)
            if len(key) == len(PSE_PORT) + 3 and key[: len(PSE_PORT) + 1] == PSE_PORT + (ADMIN_COL,):
                port = key[-1]
                if key[-2] != 1 or port not in self.sw.ports:
                    raise smi_error.NoCreationError(name=oid, idx=idx)
                v = int(val)
                if v not in (1, 2):
                    raise smi_error.WrongValueError(name=oid, idx=idx)
                self.lab.set_poe(self.sw, port, v == 1, "snmp")
                out.append((oid, rfc1902.Integer32(v)))
            else:
                raise smi_error.NotWritableError(name=oid, idx=idx)
        return out


class GatedUdpTransport(udp.UdpTransport):
    """Transport UDP qui ignore les requêtes quand le switch est « injoignable »."""

    gate = staticmethod(lambda: True)

    def datagram_received(self, datagram, transportAddress):
        if self.gate():
            super().datagram_received(datagram, transportAddress)


def start_switch_agent(lab: Lab, sw: Switch, port: int = 161) -> engine.SnmpEngine:
    eid = "8000c53f04" + "".join(f"{int(o):02x}" for o in sw.ip.split("."))
    e = engine.SnmpEngine(univ.OctetString(hexValue=eid))
    tr = GatedUdpTransport()
    tr.gate = lambda: lab.is_up(sw)
    config.add_transport(e, udp.DOMAIN_NAME, tr.open_server_mode((sw.ip, port)))
    if sw.snmp_community:
        config.add_v1_system(e, "area", sw.snmp_community)
    for u in sw.snmp_users:
        config.add_v3_user(
            e, u["user"],
            AUTH[u.get("auth_proto", "SHA").upper()], u.get("auth_key"),
            PRIV[u.get("priv_proto", "AES").upper()], u.get("priv_key"),
        )
    ctx = context.SnmpContext(e)
    ctx.unregister_context_name(b"")
    ctx.register_context_name(b"", SwitchMib(lab, sw))
    cmdrsp.GetCommandResponder(e, ctx)
    cmdrsp.NextCommandResponder(e, ctx)
    cmdrsp.BulkCommandResponder(e, ctx)
    cmdrsp.SetCommandResponder(e, ctx)
    log.info("agent SNMP %s sur %s:%d", sw.name, sw.ip, port)
    return e
