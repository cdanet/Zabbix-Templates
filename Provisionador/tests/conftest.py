import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import app as web
import painel

MESTRA = "senha-mestra-teste"


class Navegador:
    def __init__(self):
        self.c = web.app.test_client()
        self.get = self.c.get

    def post(self, url, **d):
        self.c.get("/entrar")
        with self.c.session_transaction() as s:
            d["csrf"] = s["csrf"]
        return self.c.post(url, data=d)


@pytest.fixture
def fora(tmp_path, monkeypatch):
    monkeypatch.setitem(web.app.config, "BANCO", tmp_path / "painel.db")
    monkeypatch.setattr(painel.cofre, "_f", None)
    return Navegador()


@pytest.fixture
def nav(fora):
    assert fora.post("/entrar", senha=MESTRA, repetir=MESTRA).status_code == 302
    return fora
