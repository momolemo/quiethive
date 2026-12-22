"""Connexion, double authentification, OIDC, déconnexion, compte personnel."""
from __future__ import annotations

import datetime as dt
import hmac
import logging
import uuid
from urllib.parse import urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select

from ... import db as dbm
from ...auth import base as ab
from ...auth import confirmation
from ...auth import oidc as oidcm
from ...auth.login import LoginError, RoleRetire, connexion_mot_de_passe, marquer_connexion, totp_exige, upsert
from ...config import settings
from ...models import AuthProvider, Journal, PlatformUser, Tenant, Utilisateur, WebSession
from ...secrets import SecretError, vault
from ...services import admin as svc
from ...services import schemas as sc
from ...services.ctx import ServiceError
from ..common import (
    CtxDep, check_csrf, echec, en_modale, flash, secret_modale, form_dict, redirect, render, save_session, web_session,
)
from ..site import site, url_tenant
from ..ratelimit import ECHECS_ADRESSE, ECHECS_CONNEXION, ECHECS_TOTP

router = APIRouter()
log = logging.getLogger("quiethive.web.auth")

# Messages d'erreur de la page de connexion : l'adresse ne porte qu'un code, jamais un texte libre
# (sinon un lien piégé ferait afficher n'importe quel message sur la vraie page).
ERREURS = {
    "identifiants": "Identifiant ou mot de passe incorrect.",
    "session": "Session expirée : reconnectez-vous.",
    "fournisseur": "Connexion refusée par le fournisseur d'identité.",
    "indisponible": "Fournisseur d'identité indisponible : réessayez plus tard.",
    "annuaire": "Votre annuaire ne reconnaît plus votre compte. S'il s'agit d'une erreur, contactez votre administrateur.",
    "confirmation": "Reconnectez-vous pour confirmer que votre compte est toujours actif.",
}


def _cookie(resp, tok: str, max_age: int = 12 * 3600) -> None:
    resp.set_cookie(ab.COOKIE, tok, httponly=True, secure=settings().qh_cookie_secure, samesite="lax",
                    max_age=max_age, path="/")


def suite_sure(suite: str | None) -> str | None:
    """Page où revenir après la connexion (affiche QR, lien d'une alerte) : une page de l'application seulement."""
    if not suite or len(suite) > 300 or not suite.startswith("/") or suite.startswith("//"):
        return None
    if any(c in suite for c in "\\\r\n\t") or suite.startswith(("/connexion", "/deconnexion", "/_tls", "/api/")):
        return None
    u = urlsplit(suite)
    return suite if not (u.scheme or u.netloc) else None


async def _role_retire(s, tenant: Tenant, e: LoginError) -> None:
    """L'annuaire vient de répondre que la personne n'a plus de rôle : ses autres accès se ferment aussi."""
    if isinstance(e, RoleRetire) and (u := await s.get(Utilisateur, e.utilisateur_id)) is not None:
        await s.refresh(u, ["provider"])
        await confirmation.refuser(s, tenant, u, "aucun groupe de l'annuaire ne lui donne de rôle")


async def _providers_oidc(t: Tenant) -> list[AuthProvider]:
    async with dbm.session(t.id) as s:
        return list((await s.scalars(select(AuthProvider).where(AuthProvider.type == "oidc",
                                                                AuthProvider.actif.is_(True))
                                     .order_by(AuthProvider.ordre))).all())


async def _page_connexion(request: Request, erreur: str | None = None, status: int = 200, suite: str | None = None):
    st = site(request)
    oidc = await _providers_oidc(st.tenant) if st.tenant else []
    ws = await web_session(request)
    tok = None
    if ws is None:
        async with dbm.session() as s:
            tok, ws = await ab.creer_session(s, etape="anonyme")
        request.state.ws = ws
    if suite and ws.etape == "anonyme":
        ws.data = {**(ws.data or {}), "parcours": {**(ws.data or {}).get("parcours", {}), "suite": suite}}
        await save_session(ws)
    jours = st.tenant.session_appareil_j if st.tenant and st.kind != "plateforme" else 0
    resp = await render(request, "auth/connexion.html", status=status, oidc=oidc, erreur=erreur,
                        plateforme=st.kind == "plateforme", collectivite=st.tenant, souvenir_jours=jours)
    if tok:
        _cookie(resp, tok)
    return resp


