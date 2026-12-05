"""Connexion, double authentification, OIDC, déconnexion, compte personnel."""
from __future__ import annotations

import datetime as dt
import uuid

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select

from ... import db as dbm
from ...auth import base as ab
from ...auth import oidc as oidcm
from ...auth.login import LoginError, connexion_mot_de_passe, marquer_connexion, totp_exige, upsert
from ...config import settings
from ...models import AuthProvider, Journal, PlatformUser, Tenant, Utilisateur, WebSession
from ...secrets import SecretError, vault
from ...services import admin as svc
from ...services import schemas as sc
from ...services.ctx import ServiceError
from ..common import (
    CtxDep, check_csrf, flash, form_dict, redirect, render, save_session, slug_depuis_hote, web_session,
)
from ..ratelimit import ECHECS_CONNEXION

router = APIRouter()
PLATEFORME = "__plateforme__"


def _cookie(resp, tok: str) -> None:
    resp.set_cookie(ab.COOKIE, tok, httponly=True, secure=settings().qh_cookie_secure, samesite="lax",
                    max_age=12 * 3600, path="/")


async def _tenants() -> list[Tenant]:
    async with dbm.session() as s:
        return list((await s.scalars(select(Tenant).where(Tenant.actif.is_(True)).order_by(Tenant.nom))).all())


async def _providers_oidc(t: Tenant) -> list[AuthProvider]:
    async with dbm.session(t.id) as s:
        return list((await s.scalars(select(AuthProvider).where(AuthProvider.type == "oidc",
                                                                AuthProvider.actif.is_(True))
                                     .order_by(AuthProvider.ordre))).all())


@router.get("/connexion")
async def page_connexion(request: Request, t: str | None = None, erreur: str | None = None):
    slug = slug_depuis_hote(request) or t
    tenant = None
    tenants = await _tenants()
    if slug and slug != PLATEFORME:
        tenant = next((x for x in tenants if x.slug == slug), None)
    oidc = await _providers_oidc(tenant) if tenant else []
    ws = await web_session(request)
    if ws is None:
        async with dbm.session() as s:
            tok, ws = await ab.creer_session(s, etape="anonyme")
        request.state.ws = ws
        resp = await render(request, "auth/connexion.html", tenants=tenants, choisi=tenant, slug=slug,
                            oidc=oidc, erreur=erreur, sous_domaine=bool(slug_depuis_hote(request)))
        _cookie(resp, tok)
        return resp
    return await render(request, "auth/connexion.html", tenants=tenants, choisi=tenant, slug=slug, oidc=oidc,
                        erreur=erreur, sous_domaine=bool(slug_depuis_hote(request)))


async def _ouvrir_session(request: Request, **kw) -> RedirectResponse:
    """Remplace la session anonyme par une session authentifiée (anti-fixation)."""
    old = request.cookies.get(ab.COOKIE)
    async with dbm.session() as s:
        await ab.detruire_session(s, old)
        tok, ws = await ab.creer_session(s, **kw)
    dest = "/plateforme" if kw.get("platform_user_id") else "/"
    if kw.get("etape") == "totp":
        dest = "/connexion/totp"
    elif kw.get("etape") == "totp_setup":
        dest = "/connexion/totp/activer"
    resp = RedirectResponse(dest, status_code=303)
    _cookie(resp, tok)
    return resp


