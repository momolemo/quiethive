"""Certificat HTTPS fourni par l'exploitant : noms couverts et expiration (affichage plateforme, métrique)."""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from pathlib import Path

from cryptography import x509

ALERTE_JOURS = 30


@dataclass
class Certificat:
    noms: list[str]
    expire: dt.datetime
    emetteur: str

    def jours_restants(self, maintenant: dt.datetime | None = None) -> int:
        return (self.expire - (maintenant or dt.datetime.now(dt.UTC))).days

    def couvre(self, hote: str) -> bool:
        hote = hote.lower().rstrip(".")
        for n in self.noms:
            n = n.lower()
            if n == hote or (n.startswith("*.") and hote.count(".") == n.count(".") and hote.endswith(n[1:])):
                return True
        return False

    def niveau(self, maintenant: dt.datetime | None = None) -> str:
        j = self.jours_restants(maintenant)
        return "expire" if j < 0 else "bientot" if j < ALERTE_JOURS else "ok"


def lire(chemin: str | Path) -> Certificat:
    """Lit le premier certificat (celui du serveur) d'une chaîne PEM. Lève OSError ou ValueError."""
    c = x509.load_pem_x509_certificate(Path(chemin).read_bytes())
    try:
        noms = c.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(x509.DNSName)
    except x509.ExtensionNotFound:
        noms = [a.value for a in c.subject.get_attributes_for_oid(x509.NameOID.COMMON_NAME)]
    org = c.issuer.get_attributes_for_oid(x509.NameOID.ORGANIZATION_NAME) or \
        c.issuer.get_attributes_for_oid(x509.NameOID.COMMON_NAME)
    return Certificat(noms=list(noms), expire=c.not_valid_after_utc, emetteur=str(org[0].value) if org else "")
