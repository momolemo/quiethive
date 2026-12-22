"""Briques communes de l'interface : session, contexte, CSRF, rendu, messages."""
from __future__ import annotations

import datetime as dt
import hmac
import uuid
from pathlib import Path
from typing import Any, AsyncIterator, Callable
from urllib.parse import quote

from sqlalchemy import inspect as sa_inspect
from fastapi import Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import selectinload
from sqlalchemy.orm.attributes import flag_modified

from .. import db as dbm
from ..auth import confirmation
from ..auth.base import COOKIE, detruire_session, lire_session
from ..drivers.base import empreinte
from ..models import PlatformUser, Tenant, Utilisateur, WebSession
from ..services.ctx import ROLE_LABEL, Ctx
from ..services.schemas import MODELES_HORAIRES
from ..services.temps import JOURS, JOURS_COURTS, fmt_h, fmt_plage, fmt_quand, local
from .site import Site, base_domain, resoudre, url_admin, url_tenant

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
UI_ACTIONS: dict[str, str] = {}      # action de l'interface → point d'API équivalent


def action(api: str) -> Callable:
    """Déclare le point d'API équivalent d'une action de l'interface (vérifié par un test)."""
    def deco(fn):
        UI_ACTIONS[f"{fn.__module__}.{fn.__name__}"] = api
        return fn
    return deco


def _fmt_dt(t: dt.datetime | None, fmt: str = "%d/%m/%Y %H:%M") -> str:
    return local(t).strftime(fmt) if t else ""