@router.post("/connexion")
async def post_connexion(request: Request):
    ws = await web_session(request)
    form = await request.form()
    if ws is None:
        return RedirectResponse("/connexion", status_code=303)
    check_csrf(request, ws, form.get("csrf"))
    slug = slug_depuis_hote(request) or str(form.get("tenant", ""))
    login, pw = str(form.get("login", "")).strip(), str(form.get("mot_de_passe", ""))
    ip = request.client.host if request.client else ""
    cle = f"{ip}|{slug}|{login.lower()}"
    if ECHECS_CONNEXION.depasse(cle) or ECHECS_CONNEXION.depasse(ip + "|*"):
        return await render(request, "auth/connexion.html", tenants=await _tenants(), choisi=None, slug=slug,
                            oidc=[], erreur="trop de tentatives : patientez quelques minutes", status=429)
    if slug == PLATEFORME:
        async with dbm.session() as s:
            pu = await s.scalar(select(PlatformUser).where(PlatformUser.login == login.lower()))
            ok = pu is not None and pu.actif and ab.verify_password(pu.password_hash, pw)
            if ok:
                pu.last_login = dt.datetime.now(dt.UTC)
                await s.commit()
        if not ok:
            ECHECS_CONNEXION.ajouter(cle)
            ECHECS_CONNEXION.ajouter(ip + "|*")
            return RedirectResponse(f"/connexion?t={PLATEFORME}&erreur=identifiant+ou+mot+de+passe+incorrect", 303)
        ECHECS_CONNEXION.reset(cle)
        etape = "totp" if pu.totp_actif else "totp_setup"   # obligatoire pour les admins plateforme
        return await _ouvrir_session(request, platform_user_id=pu.id, etape=etape)
    tenant = next((x for x in await _tenants() if x.slug == slug), None)
    if tenant is None:
        return RedirectResponse("/connexion?erreur=choisissez+votre+collectivit%C3%A9", 303)
    async with dbm.session(tenant.id) as s:
        try:
            u = await connexion_mot_de_passe(s, tenant, login, pw)
        except LoginError as e:
            await s.rollback()
            ECHECS_CONNEXION.ajouter(cle)
            ECHECS_CONNEXION.ajouter(ip + "|*")
            s.add(Journal(tenant_id=tenant.id, categorie="auth", action="echec_connexion", origine="auth",
                          acteur=login[:100], details={"ip": ip}))
            await s.commit()
            from urllib.parse import quote
            return RedirectResponse(f"/connexion?t={tenant.slug}&erreur={quote(str(e))}", 303)
        await s.refresh(u, ["provider"])
        ECHECS_CONNEXION.reset(cle)
        etape = "totp" if u.totp_actif else ("totp_setup" if totp_exige(tenant, u) else "ok")
        if etape == "ok":
            marquer_connexion(s, tenant, u, u.provider.type, ip)
        await s.commit()
        uid = u.id
    return await _ouvrir_session(request, tenant_id=tenant.id, utilisateur_id=uid, etape=etape)


async def _sujet(ws: WebSession):
    """Renvoie (session db, objet utilisateur ou admin plateforme, tenant)."""
    if ws.platform_user_id:
        s = dbm.session()
        return s, PlatformUser, ws.platform_user_id, None
    async with dbm.session() as s0:
        t = await s0.get(Tenant, ws.tenant_id)
    return dbm.session(ws.tenant_id), Utilisateur, ws.utilisateur_id, t


@router.get("/connexion/totp")
async def page_totp(request: Request):
    ws = await web_session(request)
    if ws is None or ws.etape != "totp":
        return RedirectResponse("/connexion", 303)
    return await render(request, "auth/totp.html", mode="verifier")


@router.post("/connexion/totp")
async def post_totp(request: Request):
    ws = await web_session(request)
    form = await request.form()
    if ws is None or ws.etape != "totp":
        return RedirectResponse("/connexion", 303)
    check_csrf(request, ws, form.get("csrf"))
    ip = request.client.host if request.client else ""
    cle = f"totp|{ws.id_hash}"
    if ECHECS_CONNEXION.depasse(cle):
        return await render(request, "auth/totp.html", mode="verifier", erreur="trop d'essais : reconnectez-vous",
                            status=429)
    cm, model, uid, tenant = await _sujet(ws)
    async with cm as s:
        u = await s.get(model, uid)
        try:
            secret = await ab.dechiffrer_totp(u.totp_secret_enc)
        except SecretError:
            return await render(request, "auth/totp.html", mode="verifier", erreur="coffre de secrets indisponible")
        if not ab.verifier_totp(secret, str(form.get("code", ""))):
            ECHECS_CONNEXION.ajouter(cle)
            return await render(request, "auth/totp.html", mode="verifier", erreur="code incorrect")
        if tenant is not None:
            await s.refresh(u, ["provider"])
            marquer_connexion(s, tenant, u, f"{u.provider.type}+totp", ip)
        await s.commit()
    kw = dict(etape="ok", tenant_id=ws.tenant_id, utilisateur_id=ws.utilisateur_id,
              platform_user_id=ws.platform_user_id)
    return await _ouvrir_session(request, **kw)


