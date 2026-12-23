import os

import pytest


@pytest.fixture(autouse=True)
def carpeta_personal_aislada(monkeypatch, request, tmp_path):
    """Ningún test toca la carpeta personal real.

    Los tests pasan `HOME`; Windows mira `USERPROFILE`, así que sin esto
    escribían en las Descargas de verdad.
    """
    if os.environ.get("WIE_PROBAR_LLAVERO") and request.node.name == "test_llavero_real_del_sistema":
        return  # el llavero real está en la carpeta personal real
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