@router.get("/connexion")
async def page_connexion(request: Request, erreur: str | None = None, suite: str | None = None):
    message = ERREURS.get(erreur or "")
    suite = suite_sure(suite)
    if suite and (ws0 := await web_session(request)) is not None and ws0.etape == "ok":
        return RedirectResponse(suite, 303)          # déjà connecté : directement à la page demandée
    ws = await web_session(request)
    if ws is not None and (ws.data or {}).get("erreur"):
        # message précis (compte désactivé, aucun rôle…) laissé par la tentative précédente, affiché une fois
        message = ws.data["erreur"]
        ws.data = {k: v for k, v in ws.data.items() if k != "erreur"}
        await save_session(ws)
    return await _page_connexion(request, message, suite=suite)


async def _retour_erreur(request: Request, code: str, message: str | None = None) -> RedirectResponse:
    """Retour à la page de connexion : un code dans l'adresse, ou un message gardé dans la session anonyme."""
    if message:
        ancienne = await web_session(request)
        parcours = {"suite": ((ancienne.data or {}).get("parcours") or {}).get("suite")} if ancienne else {}
        async with dbm.session() as s:
            await ab.detruire_session(s, request.cookies.get(ab.COOKIE))
            tok, _ = await ab.creer_session(s, etape="anonyme", data={"erreur": message[:300], "parcours": parcours})
        resp = RedirectResponse("/connexion", 303)
        _cookie(resp, tok)
        return resp
    return RedirectResponse(f"/connexion?erreur={code}", 303)


async def _ouvrir_session(request: Request, parcours: dict | None = None, **kw) -> RedirectResponse:
    """Remplace la session précédente par la suivante (anti-fixation), en gardant le parcours de connexion :
    page où revenir (affiche QR…) et « rester connecté sur cet appareil »."""
    old = request.cookies.get(ab.COOKIE)
    if parcours is None:
        ancienne = await web_session(request)
        parcours = (ancienne.data or {}).get("parcours", {}) if ancienne else {}
    max_age = 12 * 3600
    if kw.get("etape") != "ok":
        kw["data"] = {**kw.get("data", {}), "parcours": parcours}
    elif parcours.get("souvenir") and kw.get("tenant_id") and not kw.get("platform_user_id"):
        async with dbm.session() as s:
            t = await s.get(Tenant, kw["tenant_id"])
        if t is not None and t.session_appareil_j > 0:
            kw["expire_at"] = dt.datetime.now(dt.UTC) + dt.timedelta(days=t.session_appareil_j)
            max_age = t.session_appareil_j * 86400
    async with dbm.session() as s:
        await ab.detruire_session(s, old)
        tok, ws = await ab.creer_session(s, **kw)
    dest = "/plateforme" if kw.get("platform_user_id") else (suite_sure(parcours.get("suite")) or "/")
    if kw.get("etape") == "totp":
        dest = "/connexion/totp"
    elif kw.get("etape") == "totp_setup":
        dest = "/connexion/totp/activer"
    resp = RedirectResponse(dest, status_code=303)
    _cookie(resp, tok, max_age)
    return resp


