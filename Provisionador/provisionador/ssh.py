"""Conexao SSH com a chave do host conferida entre a analise e a aplicacao."""
import base64
import hashlib
import paramiko


class ErroSSH(RuntimeError):
    pass


def digital(chave):
    d = base64.b64encode(hashlib.sha256(chave.asbytes()).digest()).decode().rstrip("=")
    return f"SHA256:{d}"


class _Conferir(paramiko.MissingHostKeyPolicy):
    def __init__(self, esperada):
        self.esperada = esperada

    def missing_host_key(self, client, hostname, key):
        if self.esperada and digital(key) != self.esperada:
            raise ErroSSH(f"A chave SSH de {hostname} mudou desde a análise. Abortado por segurança.")


def conectar(host, porta, usuario, senha, esperada=None):
    c = paramiko.SSHClient()
    c.set_missing_host_key_policy(_Conferir(esperada))
    try:
        c.connect(host, port=porta, username=usuario, password=senha, timeout=10,
                  banner_timeout=15, auth_timeout=15, look_for_keys=False, allow_agent=False)
    except ErroSSH:
        c.close()
        raise
    except paramiko.AuthenticationException:
        c.close()
        raise ErroSSH(f"Usuário ou senha recusados por {host}.")
    except (paramiko.SSHException, OSError) as e:
        c.close()
        raise ErroSSH(f"Não consegui conectar em {host}:{porta} ({e}).")
    c.get_transport().set_keepalive(30)
    return c, digital(c.get_transport().get_remote_server_key())
