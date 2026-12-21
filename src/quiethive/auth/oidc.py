"""Fournisseur OIDC (Authlib) : authorization code + PKCE ; jetons client credentials pour l'API."""
from __future__ import annotations

import secrets as pysecrets
import time
from typing import Any

import httpx
from authlib.integrations.httpx_client import AsyncOAuth2Client
from authlib.jose import JsonWebKey, jwt
from authlib.jose.errors import JoseError
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .. import reseau

# Caches par configuration, et non par émetteur seul : deux collectivités peuvent déclarer le même émetteur, et
# l'une ne doit jamais recevoir le document ou les clés lus à l'adresse interne choisie par l'autre.
_Cle = tuple[str, str, bool]
_discovery: dict[_Cle, tuple[float, dict]] = {}
_jwks: dict[_Cle, tuple[float, Any]] = {}


class OidcConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    issuer: str = Field(description="URL de l'émetteur, ex. https://keycloak.exemple.fr/realms/ecoles")
    client_id: str
    scopes: str = "openid profile email"
    claim_role: str = Field("roles", description="Claim (chemin pointé) qui porte les rôles ou groupes, ex. realm_access.roles")
    claim_login: str = "preferred_username"
    claim_nom: str = "name"
    claim_email: str = "email"
    api_client_credentials: bool = Field(False, description="Accepter les jetons client credentials sur l'API")
    api_audience: str = Field("", description="Audience attendue des jetons d'API (vide = client_id)")
    verifier_tls: bool = True
    url_interne: str = Field("", description="URL d'accès serveur à serveur si différente (ex. réseau Docker)")

    @field_validator("issuer")
    @classmethod
    def _issuer(cls, v: str) -> str:
        return reseau.verifier_url(v)

    @field_validator("url_interne")
    @classmethod
    def _interne(cls, v: str) -> str:
        return reseau.verifier_url(v) if v.strip() else ""


class OidcError(Exception):
    pass


def _cle(cfg: OidcConfig) -> _Cle:
    return cfg.issuer, cfg.url_interne, cfg.verifier_tls


def _rewrite(cfg: OidcConfig, url: str) -> str:
    """Remplace l'origine publique de l'émetteur par l'URL interne (appels serveur à serveur)."""
    if not cfg.url_interne:
        return url
    from urllib.parse import urlsplit
    o = urlsplit(cfg.issuer)
    origin = f"{o.scheme}://{o.netloc}"
    return cfg.url_interne.rstrip("/") + url[len(origin):] if url.startswith(origin) else url


async def _get(cfg: OidcConfig, url: str) -> httpx.Response:
    """GET vers le fournisseur, après contrôle de la destination (pas de service interne ni d'adresse locale)."""
    u = httpx.URL(url)
    try:
        await reseau.verifier_resolution(u.host, u.port or (443 if u.scheme == "https" else 80))
    except reseau.DestinationInterdite as e:
        raise OidcError(str(e)) from e
    async with httpx.AsyncClient(verify=cfg.verifier_tls, timeout=10, follow_redirects=False) as c:
        return await c.get(url)


async def discovery(cfg: OidcConfig) -> dict:
    hit = _discovery.get(_cle(cfg))
    if hit and time.time() - hit[0] < 3600:
        return hit[1]
    url = _rewrite(cfg, cfg.issuer.rstrip("/") + "/.well-known/openid-configuration")
    r = await _get(cfg, url)
    if r.status_code != 200:
        raise OidcError(f"découverte OIDC impossible ({r.status_code})")
    try:
        d = r.json()
        for k in ("issuer", "authorization_endpoint", "token_endpoint", "jwks_uri"):
            if not isinstance(d.get(k), str):
                raise KeyError(k)
    except (ValueError, KeyError) as e:
        raise OidcError(f"document de découverte OIDC invalide ({e})") from e
    _discovery[_cle(cfg)] = (time.time(), d)
    return d