@router.post("/connexion")
async def post_connexion(request: Request):
    ws = await web_session(request)
    form = await request.form()
    if ws is None:
        return RedirectResponse("/connexion", status_code=303)
    check_csrf(request, ws, form.get("csrf"))
    st = site(request)
    slug = st.slug or "plateforme"
    login, pw = str(form.get("login", "")).strip(), str(form.get("mot_de_passe", ""))
    ip = request.client.host if request.client else ""
    cle = f"{ip}|{slug}|{login.lower()}"
    if ECHECS_CONNEXION.depasse(cle) or ECHECS_ADRESSE.depasse(ip):
        return await _page_connexion(request, "trop de tentatives : patientez quelques minutes", 429)
    if st.kind == "plateforme":
        async with dbm.session() as s:
            pu = await s.scalar(select(PlatformUser).where(PlatformUser.login == login.lower()))
            ok = pu is not None and pu.actif and ab.verify_password(pu.password_hash, pw)
            if ok:
                pu.last_login = dt.datetime.now(dt.UTC)
                await s.commit()
        if not ok:
            ECHECS_CONNEXION.ajouter(cle)
            ECHECS_ADRESSE.ajouter(ip)
            return await _retour_erreur(request, "identifiants")
        ECHECS_CONNEXION.reset(cle)
        etape = "totp" if pu.totp_actif else "totp_setup"   # obligatoire pour les admins plateforme
        return await _ouvrir_session(request, platform_user_id=pu.id, etape=etape)
    tenant = st.tenant
    if tenant is None:
        return RedirectResponse("/", 303)
    async with dbm.session(tenant.id) as s:
        try:
            u = await connexion_mot_de_passe(s, tenant, login, pw)
        except LoginError as e:
            await s.rollback()
            ECHECS_CONNEXION.ajouter(cle)
            ECHECS_ADRESSE.ajouter(ip)
            s.add(Journal(tenant_id=tenant.id, categorie="auth", action="echec_connexion", origine="auth",
                          acteur=login[:100], details={"ip": ip}))
            await s.commit()
            await _role_retire(s, tenant, e)
            return await _retour_erreur(request, "identifiants", str(e))
        await s.refresh(u, ["provider"])
        ECHECS_CONNEXION.reset(cle)
        etape = "totp" if u.totp_actif else ("totp_setup" if totp_exige(tenant, u) else "ok")
        if etape == "ok":
            marquer_connexion(s, tenant, u, u.provider.type, ip)
        await s.commit()
        uid = u.id
    parcours = {**(ws.data or {}).get("parcours", {}), "souvenir": form.get("souvenir") == "1"}
    return await _ouvrir_session(request, parcours, tenant_id=tenant.id, utilisateur_id=uid, etape=etape)


def _sujet_totp(ws: WebSession) -> str:
    """Clé du compte pour la limite d'essais et l'anti-rejeu des codes."""
    return f"totp|p:{ws.platform_user_id}" if ws.platform_user_id else f"totp|u:{ws.utilisateur_id}"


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
    cle = _sujet_totp(ws)
    if ECHECS_TOTP.depasse(cle):
        return await render(request, "auth/totp.html", mode="verifier",
                            erreur="trop de codes incorrects : réessayez dans un quart d'heure", status=429)
    cm, model, uid, tenant = await _sujet(ws)
    async with cm as s:
        u = await s.get(model, uid)
        try:
            secret = await ab.dechiffrer_totp(u.totp_secret_enc)
        except SecretError:
            return await render(request, "auth/totp.html", mode="verifier", erreur="coffre de secrets indisponible")
        if not ab.verifier_totp(secret, str(form.get("code", "")), cle):
            ECHECS_TOTP.ajouter(cle)
            return await render(request, "auth/totp.html", mode="verifier", erreur="code incorrect")
        ECHECS_TOTP.reset(cle)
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
    if ws.etape == "ok" and await _totp_deja_actif(ws):
        return RedirectResponse("/compte", 303)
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


async def _totp_deja_actif(ws: WebSession) -> bool:
    """Une double authentification active ne se remplace pas depuis une session : la désactiver d'abord (code exigé)."""
    cm, model, uid, _ = await _sujet(ws)
    async with cm as s:
        u = await s.get(model, uid)
        return bool(u and u.totp_actif)


