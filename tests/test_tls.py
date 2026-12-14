"""Certificat fourni par l'exploitant et front existant : lecture du certificat, /_tls/ask, proxys de confiance."""
import datetime as dt

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from quiethive import certificat
from quiethive.config import settings
from quiethive.web.app import create_app, ips_de_confiance
from quiethive.web.ui.plateforme import etat_certificat


def fabriquer(chemin, noms, jours):
    """Certificat autosigné de test, valable `jours` jours (négatif : déjà expiré)."""
    cle = ec.generate_private_key(ec.SECP256R1())
    maintenant = dt.datetime.now(dt.UTC)
    nom = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, noms[0]),
                     x509.NameAttribute(NameOID.ORGANIZATION_NAME, "AC de test")])
    c = (x509.CertificateBuilder().subject_name(nom).issuer_name(nom).public_key(cle.public_key())
         .serial_number(x509.random_serial_number())
         .not_valid_before(maintenant - dt.timedelta(days=400)).not_valid_after(maintenant + dt.timedelta(days=jours))
         .add_extension(x509.SubjectAlternativeName([x509.DNSName(n) for n in noms]), critical=False)
         .sign(cle, hashes.SHA256()))
    chemin.write_bytes(c.public_bytes(serialization.Encoding.PEM))
    return chemin


def test_lecture_et_noms_couverts(tmp_path):
    c = certificat.lire(fabriquer(tmp_path / "c.pem", ["quiethive.test", "*.quiethive.test"], 200))
    assert c.couvre("quiethive.test") and c.couvre("beaulieu.quiethive.test") and c.couvre("ADMIN.quiethive.test")
    assert not c.couvre("a.b.quiethive.test") and not c.couvre("quiethive.exemple.fr")
    assert c.niveau() == "ok" and c.emetteur == "AC de test" and 198 <= c.jours_restants() <= 200


def test_niveaux_d_expiration(tmp_path):
    assert certificat.lire(fabriquer(tmp_path / "b.pem", ["x.test"], 10)).niveau() == "bientot"
    assert certificat.lire(fabriquer(tmp_path / "e.pem", ["x.test"], -2)).niveau() == "expire"


def test_etat_affiche_a_la_plateforme(tmp_path, monkeypatch):
    monkeypatch.setattr(settings(), "qh_tls_cert_file", "")
    assert etat_certificat() is None
    monkeypatch.setattr(settings(), "qh_tls_cert_file", str(fabriquer(tmp_path / "s.pem", ["quiethive.test"], 12)))
    e = etat_certificat()
    assert e["niveau"] == "bientot" and e["manquants"] == ["admin.quiethive.test", "*.quiethive.test"]
    monkeypatch.setattr(settings(), "qh_tls_cert_file", str(tmp_path / "absent.pem"))
    assert "lecture impossible" in etat_certificat()["erreur"]


async def test_tls_ask_desactive_avec_un_certificat_fourni(demo, monkeypatch):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app()), base_url="http://web:8000") as c:
        assert (await c.get("/_tls/ask", params={"domain": "beaulieu.quiethive.test"})).status_code == 200
        monkeypatch.setattr(settings(), "qh_tls_ask", False)
        assert (await c.get("/_tls/ask", params={"domain": "beaulieu.quiethive.test"})).status_code == 404


def test_proxys_de_confiance(monkeypatch):
    monkeypatch.setattr(settings(), "qh_proxy_ips", " 10.0.0.10, 10.1.0.0/16 ,")
    assert ips_de_confiance() == ["10.0.0.10", "10.1.0.0/16"]
    monkeypatch.setattr(settings(), "qh_proxy_ips", "")
    assert ips_de_confiance() == ["127.0.0.1"]


async def test_hsts_si_adresse_publique_en_https(demo):
    assert settings().qh_public_url.startswith("http://")       # tests : pas de HSTS
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app()), base_url="http://quiethive.test") as c:
        assert "strict-transport-security" not in (await c.get("/")).headers