def _duree(s: float | int | None) -> str:
    if s is None:
        return ""
    s = int(s)
    h, m = divmod(s // 60, 60)
    return f"{h} h {m:02d}" if h else f"{m} min"


TEMPLATES.env.filters.update(empreinte=empreinte, dt=_fmt_dt, h=fmt_h, plage=fmt_plage, duree=_duree, urlq=lambda s: quote(str(s)))
TEMPLATES.env.globals.update(JOURS=JOURS, JOURS_COURTS=JOURS_COURTS, ROLE_LABEL=ROLE_LABEL, local=local, fmt_quand=fmt_quand,
                             modeles_horaires=MODELES_HORAIRES, JETON_J=confirmation.JETON_J,
                             url_tenant=url_tenant, url_admin=url_admin, base_domain=base_domain)


class NonConnecte(Exception):
    def __init__(self, code: str = ""):
        super().__init__(code)
        self.code = code            # message de la page de connexion (web/ui/auth.py, ERREURS)


class Redirect(Exception):
    def __init__(self, url: str):
        self.url = url


# ---------------------------------------------------------------------------
# Session et tenant
# ---------------------------------------------------------------------------
def _session_du_site(ws: WebSession, st: Site) -> bool:
    """Une session n'est valable que sur l'hôte qui l'a ouverte (défense en profondeur : le cookie l'est déjà)."""
    if st.kind == "tenant":
        return st.tenant is not None and ws.platform_user_id is None and ws.tenant_id in (None, st.tenant.id)
    if st.kind == "plateforme":
        return ws.tenant_id is None and ws.utilisateur_id is None
    return False


async def web_session(request: Request) -> WebSession | None:
    if "ws" in request.state._state:
        return request.state.ws
    st = await resoudre(request)
    async with dbm.session() as s:
        ws = await lire_session(s, request.cookies.get(COOKIE))
    if ws is not None and not _session_du_site(ws, st):
        ws = None
    request.state.ws = ws
    return ws


async def save_session(ws: WebSession) -> None:
    async with dbm.session() as s:
        m = await s.merge(ws)
        flag_modified(m, "data")
        await s.commit()


async def flash(request: Request, msg: str, kind: str = "ok") -> None:
    ws = await web_session(request)
    if ws is None:
        return
    ws.data = {**(ws.data or {}), "flash": [*(ws.data or {}).get("flash", []), [kind, msg]]}
    await save_session(ws)


def check_csrf(request: Request, ws: WebSession, form_token: str | None) -> None:
    tok = request.headers.get("x-csrf-token") or form_token or ""
    if not hmac.compare_digest(tok, ws.csrf):
        raise HTTPException(403, "jeton CSRF invalide : rechargez la page")


async def ui_ctx(request: Request) -> AsyncIterator[Ctx]:
    """Contexte d'un utilisateur connecté (ou d'un admin plateforme entré dans un tenant)."""
    ws = await web_session(request)
    if ws is None or ws.etape != "ok":
        raise NonConnecte()
    if request.method not in ("GET", "HEAD"):
        form = await request.form() if "form" in request.headers.get("content-type", "") else {}
        check_csrf(request, ws, form.get("csrf"))  # type: ignore[arg-type]
    st = await resoudre(request)
    if st.kind == "plateforme":
        # admin plateforme entré dans une collectivité (journalisé, visible par elle)
        if not ws.platform_user_id:
            raise NonConnecte()
        tenant_id = uuid.UUID(ws.data["tenant_id"]) if (ws.data or {}).get("tenant_id") else None
        if tenant_id is None:
            raise Redirect("/plateforme")
    else:
        if st.tenant is None or ws.tenant_id != st.tenant.id:
            raise NonConnecte()
        tenant_id = ws.tenant_id
    async with dbm.session() as s0:
        tenant = await s0.get(Tenant, tenant_id)
        pu = await s0.get(PlatformUser, ws.platform_user_id) if ws.platform_user_id else None
    if tenant is None or (not tenant.actif and pu is None):
        raise NonConnecte()
    async with dbm.session(tenant.id) as s:
        user = None
        if ws.utilisateur_id:
            user = await s.get(Utilisateur, ws.utilisateur_id, options=[selectinload(Utilisateur.etablissement),
                                                                         selectinload(Utilisateur.provider)])
            if user is None or not user.actif:
                raise NonConnecte()
            if (motif := await confirmation.motif_refus(s, tenant, user, confirmation.SESSION_J)):
                await detruire_session(s, request.cookies.get(COOKIE))
                raise NonConnecte(motif)
        elif pu is None:
            raise NonConnecte()
        ctx = Ctx(db=s, tenant=tenant, user=user, platform_user=pu, canal="ui",
                  ip=request.client.host if request.client else "")
        request.state.ctx = ctx
        request.state.ws = ws
        yield ctx


async def platform_ctx(request: Request) -> PlatformUser:
    ws = await web_session(request)
    if ws is None or ws.etape != "ok" or not ws.platform_user_id or (await resoudre(request)).kind != "plateforme":
        raise NonConnecte()
    if request.method not in ("GET", "HEAD"):
        form = await request.form() if "form" in request.headers.get("content-type", "") else {}
        check_csrf(request, ws, form.get("csrf"))  # type: ignore[arg-type]
    async with dbm.session() as s:
        pu = await s.get(PlatformUser, ws.platform_user_id)
    if pu is None or not pu.actif:
        raise NonConnecte()
    request.state.pu = pu
    return pu


# ---------------------------------------------------------------------------
# Rendu
# ---------------------------------------------------------------------------
def is_htmx(request: Request) -> bool:
    return request.headers.get("hx-request") == "true"


async def render(request: Request, template: str, status: int = 200, **kw: Any) -> HTMLResponse:
    ws: WebSession | None = getattr(request.state, "ws", None) or await web_session(request)
    ctx: Ctx | None = getattr(request.state, "ctx", None)
    if ctx is not None and ctx.user is not None:
        st = sa_inspect(ctx.user)
        if st.session is not None and st.expired_attributes:
            # un rollback (simulation d'import…) a expiré l'utilisateur : on le recharge pour la mise en page
            await ctx.db.refresh(ctx.user)
            await ctx.db.refresh(ctx.user, ["etablissement", "provider"])
    flashes = []
    if ws is not None and (ws.data or {}).get("flash") and not is_htmx(request):
        flashes = ws.data["flash"]
        ws.data = {k: v for k, v in ws.data.items() if k != "flash"}
        await save_session(ws)
    data = dict(request=request, ctx=ctx, ws=ws, csrf=ws.csrf if ws else "", flashes=flashes,
                tenant=ctx.tenant if ctx else None, user=ctx.user if ctx else None,
                pu=getattr(request.state, "pu", None) or (ctx.platform_user if ctx else None),
                site=getattr(request.state, "site", None),
                path=request.url.path, now=dt.datetime.now(dt.UTC),
                aujourd_hui=local(ctx.now if ctx else dt.datetime.now(dt.UTC)).date().isoformat())
    data.update(kw)
    return TEMPLATES.TemplateResponse(request, template, data, status_code=status)


def redirect(url: str, request: Request | None = None) -> Response:
    if request is not None and is_htmx(request):
        return Response(status_code=204, headers={"HX-Redirect": url})
    return RedirectResponse(url, status_code=303)


def en_modale(request: Request) -> bool:
    """Formulaire envoyé depuis une modale (hx-target sur sa zone « …-erreur ») : on répond dans la modale."""
    return is_htmx(request) and request.headers.get("hx-target", "").endswith("-erreur")


def _alerte_html(message: str, kind: str = "err", extra: str = "") -> str:
    from html import escape
    c, ic = ("success", "circle-check") if kind == "ok" else ("danger", "alert-circle")
    return (f'<div class="alert alert-{c} alert-dismissible {extra}" role="alert">'
            f'<div class="alert-icon"><i class="ti ti-{ic}" aria-hidden="true"></i></div>'
            f'<div class="text-break">{escape(message)}</div>'
            f'<a class="btn-close" data-bs-dismiss="alert" aria-label="Fermer"></a></div>')


async def echec(request: Request, message: str, url: str) -> Response:
    """Erreur d'un formulaire : dans la modale (la saisie est conservée), sinon message + retour à la page."""
    if en_modale(request):
        return HTMLResponse(_alerte_html(message))
    await flash(request, message, "err")
    return redirect(url, request)


async def secret_modale(request: Request, titre: str, message: str, secrets: list[tuple[str, str]],
                        note: str = "", lien: tuple[str, str] | None = None) -> Response:
    """Affiche un secret (mot de passe, jeton) une seule fois, à la place du formulaire de la modale."""
    r = await render(request, "partials/secret.html", titre=titre, message=message, secrets=secrets, note=note, lien=lien)
    r.headers["HX-Retarget"] = "closest .modal-content"
    r.headers["HX-Reswap"] = "outerHTML"
    return r


def toast(message: str, kind: str = "err", status: int = 200) -> HTMLResponse:
    from html import escape
    c, ic = ("success", "circle-check") if kind == "ok" else ("danger", "alert-circle")
    return HTMLResponse(f'<div class="alert alert-{c} alert-dismissible mb-0" role="alert">'
                        f'<div class="alert-icon"><i class="ti ti-{ic}" aria-hidden="true"></i></div>'
                        f'<div class="text-break">{escape(message)}</div>'
                        f'<a class="btn-close" data-bs-dismiss="alert" aria-label="Fermer"></a></div>',
                        status_code=status, headers={"HX-Retarget": "#toast", "HX-Reswap": "innerHTML"})


CtxDep = Depends(ui_ctx)
PlatformDep = Depends(platform_ctx)


def parse_uuid(v: str | None) -> uuid.UUID | None:
    try:
        return uuid.UUID(v) if v else None
    except ValueError:
        return None


def query_tenant_args(request: Request) -> str:
    return "?" + str(request.query_params) if request.query_params else ""


async def form_dict(request: Request) -> dict[str, Any]:
    form = await request.form()
    out: dict[str, Any] = {}
    for k in form.keys():
        vals = form.getlist(k)
        out[k] = vals if len(vals) > 1 or k.endswith("[]") else vals[0]
    out.pop("csrf", None)
    return {k.removesuffix("[]"): v for k, v in out.items()}


def selectable(items, attr: str = "nom") -> list[tuple[str, str]]:
    return [(str(i.id), getattr(i, attr)) for i in items]


def tenant_select_stmt():
    return select(Tenant).where(Tenant.actif.is_(True)).order_by(Tenant.nom)
