import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import app as web

BOM = dict(cliente="Provedor São João", clientes="500", mk_ip="10.0.0.1", mk_porta="22",
           mk_usuario="admin", mk_senha="segredo", srv_ip="10.0.0.2", srv_porta="22",
           srv_usuario="root", srv_senha="segredo")


def test_csrf_e_host():
    c = web.app.test_client()
    assert c.get("/").status_code == 200
    assert c.post("/analisar", data=BOM).status_code == 403
    assert c.get("/", headers={"Host": "malicioso.example"}).status_code == 400


@pytest.mark.parametrize("troca", [dict(mk_ip="x"), dict(clientes="0"), dict(publicos="0.0.0.0/0"),
                                   dict(cliente="../"), dict(srv_porta="99999")])
def test_formulario_invalido_nao_devolve_senha(troca):
    c = web.app.test_client()
    c.get("/")
    with c.session_transaction() as s:
        csrf = s["csrf"]
    r = c.post("/analisar", data={**BOM, **troca, "csrf": csrf})
    assert r.status_code == 400 and "segredo" not in r.text


def test_slug():
    assert web.ler_formulario(BOM)["slug"] == "provedor-sao-joao"