@router.get("/connexion/totp/activer")
async def page_totp_activer(request: Request):
    ws = await web_session(request)
    if ws is None or ws.etape not in ("totp_setup", "ok"):
        return RedirectResponse("/connexion", 303)
    data = ws.data or {}
    if not data.get("totp_tmp"):
        secret = ab.nouveau_totp()
        data = {**data, "totp_tmp": await ab.chiffrer_totp(secret)}
        ws.data = data
        await save_session(ws)
    else:
        secret = await ab.dechiffrer_totp(data["totp_tmp"])
    cm, model, uid, tenant = await _sujet(ws)
    async with cm as s:
        u = await s.get(model, uid)
        login = u.login
    emetteur = f"QuietHive {tenant.nom}" if tenant else "QuietHive plateforme"
    uri = ab.totp_uri(secret, login, emetteur)
    return await render(request, "auth/totp.html", mode="activer", qr=ab.qr_svg(uri), secret=secret,
                        obligatoire=ws.etape == "totp_setup")


@router.post("/connexion/totp/activer")
async def post_totp_activer(request: Request):
    ws = await web_session(request)
    form = await request.form()
    if ws is None or ws.etape not in ("totp_setup", "ok") or not (ws.data or {}).get("totp_tmp"):
        return RedirectResponse("/connexion", 303)
    check_csrf(request, ws, form.get("csrf"))
    secret = await ab.dechiffrer_totp(ws.data["totp_tmp"])
    if not ab.verifier_totp(secret, str(form.get("code", ""))):
        return RedirectResponse("/connexion/totp/activer?erreur=1", 303)
    cm, model, uid, tenant = await _sujet(ws)
    async with cm as s:
        u = await s.get(model, uid)
        u.totp_secret_enc, u.totp_actif = ws.data["totp_tmp"], True
        if tenant is not None:
            s.add(Journal(tenant_id=tenant.id, categorie="auth", action="totp_active", origine="auth",
                          acteur=u.login, utilisateur_id=u.id))
            if ws.etape == "totp_setup":
                await s.refresh(u, ["provider"])
                marquer_connexion(s, tenant, u, f"{u.provider.type}+totp", request.client.host if request.client else "")
        await s.commit()
    if ws.etape == "ok":
        ws.data = {k: v for k, v in ws.data.items() if k != "totp_tmp"}
        await save_session(ws)
        await flash(request, "Double authentification activée.")
        return RedirectResponse("/compte", 303)
    return await _ouvrir_session(request, etape="ok", tenant_id=ws.tenant_id, utilisateur_id=ws.utilisateur_id,
                                 platform_user_id=ws.platform_user_id)


@router.post("/deconnexion")
async def deconnexion(request: Request):
    async with dbm.session() as s:
        await ab.detruire_session(s, request.cookies.get(ab.COOKIE))
    resp = RedirectResponse("/connexion", 303)
    resp.delete_cookie(ab.COOKIE, path="/")
    return resp


# ---------------------------------------------------------------------------
# OIDC
# ---------------------------------------------------------------------------
def _redirect_uri(request: Request) -> str:
    return settings().qh_public_url.rstrip("/") + "/connexion/oidc/retour"


@router.get("/connexion/oidc/{slug}/{provider}")
async def oidc_depart(request: Request, slug: str, provider: str):
    tenant = next((x for x in await _tenants() if x.slug == slug), None)
    if tenant is None:
        return RedirectResponse("/connexion", 303)
    async with dbm.session(tenant.id) as s:
        p = await s.scalar(select(AuthProvider).where(AuthProvider.slug == provider, AuthProvider.type == "oidc",
                                                      AuthProvider.actif.is_(True)))
    if p is None:
        return RedirectResponse(f"/connexion?t={slug}", 303)
    try:
        cfg = oidcm.OidcConfig(**p.config)
        secret = (await vault().read(p.secret_ref)).get("client_secret", "") if p.secret_ref else ""
        url, pending = await oidcm.url_autorisation(cfg, secret, _redirect_uri(request))
    except (oidcm.OidcError, SecretError, Exception) as e:
        from urllib.parse import quote
        return RedirectResponse(f"/connexion?t={slug}&erreur={quote('fournisseur indisponible : ' + str(e)[:120])}", 303)
    async with dbm.session() as s:
        tok, ws = await ab.creer_session(s, etape="oidc", data={"oidc": {**pending, "tenant": str(tenant.id),
                                                                         "provider": str(p.id)}})
    resp = RedirectResponse(url, status_code=303)
    _cookie(resp, tok)
    return resp


