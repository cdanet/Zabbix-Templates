import copy
import sys
from pathlib import Path

import pytest

sys.path[:0] = [str(Path(__file__).resolve().parent.parent), str(Path(__file__).parent)]
from provisionador import plano as pl
from provisionador.mikrotik import ErroMikrotik, Mikrotik
from provisionador.ssh import ErroSSH
from routeros_falso import SENHA, RouterOS


def abrir(ros, **k):
    return Mikrotik("127.0.0.1", ros.porta, "admin", k.pop("senha", SENHA), **k)


def test_aplica_e_reconhece_na_segunda_vez():
    ros = RouterOS()
    with abrir(ros) as mk:
        p = pl.montar(mk.estado(), "192.168.0.5", 500, trunk="bridge1")
        mk.aplicar(p.comandos, lambda _: None)
        q = pl.montar(mk.estado(), "192.168.0.5", 500)
    assert q.existente and q.comandos == []
    assert q.vlans == p.vlans and q.cgnat == p.cgnat and q.comunidade == p.comunidade
    assert ros.t["/snmp community"][0]["read-access"] == "false"


@pytest.mark.parametrize("ponto", ["vlan-id=10 ", "vlan-id=200", "/ip pool add", "enabled=yes"])
def test_falha_desfaz_tudo(ponto):
    ros = RouterOS(falhar_em=ponto)
    antes = copy.deepcopy(ros.t)
    with abrir(ros) as mk:
        p = pl.montar(mk.estado(), "192.168.0.5", 500, trunk="bridge1")
        with pytest.raises(ErroMikrotik, match="nada ficou aplicado"):
            mk.aplicar(p.comandos, lambda _: None)
    assert ros.t == antes and ros.snmp == "false"


def test_analise_nao_altera_nada():
    ros = RouterOS()
    with abrir(ros) as mk:
        mk.estado()
    assert not [c for c in ros.historico if not c.startswith((":put", ":foreach"))]


def test_senha_errada_e_chave_trocada():
    ros = RouterOS()
    with pytest.raises(ErroSSH, match="recusados"):
        abrir(ros, senha="x")
    with pytest.raises(ErroSSH, match="mudou"):
        abrir(ros, esperada="SHA256:outra")
