"""Client OpenBao (KV v2 + Transit) authentifié par AppRole.

Le web écrit les secrets d'équipement sans pouvoir les relire ; le worker les lit.
Les politiques sont dans deploy/openbao/ ; ce module ne fait que les respecter.
"""
from __future__ import annotations

import asyncio
import base64
import time
import uuid
from typing import Any

import httpx

from .config import settings


class SecretError(Exception):
    pass


def switch_path(tenant_id: uuid.UUID, equipement_id: uuid.UUID) -> str:
    return f"tenants/{tenant_id}/switches/{equipement_id}"


def auth_path(tenant_id: uuid.UUID, provider_id: uuid.UUID) -> str:
    return f"tenants/{tenant_id}/auth/{provider_id}"


class Vault:
    async def write(self, path: str, data: dict[str, Any]) -> None: ...
    async def read(self, path: str) -> dict[str, Any]: ...
    async def delete(self, path: str) -> None: ...
    async def encrypt(self, key: str, plaintext: str) -> str: ...
    async def decrypt(self, key: str, ciphertext: str) -> str: ...
    async def health(self) -> bool: ...


class BaoVault(Vault):
    def __init__(self) -> None:
        s = settings()
        self.addr = s.bao_addr.rstrip("/")
        self.kv = s.bao_kv_mount
        self.transit = s.bao_transit_mount
        self.role_id = s.bao_role_id or s.read_file(s.bao_role_id_file)
        self.secret_id = s.bao_secret_id or s.read_file(s.bao_secret_id_file)
        self._token: str | None = None
        self._token_exp = 0.0
        self._lock = asyncio.Lock()
        self._client = httpx.AsyncClient(timeout=10, verify=s.bao_cacert or True)

    async def _login(self) -> str:
        async with self._lock:
            if self._token and time.time() < self._token_exp - 30:
                return self._token
            r = await self._client.post(f"{self.addr}/v1/auth/approle/login",
                                        json={"role_id": self.role_id, "secret_id": self.secret_id})
            if r.status_code != 200:
                raise SecretError(f"connexion AppRole refusée ({r.status_code})")
            auth = r.json()["auth"]
            self._token = auth["client_token"]
            self._token_exp = time.time() + int(auth.get("lease_duration") or 3600)
            return self._token

    async def _req(self, method: str, url: str, **kw) -> httpx.Response:
        for attempt in (1, 2):
            tok = await self._login()
            r = await self._client.request(method, f"{self.addr}/v1/{url}",
                                           headers={"X-Vault-Token": tok}, **kw)
            if r.status_code == 403 and attempt == 1:
                self._token = None       # jeton expiré : on se reconnecte une fois
                continue
            return r
        return r

    async def write(self, path: str, data: dict[str, Any]) -> None:
        r = await self._req("POST", f"{self.kv}/data/{path}", json={"data": data})
        if r.status_code not in (200, 204):
            raise SecretError(f"écriture du secret refusée ({r.status_code})")

    async def read(self, path: str) -> dict[str, Any]:
        r = await self._req("GET", f"{self.kv}/data/{path}")
        if r.status_code == 404:
            raise SecretError("secret introuvable")
        if r.status_code != 200:
            raise SecretError(f"lecture du secret refusée ({r.status_code})")
        return r.json()["data"]["data"]

    async def delete(self, path: str) -> None:
        await self._req("DELETE", f"{self.kv}/metadata/{path}")

    async def encrypt(self, key: str, plaintext: str) -> str:
        r = await self._req("POST", f"{self.transit}/encrypt/{key}",
                            json={"plaintext": base64.b64encode(plaintext.encode()).decode()})
        if r.status_code != 200:
            raise SecretError(f"chiffrement refusé ({r.status_code})")
        return r.json()["data"]["ciphertext"]

    async def decrypt(self, key: str, ciphertext: str) -> str:
        r = await self._req("POST", f"{self.transit}/decrypt/{key}", json={"ciphertext": ciphertext})
        if r.status_code != 200:
            raise SecretError(f"déchiffrement refusé ({r.status_code})")
        return base64.b64decode(r.json()["data"]["plaintext"]).decode()

    async def health(self) -> bool:
        try:
            r = await self._client.get(f"{self.addr}/v1/sys/health")
            return r.status_code == 200
        except httpx.HTTPError:
            return False


class FakeVault(Vault):
    """Coffre en mémoire pour les tests ; applique les mêmes règles que les politiques."""

    store: dict[str, dict] = {}

    def __init__(self, role: str = "web") -> None:
        self.role = role

    def _check(self, path: str, op: str) -> None:
        sw = "/switches/" in path
        allowed = {
            ("web", "write"): True, ("web", "read"): not sw, ("web", "delete"): True,
            ("worker", "read"): sw, ("worker", "write"): False, ("worker", "delete"): False,
        }[(self.role, op)]
        if not allowed:
            raise SecretError(f"accès {op} refusé au rôle {self.role}")

    async def write(self, path, data):
        self._check(path, "write")
        FakeVault.store[path] = dict(data)

    async def read(self, path):
        self._check(path, "read")
        if path not in FakeVault.store:
            raise SecretError("secret introuvable")
        return dict(FakeVault.store[path])

    async def delete(self, path):
        self._check(path, "delete")
        FakeVault.store.pop(path, None)

    async def encrypt(self, key, plaintext):
        if self.role != "web":
            raise SecretError("transit refusé")
        return "fake:v1:" + base64.b64encode(plaintext.encode()).decode()

    async def decrypt(self, key, ciphertext):
        if self.role != "web":
            raise SecretError("transit refusé")
        return base64.b64decode(ciphertext.removeprefix("fake:v1:")).decode()

    async def health(self):
        return True


_vault: Vault | None = None


def vault(role: str = "web") -> Vault:
    global _vault
    if _vault is None:
        _vault = FakeVault(role) if settings().bao_fake else BaoVault()
    return _vault


def set_vault(v: Vault | None) -> None:
    global _vault
    _vault = v