@router.post("/connexion/totp/activer")
async def post_totp_activer(request: Request):
    ws = await web_session(request)
    form = await request.form()
    if ws is None or ws.etape not in ("totp_setup", "ok") or not (ws.data or {}).get("totp_tmp"):
        return RedirectResponse("/connexion", 303)
    check_csrf(request, ws, form.get("csrf"))
    if ws.etape == "ok" and await _totp_deja_actif(ws):
        return RedirectResponse("/compte", 303)
    cle = _sujet_totp(ws)
    if ECHECS_TOTP.depasse(cle):
        return RedirectResponse("/connexion/totp/activer?erreur=1", 303)
    secret = await ab.dechiffrer_totp(ws.data["totp_tmp"])
    if not ab.verifier_totp(secret, str(form.get("code", "")), cle):
        ECHECS_TOTP.ajouter(cle)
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
def _redirect_uri(tenant: Tenant) -> str:
    return url_tenant(tenant.slug) + "/connexion/oidc/retour"


# Déclarée avant /connexion/oidc/{provider}, qui sinon la capterait.
@router.get("/connexion/oidc/retour")
async def oidc_retour(request: Request, code: str = "", state: str = "", error: str = ""):
    ws = await web_session(request)
    if ws is None or ws.etape != "oidc":
        return await _retour_erreur(request, "session")
    pending = (ws.data or {}).get("oidc", {})
    tenant = site(request).tenant
    if tenant is None or pending.get("tenant") != str(tenant.id):
        return await _retour_erreur(request, "session")
    tenant_id = tenant.id
    if error or not code or not hmac.compare_digest(state, pending.get("state", "")):
        return await _retour_erreur(request, "fournisseur")
    async with dbm.session(tenant_id) as s:
        p = await s.get(AuthProvider, uuid.UUID(pending["provider"]))
        if p is None or not p.actif:
            return await _retour_erreur(request, "session")
        try:
            cfg = oidcm.OidcConfig(**p.config)
            secret = (await vault().read(p.secret_ref)).get("client_secret", "") if p.secret_ref else ""
            claims = await oidcm.echanger_code(cfg, secret, _redirect_uri(tenant), code, pending)
            u = await upsert(s, tenant, p, oidcm.identite(cfg, claims))
            if not u.actif:
                raise LoginError("compte désactivé")
        except LoginError as e:
            await s.rollback()
            await _role_retire(s, tenant, e)
            return await _retour_erreur(request, "fournisseur", str(e))
        except (oidcm.OidcError, SecretError) as e:
            await s.rollback()
            log.warning("OIDC %s (%s) : %s", p.nom if p else "?", tenant.slug, e)
            return await _retour_erreur(request, "fournisseur")
        await s.refresh(u, ["provider"])
        marquer_connexion(s, tenant, u, "oidc", request.client.host if request.client else "")
        await s.commit()
        uid = u.id
    return await _ouvrir_session(request, tenant_id=tenant_id, utilisateur_id=uid, etape="ok")


@router.get("/connexion/oidc/{provider}")
async def oidc_depart(request: Request, provider: str, souvenir: str = ""):
    tenant = site(request).tenant
    if tenant is None:
        return RedirectResponse("/", 303)
    async with dbm.session(tenant.id) as s:
        p = await s.scalar(select(AuthProvider).where(AuthProvider.slug == provider, AuthProvider.type == "oidc",
                                                      AuthProvider.actif.is_(True)))
    if p is None:
        return RedirectResponse("/connexion", 303)
    try:
        cfg = oidcm.OidcConfig(**p.config)
        secret = (await vault().read(p.secret_ref)).get("client_secret", "") if p.secret_ref else ""
        url, pending = await oidcm.url_autorisation(cfg, secret, _redirect_uri(tenant))
    except Exception as e:      # découverte, réseau, configuration : le détail va au journal du serveur
        log.warning("OIDC %s (%s) indisponible : %s", p.nom, tenant.slug, e)
        return await _retour_erreur(request, "indisponible")
    ancienne = await web_session(request)
    parcours = {**((ancienne.data or {}).get("parcours", {}) if ancienne else {}), "souvenir": souvenir == "1"}
    async with dbm.session() as s:
        await ab.detruire_session(s, request.cookies.get(ab.COOKIE))
        tok, ws = await ab.creer_session(s, etape="oidc", data={"oidc": {**pending, "tenant": str(tenant.id),
                                                                         "provider": str(p.id)},
                                                                "parcours": parcours})
    resp = RedirectResponse(url, status_code=303)
    _cookie(resp, tok)
    return resp


