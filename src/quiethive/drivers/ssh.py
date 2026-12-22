"""Driver SSH multi-constructeurs : Netmiko pour le dialogue, profil constructeur pour les commandes."""
from __future__ import annotations

import asyncio
import os
import re
import socket
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from .base import Driver, DriverError, IdentiteChangee, PortInfo, Unreachable, empreinte
from .profil import ProfilModel

_pool = ThreadPoolExecutor(max_workers=16, thread_name_prefix="ssh")


def set_pool_size(n: int) -> None:
    global _pool
    _pool = ThreadPoolExecutor(max_workers=n, thread_name_prefix="ssh")


async def run_sync(fn, *args):
    return await asyncio.get_running_loop().run_in_executor(_pool, fn, *args)


class SshParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    port_tcp: int = Field(22, description="Port TCP SSH")
    timeout_s: float = 15.0


class SshSecret(BaseModel):
    model_config = ConfigDict(extra="forbid")
    utilisateur: str = ""
    mot_de_passe: str = ""
    cle_privee: str = ""
    enable: str = ""


def _netmiko_errors():
    from netmiko.exceptions import NetmikoAuthenticationException, NetmikoTimeoutException
    return NetmikoTimeoutException, NetmikoAuthenticationException


def connect_params(ip: str, params: SshParams, secret: SshSecret, device_type: str) -> dict[str, Any]:
    d: dict[str, Any] = dict(device_type=device_type, host=ip, port=params.port_tcp,
                             username=secret.utilisateur, conn_timeout=params.timeout_s,
                             auth_timeout=params.timeout_s, banner_timeout=params.timeout_s,
                             fast_cli=False)
    if secret.mot_de_passe:
        d["password"] = secret.mot_de_passe
    if secret.cle_privee:
        import io

        import paramiko
        for cls in (paramiko.Ed25519Key, paramiko.ECDSAKey, paramiko.RSAKey):
            try:
                d["pkey"] = cls.from_private_key(io.StringIO(secret.cle_privee))
                d["use_keys"] = True
                break
            except Exception:
                continue
    if secret.enable:
        d["secret"] = secret.enable
    return d


def lire_cle(ip: str, params: SshParams) -> str:
    """Identité SSH présentée par l'équipement (« type base64 »), lue sans s'authentifier."""
    import paramiko
    try:
        sock = socket.create_connection((ip, params.port_tcp), timeout=params.timeout_s)
    except OSError as e:
        raise Unreachable(f"SSH injoignable : {e}") from e
    t = None
    try:
        t = paramiko.Transport(sock)
        t.banner_timeout = params.timeout_s
        t.start_client(timeout=params.timeout_s)
        k = t.get_remote_server_key()
        return f"{k.get_name()} {k.get_base64()}"
    except (paramiko.SSHException, EOFError, OSError) as e:
        raise Unreachable(f"SSH injoignable : {e}") from e
    finally:
        if t is not None:
            t.close()
        sock.close()


@contextmanager
def _identite_exigee(ip: str, params: SshParams, cle: str):
    """Paramètres Netmiko qui n'acceptent que cette identité, vérifiée avant l'envoi du mot de passe."""
    from paramiko import BadHostKeyException
    hote = ip if params.port_tcp == 22 else f"[{ip}]:{params.port_tcp}"
    fd, chemin = tempfile.mkstemp(prefix="qh-hote-")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(f"{hote} {cle}\n")
        yield dict(ssh_strict=True, alt_host_keys=True, alt_key_file=chemin)
    except Exception as e:
        cause: BaseException | None = e
        while cause is not None and not isinstance(cause, BadHostKeyException):     # Netmiko l'emballe
            cause = cause.__cause__ or cause.__context__
        if cause is None:
            raise
        vue = f"{cause.key.get_name()} {cause.key.get_base64()}"
        raise IdentiteChangee(f"identité SSH inattendue ({empreinte(vue)} au lieu de {empreinte(cle)}) : "
                              "mot de passe non envoyé", vue) from e
    finally:
        os.unlink(chemin)


def detect_type(ip: str, params: SshParams, secret: SshSecret, cle: str) -> str | None:
    """SSHDetect : propose un type Netmiko (lent, ~7 s par commande essayée)."""
    from netmiko.ssh_autodetect import SSHDetect
    TO, AUTHE = _netmiko_errors()
    try:
        with _identite_exigee(ip, params, cle) as strict:
            return SSHDetect(**connect_params(ip, params, secret, "autodetect"), **strict).autodetect()
    except AUTHE as e:
        raise DriverError("authentification SSH refusée") from e
    except (TO, socket.error, EOFError) as e:
        raise Unreachable(f"SSH injoignable : {e}") from e


