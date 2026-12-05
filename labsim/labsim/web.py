"""API du contrôleur Wi-Fi simulé (« LabSim WLC ») et panneau du laboratoire."""
from __future__ import annotations

import time

from fastapi import Body, FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse

from .model import Lab


def controller_app(lab: Lab, ctl_name: str) -> FastAPI:
    """API REST d'un contrôleur : liste des bornes, radio, clients, localisation."""
    app = FastAPI(title=f"LabSim WLC {ctl_name}", docs_url=None, redoc_url=None)

    def auth(authorization: str | None) -> None:
        ctl = lab.controllers[ctl_name]
        if not ctl.reachable:
            raise HTTPException(503, "controller unavailable")
        if authorization != f"Bearer {ctl.token}":
            raise HTTPException(401, "invalid token")

    def ap_json(ap):
        return {"id": ap.id, "name": ap.name, "mac": ap.mac, "state": lab.ap_state(ap),
                "radio": ap.radio_on, "clients": lab.ap_clients(ap),
                "locating": ap.locate_until > time.time()}

    def get_ap(ap_id: str):
        ap = lab.aps.get(ap_id)
        if ap is None or ap.controller != ctl_name:
            raise HTTPException(404, "unknown AP")
        return ap

    @app.get("/api/v1/aps")
    def list_aps(authorization: str | None = Header(None)):
        auth(authorization)
        return [ap_json(a) for a in lab.aps.values() if a.controller == ctl_name]

    @app.get("/api/v1/aps/{ap_id}")
    def one_ap(ap_id: str, authorization: str | None = Header(None)):
        auth(authorization)
        return ap_json(get_ap(ap_id))

    @app.post("/api/v1/aps/{ap_id}/radio")
    def radio(ap_id: str, body: dict = Body(...), authorization: str | None = Header(None)):
        auth(authorization)
        ap = get_ap(ap_id)
        on = bool(body.get("enabled"))
        if ap.radio_on != on:
            ap.radio_on = on
            lab.log(f"{ctl_name}: radio {ap.name} {'ON' if on else 'OFF'}")
        return ap_json(ap)

    @app.post("/api/v1/aps/{ap_id}/locate")
    def locate(ap_id: str, body: dict = Body(default={}), authorization: str | None = Header(None)):
        auth(authorization)
        ap = get_ap(ap_id)
        ap.locate_until = time.time() + int(body.get("seconds", 30))
        lab.log(f"{ctl_name}: {ap.name} clignote")
        return ap_json(ap)

    return app


def panel_app(lab: Lab) -> FastAPI:
    app = FastAPI(title="LabSim", docs_url="/docs")

    @app.get("/api/state")
    def state():
        now = time.time()
        sws = []
        for sw in lab.switches.values():
            ports = []
            for n, p in sw.ports.items():
                ap = lab.ap_on(sw, n)
                ports.append({
                    "port": n, "admin": p.admin_on, "saved": p.saved_on,
                    "status": lab.port_status(sw, n), "power": lab.port_power_w(sw, n),
                    "ap": ap and {"id": ap.id, "name": ap.name, "state": lab.ap_state(ap),
                                  "clients": lab.ap_clients(ap), "radio": ap.radio_on,
                                  "locating": ap.locate_until > now},
                })
            sws.append({"name": sw.name, "ip": sw.ip, "kind": sw.kind, "tenant": sw.tenant,
                        "model": sw.model, "up": lab.is_up(sw), "reachable": sw.reachable,
                        "rebooting": now < sw.rebooting_until, "writes": sw.writes,
                        "power": lab.total_power_w(sw), "ports": ports})
        ctls = [{"name": c.name, "ip": c.ip, "tenant": c.tenant, "reachable": c.reachable}
                for c in lab.controllers.values()]
        ev = [{"t": t, "msg": m} for t, m in lab.events[-60:]][::-1]
        return {"switches": sws, "controllers": ctls, "events": ev}

    @app.post("/api/switches/{name}/reboot")
    def reboot(name: str, seconds: int = 25):
        lab.reboot(lab.switches[name], seconds)
        return {"ok": True}

    @app.post("/api/switches/{name}/reachable")
    def reachable(name: str, up: bool):
        sw = lab.switches[name]
        sw.reachable = up
        lab.log(f"{sw.name} {'joignable' if up else 'INJOIGNABLE'}")
        return {"ok": True}

    @app.post("/api/switches/{name}/ports/{port}")
    def set_port(name: str, port: int, on: bool):
        lab.set_poe(lab.switches[name], port, on, "panneau")
        return {"ok": True}

    @app.post("/api/tenants/{tenant}/vpn")
    def vpn(tenant: str, up: bool):
        for sw in lab.switches.values():
            if sw.tenant == tenant:
                sw.reachable = up
        for c in lab.controllers.values():
            if c.tenant == tenant:
                c.reachable = up
        lab.log(f"VPN {tenant} {'rétabli' if up else 'COUPÉ'}")
        return {"ok": True}

    @app.get("/", response_class=HTMLResponse)
    def index():
        return PANEL_HTML

    return app


