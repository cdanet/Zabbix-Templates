"""Mikrotik de mentira via SSH, com o minimo de RouterOS que a ferramenta usa.

Serve para testar o fluxo; NAO valida a sintaxe em um RouterOS real.
"""
import re
import socket
import threading
import time
import paramiko

SENHA = "teste"


class RouterOS:
    def __init__(self, falhar_em=None, host="127.0.0.1"):
        self.falhar_em = falhar_em
        self.historico = []
        self.t = {
            "/interface": [dict(type="ether", name="ether1", comment="WAN"),
                           dict(type="bridge", name="bridge1", comment="Rede")],
            "/interface bridge port": [dict(interface="ether2")],
            "/interface bridge": [{"vlan-filtering": "false", "name": "bridge1"}],
            "/interface vlan": [], "/ip pool": [],
            "/ip address": [dict(address="10.10.0.1/24", interface="ether1", comment="")],
            "/snmp community": [{"read-access": "true", "name": "public"}],
        }
        self.snmp = "false"
        self.sock = socket.create_server((host, 0))
        self.porta = self.sock.getsockname()[1]
        self.chave = paramiko.RSAKey.generate(2048)
        threading.Thread(target=self._aceitar, daemon=True).start()

    def _aceitar(self):
        while True:
            c, _ = self.sock.accept()
            tr = paramiko.Transport(c)
            tr.add_server_key(self.chave)
            tr.start_server(server=_Sessao(self))

    def executar(self, cmd):
        self.historico.append(cmd)
        if self.falhar_em and self.falhar_em in cmd:
            return "failure: falha simulada\r\n"
        if cmd == ":put [/system resource get version]":
            return "7.16.1 (stable)\r\n"
        if cmd == ":put [/system identity get name]":
            return "borda-teste\r\n"
        if cmd == ":put [/snmp get enabled]":
            return self.snmp + "\r\n"
        if cmd.startswith("/export"):
            return "# export\r\n"
        m = re.match(r"/snmp set enabled=(\w+)", cmd)
        if m:
            self.snmp = "true" if m[1] == "yes" else "false"
            return ""
        m = re.match(r":foreach i in=\[(/[a-z ]+?) find", cmd)
        if m:
            campos = re.findall(r"get \$i ([\w-]+)\]", cmd)
            return "".join("|".join(str(l.get(c, "")) for c in campos) + "\r\n" for l in self.t[m[1]])
        m = re.match(r"(/[a-z ]+?) (add|remove|set) (.*)", cmd)
        if not m or m[1] not in self.t:
            return "bad command name\r\n"
        menu, acao, resto = m.groups()
        pares = {k: v.strip('"') for k, v in re.findall(r'([\w-]+)=("[^"]*"|[^\s\]]+)', resto)}
        if acao == "add":
            pares = {k: {"yes": "true", "no": "false"}.get(v, v) for k, v in pares.items()}
            self.t[menu].append(pares)
        else:
            k, v = re.search(r'find ([\w-]+)="?([^"\]]+)', resto).groups()
            alvo = [l for l in self.t[menu] if l.get(k) == v]
            if acao == "remove":
                self.t[menu] = [l for l in self.t[menu] if l not in alvo]
            else:
                for l in alvo:
                    l["read-access"] = {"yes": "true", "no": "false"}[pares["read-access"]]
        return ""


class _Sessao(paramiko.ServerInterface):
    def __init__(self, ros):
        self.ros = ros

    def get_allowed_auths(self, u):
        return "password"

    def check_auth_password(self, u, s):
        return paramiko.AUTH_SUCCESSFUL if s == SENHA else paramiko.AUTH_FAILED

    def check_channel_request(self, tipo, cid):
        return paramiko.OPEN_SUCCEEDED

    def check_channel_exec_request(self, canal, cmd):
        def responder():
            time.sleep(0.02)  # deixa o aceite do exec sair antes do fechamento
            canal.sendall(self.ros.executar(cmd.decode()).encode())
            canal.send_exit_status(0)
            canal.close()
        threading.Thread(target=responder, daemon=True).start()
        return True
