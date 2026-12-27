#!/usr/bin/env python3
"""Tela web do Provisionador. Roda no computador do tecnico, so em localhost."""
import ipaddress
import os
import re
import secrets
import threading
import time
import unicodedata
from pathlib import Path

from flask import Flask, abort, jsonify, redirect, render_template, request, session, url_for

import painel
from provisionador import banco, monitoramento, plano as pl
from provisionador.mikrotik import ErroMikrotik, Mikrotik
from provisionador.servidor import ErroServidor, Servidor
from provisionador.ssh import ErroSSH

CLIENTES = Path(os.environ.get("PROVISIONADOR_DADOS", Path(__file__).parent / "clientes"))
VALIDADE = 3600  # credenciais somem da memoria apos 1 h sem aplicar

app = Flask(__name__)
app.secret_key = secrets.token_bytes(32)
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Strict",
                  MAX_CONTENT_LENGTH=64 * 1024, TRUSTED_HOSTS=["127.0.0.1", "localhost"],
                  BANCO=CLIENTES / "painel.db")
trabalhos = {}
trava = threading.Lock()


class ErroFormulario(ValueError):
    pass


class Trabalho:
    def __init__(self, dados):
        self.id = secrets.token_urlsafe(16)
        self.criado = time.time()
        self.dados = dados
        self.situacao = "analisado"
        self.linhas = []
        self.avisos_finais = []
        self.acessos = []

    def log(self, texto):
        self.linhas.append(f"{time.strftime('%H:%M:%S')} {texto}")


@app.before_request
def protecao():
    session.setdefault("csrf", secrets.token_urlsafe(24))
    if request.method == "POST" and not secrets.compare_digest(
            request.form.get("csrf", ""), session["csrf"]):
        abort(403)
    with trava:
        for k in [k for k, t in trabalhos.items()
                  if t.situacao == "analisado" and time.time() - t.criado > VALIDADE]:
            del trabalhos[k]


app.register_blueprint(painel.bp)


@app.after_request
def cabecalhos(r):
    r.headers["Cache-Control"] = "no-store"
    r.headers["X-Frame-Options"] = "DENY"
    return r


def slug(nome):
    s = unicodedata.normalize("NFKD", nome).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:50]


def ler_formulario(f):
    d = {"cliente": f.get("cliente", "").strip()}
    d["slug"] = slug(d["cliente"])
    if not d["slug"]:
        raise ErroFormulario("Informe o nome do cliente.")
    for eq, rotulo in (("mk", "Mikrotik"), ("srv", "servidor")):
        try:
            ip = ipaddress.IPv4Address(f.get(f"{eq}_ip", "").strip())
        except ValueError:
            raise ErroFormulario(f"IP do {rotulo} inválido.")
        porta = f.get(f"{eq}_porta", "22")
        if not porta.isdigit() or not 0 < int(porta) < 65536:
            raise ErroFormulario(f"Porta SSH do {rotulo} inválida.")
        usuario = f.get(f"{eq}_usuario", "").strip()
        if not usuario:
            raise ErroFormulario(f"Informe o usuário do {rotulo}.")
        d[eq] = dict(host=str(ip), porta=int(porta), usuario=usuario, senha=f.get(f"{eq}_senha", ""))
    qtd = f.get("clientes", "")
    if not qtd.isdigit() or not 1 <= int(qtd) <= 100000:
        raise ErroFormulario("Quantidade de clientes deve ficar entre 1 e 100000.")
    d["clientes"] = int(qtd)
    d["bloco"] = f.get("bloco", "").strip() or None
    d["publicos"] = []
    for p in re.split(r"[,;\s]+", f.get("publicos", "").strip()):
        if not p:
            continue
        try:
            rede = ipaddress.IPv4Network(p)
        except ValueError:
            raise ErroFormulario(f"Bloco público inválido: {p}")
        if rede.prefixlen < 16:
            raise ErroFormulario(f"Bloco público grande demais: {p}. Isso abriria o DNS para terceiros.")
        d["publicos"].append(rede)
    return d


