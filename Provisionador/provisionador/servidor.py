import ipaddress
import json
import posixpath
import shlex
import time
from pathlib import Path
from .ssh import conectar

STACK = Path(__file__).resolve().parent.parent / "stack"
DESTINO = "/opt/provedor"
PORTAS = {53: "DNS", 80: "Speedtest", 3000: "Grafana", 8080: "Zabbix"}


class ErroServidor(RuntimeError):
    pass


class Servidor:
    def __init__(self, host, porta, usuario, senha, esperada=None):
        self.host, self.usuario, self.senha = host, usuario, senha
        self.ssh, self.digital = conectar(host, porta, usuario, senha, esperada)
        self.sftp = self.ssh.open_sftp()
        self.tmp = self.rodar("mktemp -d /tmp/provisionador.XXXXXXXX").strip()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        try:
            self.rodar(f"rm -rf -- {shlex.quote(self.tmp)}")
        except Exception:
            pass
        self.ssh.close()

    def rodar(self, comando, root=False, log=None, entrada="", timeout=120):
        if root and self.usuario != "root":
            comando = f"sudo -S -p '' {comando}"
            entrada = self.senha + "\n" + entrada
        stdin, out, _ = self.ssh.exec_command(comando, timeout=timeout)
        out.channel.set_combine_stderr(True)
        stdin.write(entrada)
        stdin.channel.shutdown_write()
        linhas = []
        for linha in out:
            linhas.append(linha)
            if log:
                log("  " + linha.rstrip())
        if out.channel.recv_exit_status() != 0:
            raise ErroServidor("Falha no servidor: " + "".join(linhas[-8:]).strip()[-800:])
        return "".join(linhas)

    def analisar(self):
        """So leitura. Devolve (sistema, redes locais, problemas)."""
        problemas = []
        so = dict(l.split("=", 1) for l in self.rodar("cat /etc/os-release").splitlines() if "=" in l)
        nome = so.get("PRETTY_NAME", "?").strip('"')
        if so.get("ID", "").strip('"') not in ("debian", "ubuntu"):
            problemas.append(f"Sistema não suportado: {nome}. Use Debian ou Ubuntu.")
        try:
            if self.rodar("id -u", root=True).strip() != "0":
                problemas.append("O usuário do servidor não consegue virar root.")
        except ErroServidor:
            problemas.append("O usuário do servidor precisa ser root ou ter sudo.")
            return nome, [], problemas
        redes, ips = [], set()
        for l in self.rodar("ip -4 -o addr show scope global").splitlines():
            iface = ipaddress.ip_interface(l.split()[3])
            redes.append(iface.network)
            ips.add(str(iface.ip))
        if self.host not in ips:
            problemas.append(f"{self.host} não está configurado no servidor (há NAT no caminho?). "
                             "Informe o IP real da máquina.")
        instalado = self.rodar(f"test -f {DESTINO}/docker-compose.yml && echo sim || echo nao",
                               root=False).strip() == "sim"
        if not instalado:
            for l in self.rodar("ss -Hltun").splitlines():
                local = l.split()[4]
                end, porta = local.rsplit(":", 1)
                end = end.strip("[]").split("%")[0]
                if not porta.isdigit() or int(porta) not in PORTAS:
                    continue
                if end in ("0.0.0.0", "*", "::", self.host) or (int(porta) != 53 and ":" not in end):
                    aviso = f"Porta {porta} ({PORTAS[int(porta)]}) já está em uso no servidor."
                    if aviso not in problemas:
                        problemas.append(aviso)
        return nome, redes, problemas

    def enviar(self, nome, conteudo):
        caminho = posixpath.join(self.tmp, nome)
        with self.sftp.open(caminho, "wb") as f:
            f.write(conteudo if isinstance(conteudo, bytes) else conteudo.encode())
        self.sftp.chmod(caminho, 0o600)
        return caminho

    def instalar(self, redes_dns, log):
        conf = (STACK / "unbound/unbound.conf").read_text()
        acl = "\n".join(f"    access-control: {r} allow" for r in redes_dns)
        self.enviar("unbound.conf", conf.replace("@IP@", self.host).replace("@ACL@", acl))
        self.enviar("Dockerfile", (STACK / "unbound/Dockerfile").read_bytes())
        self.enviar("docker-compose.yml", (STACK / "docker-compose.yml").read_bytes())
        self.enviar("sem-ipv6.sh", (STACK / "speedtest/sem-ipv6.sh").read_bytes())
        script = self.enviar("install.sh", (STACK / "install.sh").read_bytes())
        self.rodar(f"bash {shlex.quote(script)}", root=True, log=log, timeout=1800)
        env = self.rodar(f"cat {DESTINO}/.env", root=True)
        return dict(l.split("=", 1) for l in env.splitlines() if "=" in l)

    def http(self, metodo, url, corpo=None, basico=None):
        """HTTP a partir do servidor; senhas vao por stdin/arquivo, nunca na linha de comando."""
        def q(s):
            return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'
        cfg = [f"url = {q(url)}", f"request = {q(metodo)}", 'write-out = "\\n%{http_code}"',
               "silent", "show-error", "max-time = 60", 'noproxy = "*"',
               'header = "Content-Type: application/json"']
        if corpo is not None:
            cfg.append(f"data-binary = {q('@' + self.enviar('corpo.json', json.dumps(corpo)))}")
        if basico:
            cfg.append(f"user = {q(':'.join(basico))}")
        saida = self.rodar("curl -K -", entrada="\n".join(cfg) + "\n")
        texto, codigo = saida.rsplit("\n", 1)
        try:
            return int(codigo), json.loads(texto) if texto.strip() else None
        except ValueError:
            return int(codigo), texto

    def no_ar(self, url, espera=60):
        fim = time.time() + espera
        while time.time() < fim:
            try:
                if self.http("GET", url)[0] == 200:
                    return True
            except ErroServidor:  # conexao recusada enquanto o servico sobe
                pass
            time.sleep(3)
        return False

    def testar_dns(self):
        return self.rodar("docker exec provedor-dns dig +short +time=5 +tries=2 "
                          f"@{self.host} registro.br A", root=True).strip()
