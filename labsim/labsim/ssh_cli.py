"""Serveur SSH simulé : CLI de switch PoE en dialecte « cisco_ios » ou « hp_procurve ».

La CLI fait écho des caractères comme un vrai terminal, gère les modes
exec / config / interface, la pagination et les commandes PoE ; c'est ce
qu'attend Netmiko (et SSHDetect pour la détection du type).
"""
from __future__ import annotations

import asyncio
import logging
import re

import asyncssh

from .model import Lab, Switch

log = logging.getLogger("labsim.ssh")


class Cli:
    """Interpréteur de commandes indépendant du transport (testable)."""

    def __init__(self, lab: Lab, sw: Switch, privileged: bool):
        self.lab, self.sw = lab, sw
        self.mode = "exec" if privileged else "user"
        self.iface: int | None = None
        self.awaiting_enable = False

    # ---- prompts ----------------------------------------------------------
    def prompt(self) -> str:
        h = self.sw.name
        if self.awaiting_enable:
            return "Password: "
        if self.mode == "user":
            return f"{h}>"
        if self.mode == "exec":
            return f"{h}#"
        if self.mode == "config":
            return f"{h}(config)#"
        if self.sw.kind == "hp_procurve":
            return f"{h}(eth-{self.iface})#"
        return f"{h}(config-if)#"

    def banner(self) -> str:
        if self.sw.kind == "hp_procurve":
            return ("\r\nLabSim Switch 2930F-48G-PoE+\r\nSoftware revision WC.16.11.0012\r\n\r\n"
                    "(C) Copyright 2024 LabSim\r\n\r\nPress any key to continue\r\n")
        return "\r\n"

    # ---- utilitaires ---------------------------------------------------------
    def parse_port(self, token: str) -> int | None:
        m = re.search(r"(\d+)$", token or "")
        if not m:
            return None
        n = int(m.group(1))
        return n if n in self.sw.ports else None

    def port_name(self, n: int) -> str:
        return f"Gi1/0/{n}" if self.sw.kind == "cisco_ios" else str(n)

    # ---- exécution -------------------------------------------------------------
    def run(self, line: str) -> str:
        if self.awaiting_enable:
            self.awaiting_enable = False
            if line == (self.sw.enable_secret or ""):
                self.mode = "exec"
                return ""
            return "% Access denied\r\n"
        cmd = line.strip()
        if not cmd:
            return ""
        low = cmd.lower()
        words = low.split()

        if words[0] in ("exit", "quit", "logout"):
            if self.mode == "interface":
                self.mode, self.iface = "config", None
                return ""
            if self.mode == "config":
                self.mode = "exec"
                return ""
            raise EOFError
        if low == "end":
            if self.mode in ("config", "interface"):
                self.mode, self.iface = "exec", None
            return ""
        if words[0] in ("terminal", "no") and len(words) > 1 and words[1] in ("length", "width", "page"):
            return ""
        if low in ("no page",):
            return ""
        if words[0] == "enable" and self.mode == "user":
            if self.sw.enable_secret:
                self.awaiting_enable = True
                return ""
            self.mode = "exec"
            return ""
        if words[0] == "enable":
            return ""

        if self.mode in ("exec", "user"):
            return self.run_exec(cmd, words)
        return self.run_config(cmd, words)

    def run_exec(self, cmd: str, words: list[str]) -> str:
        sw = self.sw
        if words[:2] in (["configure", "terminal"], ["configure", "term"], ["conf", "t"]) or words == ["configure"]:
            if self.mode != "exec":
                return "% Invalid input detected at '^' marker.\r\n"
            self.mode = "config"
            return "Enter configuration commands, one per line.  End with CNTL/Z.\r\n" if sw.kind == "cisco_ios" else ""
        if words[:2] == ["show", "version"]:
            if sw.kind == "cisco_ios":
                return ("Cisco IOS Software, LabSim Software (LABSIM-UNIVERSALK9-M), Version 15.2(7)E8\r\n"
                        f"{sw.name} uptime is 3 weeks, 2 days\r\n"
                        "Model number                    : LABSIM-C2960X-24PS-L\r\n")
            return ("Image stamp:    /ws/swbuildm/rel_ukiah_qaoff/code/build/bom(swbuildm_rel_ukiah_qaoff_rel_ukiah)\r\n"
                    "                WC.16.11.0012\r\n")
        if words[:2] == ["show", "system"] and sw.kind == "hp_procurve":
            return f"\r\n Status and Counters - General System Information\r\n\r\n  System Name        : {sw.name}\r\n"
        if words[0] == "write" or words[:2] == ["copy", "running-config"]:
            self.lab.save_config(sw)
            return "Building configuration...\r\n[OK]\r\n" if sw.kind == "cisco_ios" else ""
        if words[:2] == ["show", "power"] and sw.kind == "cisco_ios" and len(words) >= 3 and words[2] == "inline":
            return self.show_cisco(words[3] if len(words) > 3 else None)
        if words[:2] == ["show", "power-over-ethernet"] and sw.kind == "hp_procurve":
            return self.show_procurve(words[2] if len(words) > 2 else None)
        if words[0] == "show":
            return ""
        return self.invalid()

    def invalid(self) -> str:
        if self.sw.kind == "hp_procurve":
            return "Invalid input: \r\n"
        return "                    ^\r\n% Invalid input detected at '^' marker.\r\n\r\n"

    def run_config(self, cmd: str, words: list[str]) -> str:
        sw = self.sw
        if words[0] in ("interface", "int"):
            n = self.parse_port(words[1] if len(words) > 1 else "")
            if n is None:
                return self.invalid()
            self.mode, self.iface = "interface", n
            return ""
        if self.mode == "interface":
            if sw.kind == "cisco_ios" and words[:2] == ["power", "inline"]:
                self.lab.set_poe(sw, self.iface, words[2:3] != ["never"], "ssh")
                return ""
            if sw.kind == "hp_procurve" and words == ["power-over-ethernet"]:
                self.lab.set_poe(sw, self.iface, True, "ssh")
                return ""
            if sw.kind == "hp_procurve" and words == ["no", "power-over-ethernet"]:
                self.lab.set_poe(sw, self.iface, False, "ssh")
                return ""
        if words[0] == "write":
            self.lab.save_config(sw)
            return ""
        if words[0] in ("hostname", "description", "name"):
            return ""
        return self.invalid()

    def show_cisco(self, token: str | None) -> str:
        sw, lab = self.sw, self.lab
        ports = [self.parse_port(token)] if token else list(sw.ports)
        if None in ports:
            return self.invalid()
        out = ["", "Module   Available     Used     Remaining",
               "          (Watts)     (Watts)    (Watts)",
               "------   ---------   --------   ---------",
               f"1           370.0       {lab.total_power_w(sw):6.1f}      {370 - lab.total_power_w(sw):6.1f}",
               "Interface Admin  Oper       Power   Device              Class Max",
               "                            (Watts)",
               "--------- ------ ---------- ------- ------------------- ----- ----"]
        for n in ports:
            p = sw.ports[n]
            st = lab.port_status(sw, n)
            ap = lab.ap_on(sw, n)
            oper = {"disabled": "off", "searching": "off", "delivering": "on"}[st]
            dev = (ap.name if ap and st == "delivering" else "n/a")[:19]
            out.append(f"{self.port_name(n):<9} {'auto' if p.admin_on else 'off':<6} {oper:<10} "
                       f"{lab.port_power_w(sw, n):<7.1f} {dev:<19} {'4' if st == 'delivering' else 'n/a':<5} 30.0")
        return "\r\n".join(out) + "\r\n"

    def show_procurve(self, token: str | None) -> str:
        sw, lab = self.sw, self.lab
        if token in (None, "brief"):
            out = ["", " Status and Configuration Information", "",
                   "  Available: 370 W  Used: %.1f W  Remaining: %.1f W" % (lab.total_power_w(sw), 370 - lab.total_power_w(sw)),
                   "", "  Port   Power  Power      Detection   Power",
                   "         Enable Priority   Status      Drawn",
                   "  ------ ------ ---------- ----------- -------"]
            for n, p in sw.ports.items():
                st = lab.port_status(sw, n)
                out.append(f"  {n:<6} {'Yes' if p.admin_on else 'No':<6} low        "
                           f"{ {'disabled': 'Off', 'searching': 'Searching', 'delivering': 'Delivering'}[st]:<11} "
                           f"{lab.port_power_w(sw, n):.1f} W")
            return "\r\n".join(out) + "\r\n"
        n = self.parse_port(token)
        if n is None:
            return self.invalid()
        p = sw.ports[n]
        st = lab.port_status(sw, n)
        stat = {"disabled": "Off", "searching": "Searching", "delivering": "Delivering"}[st]
        return ("\r\n Status and Configuration Information for port %d\r\n\r\n"
                "  Power Enable      : %-19s PoE Port Status   : %s\r\n"
                "  PLC Class/Type    : %-19s Priority Config   : low\r\n"
                "  Pre-std Detect    : off                 Configured Type   :\r\n"
                "  Alloc By Config   : usage               Power Drawn       : %.1f W\r\n\r\n"
                % (n, "Yes" if p.admin_on else "No", stat, "4/2" if st == "delivering" else "0/-",
                   lab.port_power_w(sw, n)))