def montar_plano(t, trunk):
    d = t.dados
    t.plano = pl.montar(t.estado, d["srv"]["host"], d["clientes"], d["bloco"], d["publicos"],
                        t.redes_servidor, trunk, getattr(t, "comunidade", None))
    t.comunidade = t.plano.comunidade


@app.get("/provisionar")
def inicio():
    cid = request.args.get("cliente", type=int)
    return render_template("inicio.html", f=painel.formulario_provisionar(cid) if cid else {}, erro=None)


@app.post("/analisar")
def analisar():
    try:
        t = Trabalho(ler_formulario(request.form))
        t.cliente_id = None
        if request.form.get("cliente_id", "").isdigit():
            t.cliente_id = painel.um("clientes", int(request.form["cliente_id"]))["id"]
            for eq, tipo in (("mk", "mikrotik"), ("srv", "servidor")):
                t.dados[eq]["senha"] = t.dados[eq]["senha"] or painel.senha_guardada(t.cliente_id, tipo, t.dados[eq])
        with Mikrotik(**t.dados["mk"]) as mk:
            t.dados["mk"]["esperada"] = mk.digital
            t.estado = mk.estado()
        with Servidor(**t.dados["srv"]) as srv:
            t.dados["srv"]["esperada"] = srv.digital
            t.sistema, t.redes_servidor, t.problemas = srv.analisar()
        montar_plano(t, "")
    except (ErroFormulario, pl.ErroPlano, ErroSSH, ErroMikrotik, ErroServidor) as e:
        campos = {k: v for k, v in request.form.items() if not k.endswith("_senha")}
        if campos.get("cliente_id", "").isdigit():
            campos = {**painel.formulario_provisionar(int(campos["cliente_id"])), **campos}
        return render_template("inicio.html", f=campos, erro=str(e)), 400
    with trava:
        trabalhos[t.id] = t
    return redirect(url_for("ver_plano", tid=t.id))


def buscar(tid):
    return trabalhos.get(tid) or abort(404)


@app.get("/plano/<tid>")
def ver_plano(tid):
    t = buscar(tid)
    if t.situacao != "analisado":
        return redirect(url_for("andamento", tid=tid))
    erro = None
    try:
        montar_plano(t, request.args.get("trunk", ""))
    except pl.ErroPlano as e:
        erro = str(e)
    return render_template("plano.html", t=t, p=t.plano, erro=erro, trunks=pl.trunks(t.estado))


@app.post("/aplicar/<tid>")
def aplicar(tid):
    t = buscar(tid)
    with trava:
        # confere que o plano aplicado e exatamente o que estava na tela
        if t.situacao != "analisado" or t.problemas or not t.plano.trunk \
                or request.form.get("trunk") != t.plano.trunk:
            abort(409)
        t.situacao = "executando"
    threading.Thread(target=executar, args=(t,), daemon=True).start()
    return redirect(url_for("andamento", tid=tid))


@app.get("/andamento/<tid>")
def andamento(tid):
    return render_template("andamento.html", t=buscar(tid))


@app.get("/andamento/<tid>.json")
def andamento_json(tid):
    t = buscar(tid)
    return jsonify(situacao=t.situacao, linhas=t.linhas, avisos=t.avisos_finais, acessos=t.acessos)


