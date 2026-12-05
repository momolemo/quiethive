"""Le web écrit les secrets d'équipement sans pouvoir les relire ; le worker les lit sans pouvoir écrire."""
import uuid

import pytest

from quiethive.secrets import FakeVault, SecretError, switch_path


async def test_separation_web_worker():
    p = switch_path(uuid.uuid4(), uuid.uuid4())
    await FakeVault("web").write(p, {"mot_de_passe": "x"})
    with pytest.raises(SecretError):
        await FakeVault("web").read(p)
    assert (await FakeVault("worker").read(p))["mot_de_passe"] == "x"
    with pytest.raises(SecretError):
        await FakeVault("worker").write(p, {"mot_de_passe": "y"})
