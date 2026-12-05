"""Profils constructeurs : validation, YAML, extraction de l'état depuis une sortie réelle."""
import pytest
from pydantic import ValidationError

from quiethive.drivers import profil as pm

SORTIE_CISCO = """Module   Available     Used     Remaining
          (Watts)     (Watts)    (Watts)
------   ---------   --------   ---------
1           370.0       15.4       354.6
Interface Admin  Oper       Power   Device              Class Max
                            (Watts)
--------- ------ ---------- ------- ------------------- ----- ----
Gi1/0/14  auto   on         15.4    AIR-AP2802I-E-K9    4     30.0
"""


@pytest.mark.parametrize("data", pm.PROFILS_PLATEFORME, ids=lambda d: d["nom"])
def test_profils_fournis_valides_et_aller_retour_yaml(data):
    p = pm.ProfilModel(**data)
    assert pm.from_yaml(pm.to_yaml(p)) == p


def test_extraction_etat_et_puissance_cisco():
    p = pm.ProfilModel(**next(d for d in pm.PROFILS_PLATEFORME if d["netmiko_type"] == "cisco_ios"))
    assert p.parse_etat(SORTIE_CISCO) is True
    assert p.parse_puissance(SORTIE_CISCO) == 15.4


def test_expression_sans_groupe_refusee():
    data = dict(pm.PROFILS_PLATEFORME[0])
    data["etat"] = {**data["etat"], "expression": r"on|off"}
    with pytest.raises(ValidationError) as e:
        pm.ProfilModel(**data)
    assert any("groupe" in m for m in pm.erreurs(e.value))


def test_schema_publie():
    s = pm.json_schema()
    assert "etat" in s["properties"] and "allumer" in s["properties"]