async def jwks(cfg: OidcConfig, force: bool = False):
    hit = _jwks.get(_cle(cfg))
    if hit and not force and time.time() - hit[0] < 3600:
        return hit[1]
    d = await discovery(cfg)
    r = await _get(cfg, _rewrite(cfg, d["jwks_uri"]))
    try:
        keys = JsonWebKey.import_key_set(r.json())
    except (ValueError, JoseError) as e:
        raise OidcError(f"clés du fournisseur illisibles ({e})") from e
    _jwks[_cle(cfg)] = (time.time(), keys)
    return keys


async def url_autorisation(cfg: OidcConfig, client_secret: str, redirect_uri: str) -> tuple[str, dict]:
    d = await discovery(cfg)
    verifier = pysecrets.token_urlsafe(48)
    state = pysecrets.token_urlsafe(24)
    nonce = pysecrets.token_urlsafe(24)
    client = AsyncOAuth2Client(cfg.client_id, client_secret, scope=cfg.scopes, redirect_uri=redirect_uri,
                               code_challenge_method="S256")
    url, _ = client.create_authorization_url(d["authorization_endpoint"], state=state, nonce=nonce,
                                             code_verifier=verifier)
    return url, {"state": state, "nonce": nonce, "verifier": verifier}


def _claim(claims: dict, path: str) -> Any:
    cur: Any = claims
    for p in path.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(p)
    return cur


async def _decode(cfg: OidcConfig, token: str, claims_options: dict) -> dict:
    for force in (False, True):
        keys = await jwks(cfg, force=force)
        try:
            claims = jwt.decode(token, keys, claims_options=claims_options)
            claims.validate(leeway=60)
            return dict(claims)
        except JoseError as e:
            if force:
                raise OidcError(f"jeton invalide : {e}") from e
    raise OidcError("jeton invalide")


async def echanger_code(cfg: OidcConfig, client_secret: str, redirect_uri: str, code: str, pending: dict) -> dict:
    d = await discovery(cfg)
    jeton_url = _rewrite(cfg, d["token_endpoint"])
    u = httpx.URL(jeton_url)
    try:
        await reseau.verifier_resolution(u.host, u.port or (443 if u.scheme == "https" else 80))
    except reseau.DestinationInterdite as e:
        raise OidcError(str(e)) from e
    client = AsyncOAuth2Client(cfg.client_id, client_secret, redirect_uri=redirect_uri,
                               verify=cfg.verifier_tls, timeout=10)
    try:
        tok = await client.fetch_token(jeton_url, code=code,
                                       code_verifier=pending["verifier"], grant_type="authorization_code")
    except Exception as e:
        raise OidcError(f"échange du code refusé : {e}") from e
    claims = await _decode(cfg, tok["id_token"], {
        "iss": {"essential": True, "value": d["issuer"]},
        "aud": {"essential": True, "value": cfg.client_id},
        "nonce": {"essential": True, "value": pending["nonce"]},
    })
    # les rôles peuvent n'être que dans l'access token (Keycloak) : on fusionne si possible
    try:
        at = await _decode(cfg, tok["access_token"], {"iss": {"essential": True, "value": d["issuer"]}})
        for k, v in at.items():
            claims.setdefault(k, v)
    except OidcError:
        pass
    return claims


def identite(cfg: OidcConfig, claims: dict) -> dict:
    roles = _claim(claims, cfg.claim_role)
    if isinstance(roles, str):
        roles = [roles]
    return {"external_id": str(claims["sub"]), "login": str(_claim(claims, cfg.claim_login) or claims["sub"]),
            "nom": str(_claim(claims, cfg.claim_nom) or ""), "email": str(_claim(claims, cfg.claim_email) or ""),
            "groupes": [str(r) for r in (roles or [])]}


async def valider_jeton_api(cfg: OidcConfig, token: str) -> dict:
    d = await discovery(cfg)
    aud = cfg.api_audience or cfg.client_id
    claims = await _decode(cfg, token, {"iss": {"essential": True, "value": d["issuer"]}})
    auds = claims.get("aud")
    auds = auds if isinstance(auds, list) else [auds]
    if aud not in auds and claims.get("azp") != aud:
        raise OidcError("audience du jeton inattendue")
    return claims


async def tester(cfg: OidcConfig) -> str:
    d = await discovery(cfg)
    return f"découverte réussie : {d.get('issuer')}"