class SwitchSSHServer(asyncssh.SSHServer):
    def __init__(self, lab: Lab, sw: Switch):
        self.lab, self.sw = lab, sw

    def connection_made(self, conn):
        if not self.lab.is_up(self.sw):
            conn.close()

    def begin_auth(self, username: str) -> bool:
        return True

    def password_auth_supported(self) -> bool:
        return True

    def validate_password(self, username: str, password: str) -> bool:
        return self.sw.ssh_users.get(username) == password


async def handle_session(lab: Lab, sw: Switch, process: asyncssh.SSHServerProcess) -> None:
    cli = Cli(lab, sw, privileged=sw.enable_secret is None)
    w = process.stdout.write
    w(cli.banner())
    if sw.kind == "hp_procurve":
        # attend « une touche » comme un vrai ProCurve
        try:
            await asyncio.wait_for(process.stdin.read(1), timeout=30)
        except (asyncio.TimeoutError, asyncssh.BreakReceived):
            pass
        w("\r\n")
    w(cli.prompt())
    buf = ""
    last_cr = False
    try:
        while True:
            data = await process.stdin.read(1024)
            if not data:
                break
            for ch in data:
                if ch in "\r\n":
                    if ch == "\n" and buf == "" and last_cr:
                        last_cr = False
                        continue
                    last_cr = ch == "\r"
                    w("\r\n")
                    try:
                        out = cli.run(buf)
                    except EOFError:
                        process.exit(0)
                        return
                    if out:
                        w(out)
                    w(cli.prompt())
                    buf = ""
                elif ch in "\x7f\b":
                    last_cr = False
                    if buf:
                        buf = buf[:-1]
                        w("\b \b")
                elif ch == "\x1a":   # Ctrl-Z
                    cli.mode, cli.iface = "exec", None
                    w("\r\n" + cli.prompt())
                elif ch == "\x03":
                    buf = ""
                    w("^C\r\n" + cli.prompt())
                elif ch >= " ":
                    buf += ch
                    if not cli.awaiting_enable:
                        w(ch)
            if not lab.is_up(sw):
                break
    except (asyncssh.BreakReceived, asyncssh.TerminalSizeChanged, ConnectionError):
        pass
    process.close()


async def start_ssh_server(lab: Lab, sw: Switch, host_key, port: int = 22):
    async def proc(process):
        await handle_session(lab, sw, process)

    srv = await asyncssh.create_server(
        lambda: SwitchSSHServer(lab, sw), sw.ip, port,
        server_host_keys=[host_key], process_factory=proc,
        encoding="utf-8", line_editor=False,
    )
    log.info("serveur SSH %s (%s) sur %s:%d", sw.name, sw.kind, sw.ip, port)
    return srv