PANEL_HTML = """<!doctype html><html lang="fr"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>LabSim — équipements simulés</title>
<style>
body{font:14px system-ui,sans-serif;margin:0;background:#f5f6f8;color:#1d2330}
header{background:#1d2330;color:#fff;padding:12px 20px;display:flex;gap:16px;align-items:center}
header h1{font-size:17px;margin:0} header small{opacity:.7}
main{padding:16px 20px;display:grid;grid-template-columns:1fr 340px;gap:16px}
.sw{background:#fff;border-radius:10px;padding:12px 14px;margin-bottom:14px;box-shadow:0 1px 2px #0001}
.sw h2{font-size:15px;margin:0 0 6px;display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.tag{font-size:11px;padding:2px 7px;border-radius:9px;background:#e8ebf0}
.down{background:#fde2e1;color:#a11}.up{background:#dff3e4;color:#165b2c}
table{border-collapse:collapse;width:100%;font-size:12.5px}
td,th{padding:3px 6px;border-bottom:1px solid #eef0f3;text-align:left}
.on{color:#165b2c;font-weight:600}.off{color:#888}
.booting{color:#b26b00;font-weight:600}.online{color:#165b2c;font-weight:600}
button{font:12px system-ui;border:1px solid #c9ced6;background:#fff;border-radius:6px;padding:3px 8px;cursor:pointer}
button:hover{background:#eef}
aside .sw{max-height:80vh;overflow:auto;font-size:12px}
.blink{animation:b 1s infinite}@keyframes b{50%{opacity:.2}}
</style>
<header><h1>LabSim</h1><small>switchs, bornes et contrôleurs simulés pour QuietHive</small></header>
<main><section id="sws"></section><aside><div class="sw" id="vpn"></div><div class="sw"><h2>Événements</h2><div id="ev"></div></div></aside></main>
<script>
const post=(u)=>fetch(u,{method:'POST'}).then(load);
function fmt(t){return new Date(t*1000).toLocaleTimeString('fr-FR')}
async function load(){
 const s=await (await fetch('api/state')).json();
 const tenants=[...new Set(s.switches.map(x=>x.tenant))];
 document.getElementById('vpn').innerHTML='<h2>VPN des collectivités</h2>'+tenants.map(t=>`<div>${t} <button onclick="post('api/tenants/${t}/vpn?up=false')">Couper</button> <button onclick="post('api/tenants/${t}/vpn?up=true')">Rétablir</button></div>`).join('')
  +'<h2 style="margin-top:10px">Contrôleurs</h2>'+s.controllers.map(c=>`<div>${c.name} ${c.ip} <span class="tag ${c.reachable?'up':'down'}">${c.reachable?'joignable':'injoignable'}</span></div>`).join('');
 document.getElementById('ev').innerHTML=s.events.map(e=>`<div>${fmt(e.t)} — ${e.msg}</div>`).join('');
 document.getElementById('sws').innerHTML=s.switches.map(sw=>`<div class="sw"><h2>${sw.name}
  <span class="tag">${sw.ip}</span><span class="tag">${sw.kind}</span><span class="tag">${sw.tenant}</span>
  <span class="tag ${sw.up?'up':'down'}">${sw.rebooting?'redémarrage…':sw.up?'joignable':'injoignable'}</span>
  <span class="tag">${sw.power} W</span>
  <button onclick="post('api/switches/${sw.name}/reboot')">Redémarrer</button>
  <button onclick="post('api/switches/${sw.name}/reachable?up=${!sw.reachable}')">${sw.reachable?'Rendre injoignable':'Rendre joignable'}</button></h2>
  <table><tr><th>Port</th><th>PoE</th><th>Sauvé</th><th>Détection</th><th>W</th><th>Borne</th><th>État</th><th>Clients</th><th></th></tr>
  ${sw.ports.filter(p=>p.ap||!p.admin).map(p=>`<tr><td>${p.port}</td><td class="${p.admin?'on':'off'}">${p.admin?'ON':'OFF'}</td>
  <td>${p.saved?'on':'off'}</td><td>${p.status}</td><td>${p.power}</td>
  <td>${p.ap?p.ap.name:''}${p.ap&&p.ap.locating?' <span class="blink tag">clignote</span>':''}</td>
  <td class="${p.ap?p.ap.state:''}">${p.ap?p.ap.state+(p.ap.radio?'':' (radio off)'):''}</td><td>${p.ap?p.ap.clients:''}</td>
  <td><button onclick="post('api/switches/${sw.name}/ports/${p.port}?on=${!p.admin}')">${p.admin?'Couper':'Allumer'}</button></td></tr>`).join('')}
  </table><small>${sw.ports.filter(p=>!p.ap&&p.admin).length} autres ports PoE actifs sans borne · ${sw.writes} écritures</small></div>`).join('');
}
load();setInterval(load,2000);
</script></html>"""
