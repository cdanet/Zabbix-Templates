from datetime import date, timedelta

import pytest

import app as web
import painel
from conftest import MESTRA
from provisionador import banco
from provisionador.ssh import ErroSSH

HOJE = date.today().isoformat()
CLIENTE = dict(nome="Net <b>Sul</b>", assinantes="800", mensalidade="1.250,50", dia_vencimento="31")


def abrir():
    return banco.conectar(web.app.config["BANCO"])


def test_tudo_exige_login(fora):
    for r in web.app.url_map.iter_rules():
        if r.endpoint in ("static", "painel.entrar"):
            continue
        url = r.rule
        for a in ("<int:cid>", "<int:aid>", "<int:pid>", "<int:hid>", "<int:eid>", "<acao>", "<tid>"):
            url = url.replace(a, "1")
        resp = fora.get(url) if "GET" in r.methods else fora.post(url)
        assert resp.status_code == 302 and resp.location == "/entrar", url


def test_senha_mestra(nav):
    nav.post("/clientes/novo", **CLIENTE)
    nav.post("/clientes/1/acessos/novo", tipo="olt", nome="OLT", endereco="10.0.0.9", usuario="x", senha="s3gredo!")
    assert nav.post("/senha-mestra", atual="errada", nova="outra-senha-boa", repetir="outra-senha-boa").status_code == 200
    assert nav.post("/senha-mestra", atual=MESTRA, nova="outra-senha-boa", repetir="outra-senha-boa").status_code == 302
    nav.post("/sair")
    assert nav.get("/").status_code == 302
    assert nav.post("/entrar", senha=MESTRA).status_code == 400
    assert nav.post("/entrar", senha="outra-senha-boa").status_code == 302
    assert nav.post("/acessos/1/senha").json == {"senha": "s3gredo!"}
    assert b"s3gredo!" not in web.app.config["BANCO"].read_bytes()
    pagina = nav.get("/clientes/1").text
    assert "s3gredo!" not in pagina and "<b>Sul" not in pagina
    assert "s3gredo!" not in nav.get("/clientes/1/acessos/1").text


def test_mensalidades(nav):
    nav.post("/clientes/novo", **CLIENTE)
    db = abrir()
    db.execute("UPDATE clientes SET cobrar_desde='2026-11'")
    db.execute("DELETE FROM cobrancas")
    for _ in range(2):
        banco.gerar_mensalidades(db, date(2027, 2, 5))
    r = db.execute("SELECT mes, valor, vencimento FROM cobrancas ORDER BY mes").fetchall()
    assert [tuple(x) for x in r] == [("2026-11", 125050, "2026-11-30"), ("2026-12", 125050, "2026-12-31"),
                                     ("2027-01", 125050, "2027-01-31"), ("2027-02", 125050, "2027-02-28")]


@pytest.mark.parametrize("dia,hoje,mes", [(10, date(2026, 12, 27), "2027-01"), (27, date(2026, 12, 27), "2026-12"),
                                          (31, date(2027, 2, 28), "2027-02"), (5, date(2027, 1, 31), "2027-02")])
def test_primeira_cobranca_nao_nasce_atrasada(dia, hoje, mes):
    assert banco.primeiro_mes(dia, hoje) == mes


def test_reativar_nao_cobra_retroativo(nav):
    nav.post("/clientes/novo", **{**CLIENTE, "mensalidade": "0"})
    db = abrir()
    db.execute("UPDATE clientes SET cobrar_desde='2020-01'")
    db.commit()
    nav.post("/clientes/1/editar", ativo="1", **CLIENTE)
    nav.get("/")
    assert [x[0] for x in db.execute("SELECT mes FROM cobrancas")] == [HOJE[:7]]


