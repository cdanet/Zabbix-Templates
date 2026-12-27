import re
from .plano import EstadoMikrotik
from .ssh import conectar

ERRO = re.compile(r"^\s*(failure:|syntax error|expected |bad command|input does not match|"
                  r"invalid |no such item|value of|ambiguous|not enough permissions|"
                  r"unknown parameter|script error|error)", re.I | re.M)


class ErroMikrotik(RuntimeError):
    pass


def _listar(menu, campos, filtro=""):
    get = ' . "|" . '.join(f"[{menu} get $i {c}]" for c in campos)
    return f":foreach i in=[{menu} find{filtro}] do={{:put ({get})}}"


class Mikrotik:
    def __init__(self, host, porta, usuario, senha, esperada=None):
        self.ssh, self.digital = conectar(host, porta, usuario, senha, esperada)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.ssh.close()

    def rodar(self, comando, timeout=60):
        _, out, err = self.ssh.exec_command(comando, timeout=timeout)
        texto = out.read().decode("utf-8", "replace") + err.read().decode("utf-8", "replace")
        # RouterOS costuma sair com status 0 mesmo quando o comando falha
        if out.channel.recv_exit_status() > 0 or ERRO.search(texto[:500]):
            raise ErroMikrotik(f"{comando}\n{texto.strip()[:500]}")
        return texto

    def linhas(self, menu, campos, filtro=""):
        saida = self.rodar(_listar(menu, campos, filtro))
        for linha in saida.replace("\r", "").split("\n"):
            if linha.strip():
                partes = linha.split("|", len(campos) - 1)
                if len(partes) == len(campos):
                    yield [p.strip() for p in partes]

    def estado(self):
        e = EstadoMikrotik()
        e.versao = self.rodar(":put [/system resource get version]").strip()
        e.identidade = self.rodar(":put [/system identity get name]").strip()
        # interfaces dinamicas (sessoes PPPoE) ficam de fora: podem ser milhares
        e.interfaces = [dict(nome=n, tipo=t, comentario=c) for t, n, c in
                        self.linhas("/interface", ["type", "name", "comment"], " where dynamic=no")]
        e.portas_bridge = {i for i, in self.linhas("/interface bridge port", ["interface"])}
        e.bridges_filtrando = {n for f, n in self.linhas(
            "/interface bridge", ["vlan-filtering", "name"]) if f in ("true", "yes")}
        e.vlans = [dict(id=int(v), nome=n, interface=i, comentario=c) for v, n, i, c in
                   self.linhas("/interface vlan", ["vlan-id", "name", "interface", "comment"])]
        e.enderecos = [dict(endereco=a, interface=i) for a, i in self.linhas(
            "/ip address", ["address", "interface"], ' where !(interface~"^<")')]
        e.pools = [dict(nome=n, faixas=r) for n, r in self.linhas("/ip pool", ["name", "ranges"])]
        e.snmp_ativo = self.rodar(":put [/snmp get enabled]").strip() in ("true", "yes")
        e.comunidades = {n: r in ("true", "yes") for r, n in
                         self.linhas("/snmp community", ["read-access", "name"])}
        return e

    def exportar(self, versao):
        # v7 ja oculta senhas por padrao; v6 precisa do parametro
        return self.rodar("/export hide-sensitive" if versao.startswith("6") else "/export", 180)

    def aplicar(self, comandos, log):
        feitos = []
        try:
            for c in comandos:
                log(f"Mikrotik: {c.descricao}")
                # entra na lista antes: se a conexao cair, o comando pode ter sido aplicado
                feitos.append(c)
                self.rodar(c.aplicar)
        except Exception as e:
            log(f"Falhou: {e}. Desfazendo o que foi aplicado no Mikrotik...")
            pendentes = self.desfazer(feitos)
            if pendentes:
                raise ErroMikrotik("Não consegui desfazer tudo. Rode manualmente no Mikrotik:\n"
                                   + "\n".join(pendentes)) from e
            raise ErroMikrotik("Mikrotik restaurado ao estado anterior; nada ficou aplicado.") from e

    def desfazer(self, comandos):
        pendentes = []
        for c in reversed(comandos):
            try:
                self.rodar(c.desfazer)
            except Exception:
                pendentes.append(c.desfazer)
        return pendentes
