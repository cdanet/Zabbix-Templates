"""Calcula VLANs, blocos IP e comandos RouterOS. Nao acessa a rede."""
import ipaddress
import math
import re
import secrets
from dataclasses import dataclass, field

MARCA = "provisionador:"
# (nome, VLAN preferida, descricao, recebe IP de gateway)
SERVICOS = [
    ("GERENCIA", 10, "Gerência dos equipamentos", True),
    ("SERVIDORES", 20, "Servidores do provedor", True),
    ("ACESSO", 30, "OLTs, switches e rádios", True),
    ("CLIENTES", 100, "Clientes PPPoE (CGNAT)", False),
    ("CORPORATIVO", 200, "Clientes corporativos / dedicados", True),
]
PREFIXO_INFRA = 21
CGNAT = ipaddress.ip_network("100.64.0.0/10")
PRIVADAS = [ipaddress.ip_network(r) for r in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]


class ErroPlano(ValueError):
    """Problema que o tecnico precisa resolver; a mensagem vai para a tela."""


@dataclass
class Vlan:
    nome: str
    id: int
    descricao: str
    rede: object = None

    @property
    def interface(self):
        return f"vlan{self.id}-{self.nome}"

    @property
    def gateway(self):
        return self.rede.network_address + 1 if self.rede else None


@dataclass
class EstadoMikrotik:
    versao: str = ""
    identidade: str = ""
    interfaces: list = field(default_factory=list)  # {nome, tipo, comentario}
    portas_bridge: set = field(default_factory=set)
    bridges_filtrando: set = field(default_factory=set)
    vlans: list = field(default_factory=list)       # {nome, id, interface, comentario}
    enderecos: list = field(default_factory=list)   # {endereco, interface}
    pools: list = field(default_factory=list)       # {nome, faixas}
    snmp_ativo: bool = False
    comunidades: dict = field(default_factory=dict)  # nome -> tem leitura


@dataclass
class Comando:
    descricao: str
    aplicar: str
    desfazer: str


@dataclass
class Plano:
    vlans: list
    cgnat: object
    comunidade: str
    comandos: list
    redes_dns: list
    avisos: list
    trunk: str = ""
    existente: bool = False


def aspas(texto):
    """Texto entre aspas para o RouterOS, sem permitir expansao de $ ou [ ]."""
    if any(ord(c) < 32 for c in texto):
        raise ErroPlano("Nome com caractere de controle no Mikrotik.")
    return '"' + re.sub(r'([\\"$])', r"\\\1", texto) + '"'


def faixas_para_redes(texto):
    redes = []
    for parte in re.split(r"[,;\s]+", texto.strip()):
        if not parte:
            continue
        if "-" in parte:
            ini, fim = parte.split("-", 1)
            redes += ipaddress.summarize_address_range(
                ipaddress.ip_address(ini), ipaddress.ip_address(fim))
        else:
            redes.append(ipaddress.ip_network(parte, strict=False))
    return [r for r in redes if r.version == 4]


def redes_em_uso(estado, redes_servidor=()):
    usadas = [ipaddress.ip_interface(e["endereco"]).network for e in estado.enderecos]
    for p in estado.pools:
        usadas += faixas_para_redes(p["faixas"])
    return usadas + list(redes_servidor)


def _livre(rede, usadas):
    return not any(rede.overlaps(u) for u in usadas)


def escolher_infra(usadas, manual=None):
    if manual:
        try:
            rede = ipaddress.ip_network(manual)
        except ValueError:
            raise ErroPlano(f"Bloco inválido: {manual}. Exemplo: 10.50.0.0/21")
        if rede.version != 4 or not any(rede.subnet_of(p) for p in PRIVADAS):
            raise ErroPlano("O bloco de infraestrutura precisa ser IPv4 privado (RFC 1918).")
        if rede.prefixlen > PREFIXO_INFRA:
            raise ErroPlano(f"O bloco de infraestrutura precisa ser /{PREFIXO_INFRA} ou maior.")
        if not _livre(rede, usadas):
            raise ErroPlano(f"O bloco {rede} conflita com uma rede já em uso.")
        return rede
    # 172.16/12 fica fora da escolha automatica: o Docker usa essa faixa.
    for x in range(10, 251):
        rede = ipaddress.ip_network(f"10.{x}.0.0/{PREFIXO_INFRA}")
        if _livre(rede, usadas):
            return rede
    for rede in PRIVADAS[2].subnets(new_prefix=PREFIXO_INFRA):
        if _livre(rede, usadas):
            return rede
    raise ErroPlano("Nenhum bloco privado livre. Informe um bloco manualmente.")


def escolher_cgnat(clientes, usadas):
    prefixo = min(24, 32 - math.ceil(math.log2(clientes * 1.25 + 3)))  # 25% de folga
    for rede in CGNAT.subnets(new_prefix=prefixo):
        if _livre(rede, usadas):
            return rede
    raise ErroPlano(f"Nenhum /{prefixo} livre em {CGNAT} para {clientes} clientes.")


def trunks(estado):
    """Interfaces onde faz sentido criar VLAN (porta de bridge nao serve)."""
    return [i for i in estado.interfaces
            if i["tipo"] in ("ether", "bond", "bridge") and i["nome"] not in estado.portas_bridge]