def test_pagamento(nav):
    nav.post("/clientes/novo", **CLIENTE)
    nav.get("/")
    assert nav.post("/cobrancas/1/pagar", pago_em="ontem").status_code == 400
    nav.post("/cobrancas/1/pagar", pago_em=HOJE)
    nav.post("/cobrancas/1/cancelar")  # paga nao pode ser cancelada
    assert "R$ 1.250,50" in nav.get("/").text
    assert tuple(abrir().execute("SELECT pago_em, cancelada FROM cobrancas").fetchone()) == (HOJE, 0)
    r = nav.post("/cobrancas/1/reabrir", volta="//malicioso.example")
    assert r.location == "/cobrancas"


@pytest.mark.parametrize("t,v", [("150", 15000), ("1.234,5", 123450), ("1234.56", 123456), ("R$ 0,99", 99), ("1.234", 123400)])
def test_centavos(t, v):
    assert banco.centavos(t) == v


@pytest.mark.parametrize("t", ["-5", "abc", "1,234.56", "1.2.3", "nan"])
def test_centavos_invalido(t):
    with pytest.raises(ValueError):
        banco.centavos(t)


def test_chamado_e_agenda(nav):
    nav.post("/clientes/novo", **{**CLIENTE, "mensalidade": "0"})
    r = nav.post("/chamados", cliente_id="1", titulo="Queda na OLT", prioridade="alta", descricao="PON 3")
    assert "PON 3" in nav.get(r.location).text
    ontem = (date.today() - timedelta(days=8)).isoformat()
    nav.post("/agenda", titulo="Visita OLT", dia=ontem, hora="09:30", chamado_id="1")
    assert "Visita OLT" in nav.get("/agenda").text  # pendente antigo continua visivel
    nav.post("/agenda/1/feito")
    assert "Visita OLT" not in nav.get("/agenda").text
    assert nav.post("/agenda", titulo="x", dia=HOJE, hora="25:00").status_code == 400
    nav.post("/chamados/1", situacao="fechado", prioridade="alta", nota="Trocado SFP")
    assert "Queda na OLT" not in nav.get("/chamados").text
    assert "Queda na OLT" in nav.get("/chamados?todos=1").text


def test_provisionar_usa_cadastro(nav, monkeypatch):
    nav.post("/clientes/novo", **{**CLIENTE, "nome": "Net Sul"})
    for tipo, ip in (("mikrotik", "10.0.0.1"), ("servidor", "10.0.0.2")):
        nav.post("/clientes/1/acessos/novo", tipo=tipo, nome=tipo, endereco=ip, usuario="adm", senha="segredo-" + tipo)
    pagina = nav.get("/provisionar?cliente=1").text
    assert "10.0.0.1" in pagina and "segredo-" not in pagina
    vistos = []

    def falso(**k):
        vistos.append(k)
        raise ErroSSH("parou aqui")
    monkeypatch.setattr(web, "Mikrotik", falso)
    f = dict(cliente_id="1", cliente="Net Sul", clientes="800", mk_ip="10.0.0.1", mk_porta="22", mk_usuario="adm",
             mk_senha="", srv_ip="10.0.0.2", srv_porta="22", srv_usuario="adm", srv_senha="")
    assert nav.post("/analisar", **f).status_code == 400
    assert nav.post("/analisar", **{**f, "mk_ip": "10.6.6.6"}).status_code == 400
    # a senha guardada nunca e enviada para outro endereco
    assert [v["senha"] for v in vistos] == ["segredo-mikrotik", ""]


def test_acessos_gerados_vao_para_o_cadastro(nav):
    nav.post("/clientes/novo", **CLIENTE)
    t = web.Trabalho({})
    t.cliente_id, t.acessos = 1, [dict(nome="Zabbix", url="http://10.0.0.2:8080", usuario="Admin", senha="abc")]
    web.guardar_acessos(t)
    web.guardar_acessos(t)
    assert t.avisos_finais == []
    assert abrir().execute("SELECT count(*) FROM acessos").fetchone()[0] == 1
    assert nav.post("/acessos/1/senha").json == {"senha": "abc"}