class SshProfileDriver(Driver):
    name = "ssh_profil"
    label = "SSH multi-constructeurs (profil)"
    methode = "ssh"
    type = "switch"
    capabilities = {"poe", "ports"}
    Params = SshParams
    Secret = SshSecret

    def __init__(self, equip, secret):
        super().__init__(equip, secret)
        if equip.profil is None:
            raise DriverError("aucun profil constructeur associé au switch")
        self.profil: ProfilModel = equip.profil if isinstance(equip.profil, ProfilModel) else ProfilModel(**equip.profil)
        self.conn = None
        self.device_type = equip.netmiko_type or self.profil.netmiko_type
        self.last_output = ""

    # -- session ------------------------------------------------------------
    def _open_sync(self):
        from netmiko import ConnectHandler
        TO, AUTHE = _netmiko_errors()
        cle = self.equip.cle_ssh or self.cle_apprise
        if not cle:         # première connexion : l'identité est relevée, puis exigée comme les suivantes
            cle = self.cle_apprise = lire_cle(self.equip.ip, self.params)
        try:
            with _identite_exigee(self.equip.ip, self.params, cle) as strict:
                c = ConnectHandler(**connect_params(self.equip.ip, self.params, self.secret, self.device_type), **strict)
            if self.device_type == "generic":
                if self.profil.pagination:
                    c.send_command_timing(self.profil.pagination)
                if self.profil.enable:
                    c.enable()
            elif self.secret.enable and not c.check_enable_mode():
                c.enable()
            return c
        except AUTHE as e:
            raise DriverError("authentification SSH refusée") from e
        except (TO, socket.error, EOFError, OSError) as e:
            raise Unreachable(f"SSH injoignable : {e}") from e

    async def open(self) -> None:
        self.conn = await run_sync(self._open_sync)

    async def close(self) -> None:
        if self.conn is not None:
            c, self.conn = self.conn, None
            try:
                await run_sync(c.disconnect)
            except Exception:
                pass

    def _cmd(self, cmd: str) -> str:
        kw: dict[str, Any] = {"read_timeout": self.params.timeout_s * 2}
        if self.device_type == "generic" and self.profil.prompt:
            kw["expect_string"] = self.profil.prompt
        try:
            out = self.conn.send_command(cmd, **kw)
        except OSError as e:
            raise Unreachable(f"session SSH perdue : {e}") from e
        except Exception as e:
            raise DriverError(f"commande « {cmd} » : {e}") from e
        self.last_output = out
        return out

    async def run(self, cmd: str) -> str:
        if self.conn is None:
            await self.open()
        return await run_sync(self._cmd, cmd)

    # -- opérations ---------------------------------------------------------
    async def read_port(self, port: str) -> tuple[bool, float | None, str]:
        out = await self.run(self.profil.etat.commande.replace("{port}", port))
        try:
            etat = self.profil.parse_etat(out)
        except ValueError as e:
            raise DriverError(f"port {port} : {e}") from e
        puissance = None
        if self.profil.puissance:
            src = out if not self.profil.puissance.commande else await self.run(
                self.profil.puissance.commande.replace("{port}", port))
            puissance = self.profil.parse_puissance(src)
        return etat, puissance, out

    async def get_poe(self, port: str) -> bool:
        return (await self.read_port(port))[0]

    async def read_ports(self, ports: list[str]) -> dict[str, PortInfo]:
        if self.profil.liste_ports and len(ports) > 2:
            tous = {p.port: p for p in await self.list_ports()}
            if all(p in tous for p in ports):
                return {p: tous[p] for p in ports}
        out = {}
        for p in ports:
            etat, pw, _ = await self.read_port(p)
            out[p] = PortInfo(port=p, poe=etat, puissance_w=pw,
                              statut=None if pw is None else ("delivering" if pw > 0 else "searching"))
        return out

    async def lire_ports(self, ports: list[str]) -> tuple[dict[str, PortInfo], dict[str, str]]:
        """Une seule commande de liste suffit en général ; seuls les ports qui n'y sont pas sont lus à part."""
        lus: dict[str, PortInfo] = {}
        if self.profil.liste_ports and len(ports) > 2:
            try:
                lus = {p.port: p for p in await self.list_ports() if p.port in ports and p.poe is not None}
            except Unreachable:
                raise
            except DriverError:
                pass            # liste inexploitable : lecture port par port
        return await self._un_par_un([p for p in ports if p not in lus], lus)

    async def set_poe(self, port: str, on: bool) -> None:
        if self.conn is None:
            await self.open()
        cmds = [c.replace("{port}", port) for c in (self.profil.allumer if on else self.profil.eteindre)]

        def _do():
            try:
                out = self.conn.send_config_set(cmds, read_timeout=self.params.timeout_s * 2)
            except OSError as e:
                raise Unreachable(f"session SSH perdue : {e}") from e
            except Exception as e:
                raise DriverError(f"configuration refusée : {e}") from e
            if re.search(r"% ?Invalid|Invalid input|Unknown command|% Error", out):
                raise DriverError(f"commande refusée par le switch : {out.strip()[-200:]}")
            return out

        self.last_output = await run_sync(_do)
        if self.profil.sauvegarder_config:
            await self.save_config()

    async def save_config(self) -> None:
        await self.run(self.profil.commande_sauvegarde)

    async def list_ports(self) -> list[PortInfo]:
        lp = self.profil.liste_ports
        if not lp:
            raise DriverError("le profil ne définit pas de commande de liste des ports")
        out = await self.run(lp.commande)
        res = []
        for m in re.finditer(lp.expression, out, re.MULTILINE):
            etat = m.group("etat").strip().lower()
            poe = True if etat == self.profil.etat.allume.lower() else False if etat == self.profil.etat.eteint.lower() else None
            pw = None
            if "puissance" in m.groupdict() and m.group("puissance"):
                try:
                    pw = float(m.group("puissance"))
                except ValueError:
                    pw = None
            res.append(PortInfo(port=m.group("port"), poe=poe, puissance_w=pw,
                                statut="delivering" if (pw or 0) > 0 else None))
        if not res:
            raise DriverError("la commande de liste des ports ne renvoie aucun port reconnu")
        return res