def _recuperar(estado):
    """Le do proprio Mikrotik um provisionamento anterior desta ferramenta."""
    marcadas = {v["comentario"][len(MARCA):]: v for v in estado.vlans
                if v["comentario"].startswith(MARCA)}
    if not marcadas:
        return None
    vlans = []
    for nome, _, desc, com_ip in SERVICOS:
        v = marcadas.get(nome)
        if not v:
            raise ErroPlano(f"Provisionamento anterior incompleto: falta a VLAN {nome}. "
                            "Rode o rollback salvo na pasta do cliente e tente de novo.")
        rede = None
        if com_ip:
            ends = [e for e in estado.enderecos if e["interface"] == v["nome"]]
            if not ends:
                raise ErroPlano(f"A VLAN {v['nome']} existe, mas está sem endereço IP.")
            rede = ipaddress.ip_interface(ends[0]["endereco"]).network
        vlans.append(Vlan(nome, v["id"], desc, rede))
    pool = next((p for p in estado.pools if p["nome"] == "pool-clientes-cgnat"), None)
    com = next((c for c in estado.comunidades if c.startswith("prov-")), None)
    if not pool or not com:
        raise ErroPlano("Provisionamento anterior incompleto: falta o pool ou a comunidade SNMP.")
    redes = faixas_para_redes(pool["faixas"])
    cgnat = redes[0]
    while not all(r.subnet_of(cgnat) for r in redes):
        cgnat = cgnat.supernet()
    trunk = next(v["interface"] for v in marcadas.values())
    return vlans, cgnat, com, trunk


def montar(estado, ip_servidor, clientes, bloco=None, publicos=(), redes_servidor=(),
           trunk="", comunidade=None):
    avisos = []
    anterior = _recuperar(estado)
    if anterior:
        vlans, cgnat, comunidade, trunk = anterior
        comandos = []
        avisos.append("Este Mikrotik já foi provisionado: as VLANs e IPs atuais serão mantidos.")
    else:
        usadas = redes_em_uso(estado, redes_servidor)
        infra = escolher_infra(usadas, bloco)
        cgnat = escolher_cgnat(clientes, usadas)
        subredes = infra.subnets(new_prefix=24)
        ocupadas = {v["id"] for v in estado.vlans}
        vlans = []
        for nome, preferida, desc, com_ip in SERVICOS:
            vid = preferida
            while vid in ocupadas:
                vid += 1
            if vid > 4094:
                raise ErroPlano("Não há VLAN livre.")
            if vid != preferida:
                avisos.append(f"VLAN {preferida} já existe; {nome} vai usar a {vid}.")
            ocupadas.add(vid)
            vlans.append(Vlan(nome, vid, desc, next(subredes) if com_ip else None))
        comunidade = comunidade or "prov-" + secrets.token_hex(8)
        if trunk and trunk not in [i["nome"] for i in trunks(estado)]:
            raise ErroPlano("A interface escolhida não pode receber VLANs.")
        comandos = _comandos(estado, vlans, cgnat, comunidade, ip_servidor, trunk) if trunk else []

    if trunk in estado.bridges_filtrando:
        avisos.append(f"{trunk} usa vlan-filtering: libere as VLANs em /interface bridge vlan "
                      "(esta ferramenta não altera essa tabela).")
    if estado.snmp_ativo and estado.comunidades.get("public"):
        avisos.append("A comunidade SNMP 'public' já está ativa neste Mikrotik. Não vou alterá-la, "
                      "mas recomendo restringir.")
    if ipaddress.ip_address(ip_servidor).is_global:
        avisos.append("O servidor tem IP público: Zabbix (8080) e Grafana (3000) ficarão expostos "
                      "à internet. Restrinja essas portas no firewall de borda.")
    redes_dns = [v.rede for v in vlans if v.rede] + [cgnat] + list(publicos)
    redes_dns.append(ipaddress.ip_network(ip_servidor))
    return Plano(vlans, cgnat, comunidade, comandos, redes_dns, avisos, trunk, bool(anterior))


def _comandos(estado, vlans, cgnat, comunidade, ip_servidor, trunk):
    cmds = []
    for v in vlans:
        cmds.append(Comando(
            f"VLAN {v.id} ({v.nome})",
            f"/interface vlan add name={aspas(v.interface)} vlan-id={v.id} "
            f"interface={aspas(trunk)} comment={aspas(MARCA + v.nome)}",
            f"/interface vlan remove [find comment={aspas(MARCA + v.nome)}]"))
        if v.rede:
            cmds.append(Comando(
                f"IP {v.gateway}/{v.rede.prefixlen} em {v.interface}",
                f"/ip address add address={v.gateway}/{v.rede.prefixlen} "
                f"interface={aspas(v.interface)} comment={aspas(MARCA + v.nome)}",
                f"/ip address remove [find comment={aspas(MARCA + v.nome)}]"))
    # .1 fica livre para ser o local-address do perfil PPPoE
    ini, fim = cgnat.network_address + 2, cgnat.broadcast_address - 1
    cmds.append(Comando(
        f"Pool de clientes {ini}-{fim}",
        f"/ip pool add name=pool-clientes-cgnat ranges={ini}-{fim}",
        "/ip pool remove [find name=pool-clientes-cgnat]"))
    cmds.append(Comando(
        f"Comunidade SNMP só para {ip_servidor}",
        f"/snmp community add name={aspas(comunidade)} addresses={ip_servidor}/32 "
        "read-access=yes write-access=no",
        f"/snmp community remove [find name={aspas(comunidade)}]"))
    if not estado.snmp_ativo:
        if estado.comunidades.get("public"):
            cmds.append(Comando(
                "Bloquear a comunidade padrão 'public'",
                '/snmp community set [find name="public"] read-access=no',
                '/snmp community set [find name="public"] read-access=yes'))
        cmds.append(Comando("Ativar SNMP", "/snmp set enabled=yes", "/snmp set enabled=no"))
    return cmds
