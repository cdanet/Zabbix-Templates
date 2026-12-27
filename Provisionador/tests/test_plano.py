import ipaddress as ip
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from provisionador import plano as pl


def estado(**k):
    base = dict(versao="7.16", identidade="borda",
                interfaces=[dict(nome="ether1", tipo="ether", comentario="WAN"),
                            dict(nome="ether2", tipo="ether", comentario=""),
                            dict(nome="bridge1", tipo="bridge", comentario="")],
                portas_bridge={"ether2"}, comunidades={"public": True})
    return pl.EstadoMikrotik(**{**base, **k})


def test_padrao():
    p = pl.montar(estado(), "192.168.0.5", 500, trunk="bridge1")
    assert [v.id for v in p.vlans] == [10, 20, 30, 100, 200]
    assert str(p.vlans[0].rede) == "10.10.0.0/24"
    assert str(p.cgnat) == "100.64.0.0/22"
    redes = [v.rede for v in p.vlans if v.rede] + [p.cgnat]
    assert not any(a.overlaps(b) for i, a in enumerate(redes) for b in redes[i + 1:])
    assert ip.ip_network("0.0.0.0/0") not in p.redes_dns
    # "public" e bloqueada antes de ligar o SNMP
    cmds = [c.aplicar for c in p.comandos]
    assert cmds[-1] == "/snmp set enabled=yes" and "public" in cmds[-2]


def test_desvia_de_conflitos():
    e = estado(vlans=[dict(id=10, nome="x", interface="ether1", comentario="")],
               enderecos=[dict(endereco="10.10.3.1/24", interface="ether1")],
               pools=[dict(nome="p", faixas="100.64.0.2-100.64.3.254;10.11.0.0/24")])
    p = pl.montar(e, "10.12.0.5", 500, redes_servidor=[ip.ip_network("10.12.0.0/24")])
    assert p.vlans[0].id == 11
    assert str(p.vlans[0].rede) == "10.13.0.0/24"
    assert str(p.cgnat) == "100.64.4.0/22"
    assert p.comandos == []  # sem trunk nada e gerado


@pytest.mark.parametrize("bloco", ["8.8.0.0/21", "10.0.0.0/24", "lixo", "10.9.0.0/16"])
def test_bloco_manual_ruim(bloco):
    e = estado(enderecos=[dict(endereco="10.9.1.1/24", interface="ether1")])
    with pytest.raises(pl.ErroPlano):
        pl.montar(e, "192.168.0.5", 10, bloco=bloco)


@pytest.mark.parametrize("n", [1, 200, 203, 1000, 5000, 100000])
def test_pool_comporta_clientes(n):
    assert pl.escolher_cgnat(n, []).num_addresses - 3 >= n * 1.25


def test_trunk_porta_de_bridge_recusada():
    with pytest.raises(pl.ErroPlano):
        pl.montar(estado(), "192.168.0.5", 10, trunk="ether2")


def test_snmp_ativo_nao_mexe_em_public():
    p = pl.montar(estado(snmp_ativo=True), "192.168.0.5", 10, trunk="bridge1")
    assert not any("public" in c.aplicar or "enabled" in c.aplicar for c in p.comandos)
    assert any("public" in a for a in p.avisos)


def test_aspas():
    assert pl.aspas('a"$b\\') == '"a\\"\\$b\\\\"'
    with pytest.raises(pl.ErroPlano):
        pl.aspas("a\n/system reset")
