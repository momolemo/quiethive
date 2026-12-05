"""Driver Python d'exemple : contrôleur Wi-Fi par API REST (contrôleur du labo simulé).

Sert de modèle pour écrire le driver d'un vrai contrôleur : une classe déclarée
comme entry point dans le groupe « quiethive.drivers ».
"""
from __future__ import annotations

import httpx
from pydantic import BaseModel, ConfigDict, Field

from .base import ApInfo, Driver, DriverError, Unreachable


class WlcParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field("", description="URL de base de l'API ; vide = https://<ip>")
    verifier_tls: bool = Field(False, description="Vérifier le certificat du contrôleur")
    timeout_s: float = 5.0


class WlcSecret(BaseModel):
    model_config = ConfigDict(extra="forbid")
    jeton: str = ""


class LabSimWlcDriver(Driver):
    name = "labsim_wlc"
    label = "Contrôleur REST (labo simulé)"
    methode = "api"
    type = "controleur"
    capabilities = {"radio", "clients", "locate", "aps"}
    Params = WlcParams
    Secret = WlcSecret

    async def open(self) -> None:
        base = self.params.url or f"https://{self.equip.ip}"
        self.http = httpx.AsyncClient(base_url=base.rstrip("/") + "/api/v1", verify=self.params.verifier_tls,
                                      timeout=self.params.timeout_s,
                                      headers={"Authorization": f"Bearer {self.secret.jeton}"})

    async def close(self) -> None:
        await self.http.aclose()

    async def _req(self, method: str, url: str, **kw):
        try:
            r = await self.http.request(method, url, **kw)
        except (httpx.ConnectError, httpx.TimeoutException) as e:
            raise Unreachable(f"contrôleur injoignable : {e}") from e
        if r.status_code in (502, 503, 504):
            raise Unreachable(f"contrôleur indisponible ({r.status_code})")
        if r.status_code == 401:
            raise DriverError("jeton d'API refusé")
        if r.status_code == 404:
            raise DriverError("borne inconnue du contrôleur")
        if r.status_code >= 400:
            raise DriverError(f"erreur API {r.status_code}")
        return r.json()

    @staticmethod
    def _ap(d: dict) -> ApInfo:
        return ApInfo(ref=d["id"], nom=d["name"], en_ligne=d["state"] == "online", radio=d["radio"],
                      clients=d["clients"])

    async def list_aps(self) -> list[ApInfo]:
        return [self._ap(d) for d in await self._req("GET", "/aps")]

    async def ap_status(self, ap: str) -> ApInfo:
        return self._ap(await self._req("GET", f"/aps/{ap}"))

    async def set_radio(self, ap: str, on: bool) -> None:
        await self._req("POST", f"/aps/{ap}/radio", json={"enabled": on})

    async def locate(self, ap: str, seconds: int = 30) -> None:
        await self._req("POST", f"/aps/{ap}/locate", json={"seconds": seconds})