@router.get("/connexion/oidc/retour")
async def oidc_retour(request: Request, code: str = "", state: str = "", error: str = ""):
    from urllib.parse import quote
    ws = await web_session(request)
    if ws is None or ws.etape != "oidc":
        return RedirectResponse("/connexion?erreur=session+expir%C3%A9e", 303)
    pending = (ws.data or {}).get("oidc", {})
    tenant_id = uuid.UUID(pending["tenant"])
    async with dbm.session() as s0:
        tenant = await s0.get(Tenant, tenant_id)
    if error or not code or state != pending.get("state"):
        return RedirectResponse(f"/connexion?t={tenant.slug}&erreur={quote('connexion refusée par le fournisseur')}", 303)
    async with dbm.session(tenant_id) as s:
        p = await s.get(AuthProvider, uuid.UUID(pending["provider"]))
        try:
            cfg = oidcm.OidcConfig(**p.config)
            secret = (await vault().read(p.secret_ref)).get("client_secret", "") if p.secret_ref else ""
            claims = await oidcm.echanger_code(cfg, secret, _redirect_uri(request), code, pending)
            u = await upsert(s, tenant, p, oidcm.identite(cfg, claims))
            if not u.actif:
                raise LoginError("compte désactivé")
        except (oidcm.OidcError, LoginError, SecretError) as e:
            await s.rollback()
            return RedirectResponse(f"/connexion?t={tenant.slug}&erreur={quote(str(e)[:200])}", 303)
        await s.refresh(u, ["provider"])
        marquer_connexion(s, tenant, u, "oidc", request.client.host if request.client else "")
        await s.commit()
        uid = u.id
    return await _ouvrir_session(request, tenant_id=tenant_id, utilisateur_id=uid, etape="ok")


# ---------------------------------------------------------------------------
# Compte personnel
# ---------------------------------------------------------------------------
@router.get("/compte")
async def compte(request: Request, ctx=CtxDep):
    jetons = [j for j in await svc.jetons(ctx) if ctx.user and j.utilisateur_id == ctx.user.id]
    return await render(request, "compte.html", jetons=jetons, nouveau=None)


@router.post("/compte/mot-de-passe")
async def compte_mdp(request: Request, ctx=CtxDep):
    f = await form_dict(request)
    u = ctx.user
    if u is None or u.provider.type != "local":
        await flash(request, "Votre mot de passe est géré par votre annuaire.", "err")
        return redirect("/compte", request)
    if not ab.verify_password(u.password_hash, f.get("actuel", "")):
        await flash(request, "Mot de passe actuel incorrect.", "err")
        return redirect("/compte", request)
    if f.get("nouveau") != f.get("confirmation"):
        await flash(request, "Les deux saisies diffèrent.", "err")
        return redirect("/compte", request)
    if (err := ab.politique_mot_de_passe(f.get("nouveau", ""))):
        await flash(request, f"Mot de passe refusé : {err}.", "err")
        return redirect("/compte", request)
    u.password_hash = ab.hash_password(f["nouveau"])
    ctx.journal("auth", "mot_de_passe_change")
    await ctx.db.commit()
    await flash(request, "Mot de passe modifié.")
    return redirect("/compte", request)


@router.post("/compte/totp/desactiver")
async def compte_totp_off(request: Request, ctx=CtxDep):
    if ctx.user and totp_exige(ctx.tenant, ctx.user):
        await flash(request, "La double authentification est obligatoire pour votre rôle.", "err")
        return redirect("/compte", request)
    ctx.user.totp_actif, ctx.user.totp_secret_enc = False, None
    ctx.journal("auth", "totp_desactive")
    await ctx.db.commit()
    await flash(request, "Double authentification désactivée.")
    return redirect("/compte", request)


@router.post("/compte/jetons")
async def compte_jeton(request: Request, ctx=CtxDep):
    f = await form_dict(request)
    portees = f.get("portees", [])
    portees = [portees] if isinstance(portees, str) else portees
    try:
        _, full = await svc.creer_jeton(ctx, sc.JetonIn(nom=f.get("nom", ""), portees=portees,
                                                        expire_le=f.get("expire_le") or None))
    except (ServiceError, ValueError) as e:
        await flash(request, f"Jeton non créé : {getattr(e, 'message', e)}", "err")
        return redirect("/compte", request)
    jetons = [j for j in await svc.jetons(ctx) if j.utilisateur_id == ctx.user.id]
    return await render(request, "compte.html", jetons=jetons, nouveau=full)


@router.post("/compte/jetons/{jid}/revoquer")
async def compte_jeton_revoquer(request: Request, jid: uuid.UUID, ctx=CtxDep):
    await svc.revoquer_jeton(ctx, jid)
    await flash(request, "Jeton révoqué.")
    return redirect("/compte", request)