def salvar(pasta, nome, texto):
    fd = os.open(pasta / nome, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(texto)


def guardar_acessos(t):
    """Leva os enderecos e senhas gerados para o cadastro do cliente."""
    if not t.cliente_id:
        return
    try:
        db = banco.conectar(app.config["BANCO"])
        try:
            for a in t.acessos:
                banco.guardar_acesso(db, painel.cofre, t.cliente_id, "web" if a["usuario"] else "outro",
                                     a["nome"], a["url"], None, a["usuario"], a["senha"])
        finally:
            db.close()
        t.log("Acessos salvos no cadastro do cliente")
    except Exception as e:
        t.avisos_finais.append(f"Não consegui salvar os acessos no cadastro: {e}. Anote-os abaixo.")


def executar(t):
    d, p = t.dados, t.plano
    try:
        pasta = CLIENTES / d["slug"] / time.strftime("%Y%m%d-%H%M%S")
        pasta.mkdir(parents=True, mode=0o700)
        # O servidor vem primeiro: se falhar, o Mikrotik em producao nem e tocado.
        with Servidor(**d["srv"]) as srv:
            t.log("Servidor: instalando os serviços (pode levar alguns minutos)")
            senhas = srv.instalar(p.redes_dns, t.log)
            ip = srv.host
            t.acessos = [
                dict(nome="Zabbix", url=f"http://{ip}:8080", usuario="Admin", senha=senhas["ZABBIX_ADMIN_PASSWORD"]),
                dict(nome="Grafana", url=f"http://{ip}:3000", usuario="admin", senha=senhas["GRAFANA_ADMIN_PASSWORD"]),
                dict(nome="Speedtest", url=f"http://{ip}", usuario="", senha=""),
                dict(nome="DNS", url=ip, usuario="", senha=""),
            ]
            for nome, url in (("Speedtest", "http://127.0.0.1/"),
                              ("Grafana", "http://127.0.0.1:3000/api/health")):
                if srv.no_ar(url):
                    t.log(f"{nome}: respondendo")
                else:
                    t.avisos_finais.append(f"{nome} não está respondendo. Veja os logs em /opt/provedor "
                                           "com: docker compose logs")
            guardar_acessos(t)
            with Mikrotik(**d["mk"]) as mk:
                salvar(pasta, "mikrotik-antes.rsc", mk.exportar(t.estado.versao))
                t.log(f"Mikrotik: configuração atual salva em {pasta}")
                if p.comandos:
                    if mk.estado() != t.estado:
                        raise ErroMikrotik("A configuração do Mikrotik mudou desde a análise. "
                                           "Nada foi alterado nele; refaça a análise.")
                    salvar(pasta, "mikrotik-rollback.rsc",
                           "\n".join(c.desfazer for c in reversed(p.comandos)) + "\n")
                    mk.aplicar(p.comandos, t.log)
            z, hid = monitoramento.configurar_zabbix(
                srv, senhas, d["mk"]["host"], t.estado.identidade, p.comunidade, t.log)
            try:
                monitoramento.configurar_grafana(srv, senhas, t.log)
            except monitoramento.ErroAPI as e:
                t.avisos_finais.append(f"Grafana no ar, mas sem a fonte de dados do Zabbix: {e}")
            try:
                if srv.testar_dns():
                    t.log("DNS: resolvendo nomes")
                else:
                    t.avisos_finais.append("O DNS subiu, mas não resolveu registro.br. "
                                           "Confira se a saída na porta 53 está liberada.")
            except ErroServidor as e:
                t.avisos_finais.append(f"Teste do DNS falhou: {e}")
            t.log("Zabbix: aguardando a primeira resposta SNMP do Mikrotik")
            if monitoramento.snmp_respondeu(z, hid):
                t.log("Zabbix: Mikrotik respondendo por SNMP")
            else:
                t.avisos_finais.append("O Mikrotik ainda não respondeu ao SNMP. Confira se o firewall "
                                       f"dele aceita UDP 161 vindo de {ip}.")
        salvar(pasta, "relatorio.md", render_template_texto(t))
        t.log(f"Relatório salvo em {pasta}")
        t.situacao = "concluido"
    except Exception as e:
        t.log(f"ERRO: {e}")
        t.situacao = "erro"
    finally:
        d["mk"]["senha"] = d["srv"]["senha"] = ""


def render_template_texto(t):
    with app.app_context():
        return render_template("relatorio.md", t=t, p=t.plano, data=time.strftime("%d/%m/%Y %H:%M"))


if __name__ == "__main__":
    print("Abra http://127.0.0.1:5000 no navegador")
    app.run(host="127.0.0.1", port=5000, threaded=True)