# ---------------------------------------------------------------------------
# Compte personnel
# ---------------------------------------------------------------------------
async def _sessions(ctx) -> tuple[int, int]:
    """Sessions ouvertes du compte : (toutes, appareils mémorisés)."""
    if ctx.user is None:
        return 0, 0
    rows = (await ctx.db.execute(select(WebSession.expire_at).where(WebSession.utilisateur_id == ctx.user.id,
                                                                    WebSession.etape == "ok"))).all()
    return len(rows), sum(1 for (e,) in rows if e is not None)


@router.get("/compte")
async def compte(request: Request, ctx=CtxDep):
    jetons = [j for j in await svc.jetons(ctx) if ctx.user and j.utilisateur_id == ctx.user.id]
    return await render(request, "compte.html", jetons=jetons, nouveau=None, sessions=await _sessions(ctx))


@router.post("/compte/sessions/fermer")
async def fermer_mes_sessions(request: Request, ctx=CtxDep):
    """Téléphone perdu, ordinateur prêté : ferme toutes les sessions du compte, celle-ci comprise."""
    await form_dict(request)
    if ctx.user is None:
        return RedirectResponse("/", 303)
    ctx.journal("auth", "sessions_fermees")
    await ab.fermer_sessions(ctx.db, ctx.user.id)
    await ctx.db.commit()
    resp = RedirectResponse("/connexion", 303)
    resp.delete_cookie(ab.COOKIE, path="/")
    if request.headers.get("HX-Request"):
        resp = HTMLResponse("", 204, headers={"HX-Redirect": "/connexion"})
    return resp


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
    async with dbm.session() as s:
        await ab.fermer_sessions(s, u.id, sauf=request.cookies.get(ab.COOKIE))
        await s.commit()
    await flash(request, "Mot de passe modifié.")
    return redirect("/compte", request)


@router.post("/compte/totp/desactiver")
async def compte_totp_off(request: Request, ctx=CtxDep):
    if ctx.user and totp_exige(ctx.tenant, ctx.user):
        await flash(request, "La double authentification est obligatoire pour votre rôle.", "err")
        return redirect("/compte", request)
    if ctx.user is None or not ctx.user.totp_actif:
        return redirect("/compte", request)
    f = await form_dict(request)
    cle = f"totp|u:{ctx.user.id}"
    try:
        secret = await ab.dechiffrer_totp(ctx.user.totp_secret_enc)
    except SecretError:
        await flash(request, "Coffre de secrets indisponible : réessayez plus tard.", "err")
        return redirect("/compte", request)
    if ECHECS_TOTP.depasse(cle) or not ab.verifier_totp(secret, str(f.get("code", "")), cle):
        ECHECS_TOTP.ajouter(cle)
        await flash(request, "Code incorrect : la double authentification reste active.", "err")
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
        return await echec(request, f"Jeton non créé : {getattr(e, 'message', e)}", "/compte")
    if en_modale(request):
        return await secret_modale(request, "Jeton créé", "Votre jeton est créé. Il s'utilise dans l'en-tête Authorization: Bearer.",
                                   [("Jeton", full)])
    jetons = [j for j in await svc.jetons(ctx) if j.utilisateur_id == ctx.user.id]
    return await render(request, "compte.html", jetons=jetons, nouveau=full, sessions=await _sessions(ctx))


@router.post("/compte/jetons/{jid}/revoquer")
async def compte_jeton_revoquer(request: Request, jid: uuid.UUID, ctx=CtxDep):
    await svc.revoquer_jeton(ctx, jid)
    await flash(request, "Jeton révoqué.")
    return redirect("/compte", request)
