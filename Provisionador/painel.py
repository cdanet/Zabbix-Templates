"""Painel da consultoria: clientes, acessos, cobrancas, chamados e agenda."""
import ipaddress
import re
import secrets
import threading
import time
from datetime import date, datetime, timedelta

from flask import (Blueprint, abort, current_app, flash, g, jsonify, redirect, render_template,
                   request, session, url_for)

from provisionador import banco
from provisionador.cofre import Cofre, ErroCofre

bp = Blueprint("painel", __name__)
cofre = Cofre()
trava_login = threading.Lock()
TIPOS = {"mikrotik": "Mikrotik", "servidor": "Servidor", "olt": "OLT", "web": "Página web", "outro": "Outro"}
PRIORIDADES = {"alta": "Alta", "normal": "Normal", "baixa": "Baixa"}
SITUACOES = {"aberto": "Aberto", "andamento": "Em andamento", "aguardando": "Aguardando cliente",
             "fechado": "Fechado"}


def db():
    if "db" not in g:
        g.db = banco.conectar(current_app.config["BANCO"])
    return g.db


@bp.app_context_processor
def _contexto():
    return dict(TIPOS=TIPOS, PRIORIDADES=PRIORIDADES, SITUACOES=SITUACOES, hoje=date.today().isoformat())


bp.add_app_template_filter(banco.reais, "reais")


@bp.app_template_filter("dia")
def _dia(iso):
    return f"{iso[8:10]}/{iso[5:7]}/{iso[:4]}{iso[10:]}" if iso else ""


@bp.before_app_request
def exigir_login():
    if request.routing_exception or request.endpoint in ("painel.entrar", "static"):
        return None
    if not cofre.aberto or not session.get("dentro"):
        return redirect(url_for("painel.entrar"))
    return None


@bp.teardown_app_request
def _fechar(_):
    if "db" in g:
        g.pop("db").close()


@bp.route("/entrar", methods=["GET", "POST"])
def entrar():
    novo, erro = not Cofre.existe(db()), None
    if request.method == "POST":
        senha = request.form.get("senha", "")
        try:
            with trava_login:  # uma tentativa por vez, com espera em caso de erro
                if novo:
                    if senha != request.form.get("repetir"):
                        raise ErroCofre("As senhas não são iguais.")
                    cofre.criar(db(), senha)
                    db().commit()
                else:
                    try:
                        cofre.abrir(db(), senha)
                    except ErroCofre:
                        time.sleep(1)
                        raise
            session.clear()
            session.update(dentro=True, csrf=secrets.token_urlsafe(24))
            return redirect(url_for("painel.inicio"))
        except ErroCofre as e:
            erro = str(e)
    return render_template("entrar.html", novo=novo, erro=erro), 400 if erro else 200


@bp.post("/sair")
def sair():
    session.clear()
    return redirect(url_for("painel.entrar"))


@bp.route("/senha-mestra", methods=["GET", "POST"])
def senha_mestra():
    if request.method == "POST":
        f = request.form
        try:
            if f.get("nova") != f.get("repetir"):
                raise ErroCofre("As senhas novas não são iguais.")
            cofre.trocar(db(), f.get("atual", ""), f.get("nova", ""))
            db().commit()
            flash("Senha mestra trocada.")
            return redirect(url_for("painel.inicio"))
        except ErroCofre as e:
            flash(str(e), "erro")
    return render_template("senha_mestra.html")


# ---------- leitura de formulario ----------
class Invalido(ValueError):
    pass


def texto(nome, rotulo=None, limite=200):
    v = request.form.get(nome, "").strip()
    if rotulo and not v:
        raise Invalido(f"Preencha: {rotulo}.")
    if len(v) > limite:
        raise Invalido(f"Texto longo demais (máximo {limite} caracteres).")
    return v


def inteiro(nome, rotulo, minimo, maximo):
    v = request.form.get(nome, "").strip()
    if not re.fullmatch(r"[0-9]{1,9}", v) or not minimo <= int(v) <= maximo:
        raise Invalido(f"{rotulo}: use um número de {minimo} a {maximo}.")
    return int(v)


def data(nome, rotulo):
    try:
        return date.fromisoformat(request.form.get(nome, "")).isoformat()
    except ValueError:
        raise Invalido(f"{rotulo}: data inválida.")


def dinheiro(nome):
    try:
        return banco.centavos(request.form.get(nome, "") or "0")
    except ValueError as e:
        raise Invalido(str(e))


def escolha(nome, opcoes):
    v = request.form.get(nome, "")
    if v not in opcoes:
        raise Invalido("Opção inválida.")
    return v


@bp.errorhandler(Invalido)
def _invalido(e):
    return render_template("invalido.html", erro=str(e)), 400


def um(tabela, id_):
    r = db().execute(f"SELECT * FROM {tabela} WHERE id=?", (id_,)).fetchone()  # tabela e fixa no codigo
    return r or abort(404)


def voltar(padrao):
    # so caminhos locais, para o campo nao virar redirecionamento externo
    v = request.form.get("volta", "")
    return redirect(v if re.fullmatch(r"/(?!/)[\w/?=&-]*", v) else padrao)


# ---------- inicio ----------
@bp.get("/")
def inicio():
    banco.gerar_mensalidades(db())
    hoje = date.today()
    atrasados, grade = banco.agenda(db(), hoje, 7)
    n = db().execute(
        "SELECT (SELECT count(*) FROM clientes WHERE ativo=1) clientes,"
        "(SELECT count(*) FROM chamados WHERE situacao<>'fechado') chamados,"
        "(SELECT coalesce(sum(valor),0) FROM cobrancas WHERE pago_em IS NULL AND cancelada=0 AND vencimento<?) atrasado,"
        "(SELECT coalesce(sum(valor),0) FROM cobrancas WHERE substr(pago_em,1,7)=?) recebido",
        (hoje.isoformat(), hoje.isoformat()[:7])).fetchone()
    return render_template("painel.html", n=n, atrasados=atrasados, grade=grade,
                           chamados=listar_chamados("h.situacao<>'fechado'")[:8])


# ---------- clientes ----------
@bp.get("/clientes")
def clientes():
    banco.gerar_mensalidades(db())
    r = db().execute(
        "SELECT c.*, (SELECT count(*) FROM chamados h WHERE h.cliente_id=c.id AND h.situacao<>'fechado') abertos,"
        "(SELECT coalesce(sum(valor),0) FROM cobrancas p WHERE p.cliente_id=c.id AND p.pago_em IS NULL "
        " AND p.cancelada=0 AND p.vencimento<?) devendo FROM clientes c ORDER BY c.ativo DESC, c.nome COLLATE NOCASE",
        (date.today().isoformat(),)).fetchall()
    return render_template("clientes.html", clientes=r)


@bp.route("/clientes/novo", methods=["GET", "POST"])
@bp.route("/clientes/<int:cid>/editar", methods=["GET", "POST"])
def editar_cliente(cid=None):
    atual = um("clientes", cid) if cid else None
    if request.method == "GET":
        return render_template("cliente_form.html", c=atual)
    d = dict(nome=texto("nome", "nome"), documento=texto("documento"), contato=texto("contato"),
             telefone=texto("telefone"), email=texto("email"),
             assinantes=inteiro("assinantes", "Assinantes", 1, 100000), publicos=texto("publicos"),
             mensalidade=dinheiro("mensalidade"), dia_vencimento=inteiro("dia_vencimento", "Vencimento", 1, 31),
             ativo=1 if not atual or request.form.get("ativo") else 0,
             observacoes=texto("observacoes", limite=5000))
    # cliente novo, reativado ou que passou a ter mensalidade: sem cobranca retroativa
    mes = banco.primeiro_mes(d["dia_vencimento"])
    parado = not atual or not atual["ativo"] or not atual["mensalidade"]
    d["cobrar_desde"] = max(mes, atual["cobrar_desde"]) if atual and parado else \
        (atual["cobrar_desde"] if atual else mes)
    if cid:
        db().execute(f"UPDATE clientes SET {','.join(k + '=:' + k for k in d)} WHERE id=:id", {**d, "id": cid})
    else:
        cid = db().execute(f"INSERT INTO clientes({','.join(d)}) VALUES ({','.join(':' + k for k in d)})", d).lastrowid
    db().commit()
    flash("Cliente salvo.")
    return redirect(url_for("painel.cliente", cid=cid))


@bp.get("/clientes/<int:cid>")
def cliente(cid):
    c = um("clientes", cid)
    banco.gerar_mensalidades(db())
    return render_template(
        "cliente.html", c=c,
        acessos=db().execute("SELECT * FROM acessos WHERE cliente_id=? ORDER BY tipo, nome", (cid,)).fetchall(),
        cobrancas=listar_cobrancas("p.cliente_id=?", (cid,)),
        chamados=listar_chamados("h.cliente_id=?", (cid,)))


# ---------- acessos ----------
@bp.route("/clientes/<int:cid>/acessos/novo", methods=["GET", "POST"])
@bp.route("/clientes/<int:cid>/acessos/<int:aid>", methods=["GET", "POST"])
def editar_acesso(cid, aid=None):
    c = um("clientes", cid)
    a = um("acessos", aid) if aid else None
    if a and a["cliente_id"] != cid:
        abort(404)
    if request.method == "GET":
        return render_template("acesso_form.html", c=c, a=a)
    tipo, nome, endereco = escolha("tipo", TIPOS), texto("nome", "nome"), texto("endereco", "endereço")
    if tipo in ("mikrotik", "servidor"):
        try:
            ipaddress.IPv4Address(endereco)
        except ValueError:
            raise Invalido("Para Mikrotik e servidor, informe o endereço IPv4.")
    porta = inteiro("porta", "Porta", 1, 65535) if request.form.get("porta") else None
    senha = request.form.get("senha", "")
    cifrada = cofre.cifrar(senha) if senha else (a["senha"] if a else None)
    v = (tipo, nome, endereco, porta, texto("usuario"), cifrada)
    if a:
        db().execute("UPDATE acessos SET tipo=?,nome=?,endereco=?,porta=?,usuario=?,senha=? WHERE id=?", v + (aid,))
    else:
        db().execute("INSERT INTO acessos(tipo,nome,endereco,porta,usuario,senha,cliente_id) VALUES (?,?,?,?,?,?,?)",
                     v + (cid,))
    db().commit()
    flash("Acesso salvo.")
    return redirect(url_for("painel.cliente", cid=cid))


@bp.post("/acessos/<int:aid>/senha")
def ver_senha(aid):
    return jsonify(senha=cofre.decifrar(um("acessos", aid)["senha"]))


@bp.post("/acessos/<int:aid>/excluir")
def excluir_acesso(aid):
    a = um("acessos", aid)
    db().execute("DELETE FROM acessos WHERE id=?", (aid,))
    db().commit()
    flash("Acesso excluído.")
    return redirect(url_for("painel.cliente", cid=a["cliente_id"]))


# ---------- cobrancas ----------
def listar_cobrancas(filtro, args=()):
    return db().execute("SELECT p.*, c.nome cliente FROM cobrancas p JOIN clientes c ON c.id=p.cliente_id "
                        f"WHERE {filtro} ORDER BY p.vencimento DESC, p.id DESC", args).fetchall()


@bp.get("/cobrancas")
def cobrancas():
    banco.gerar_mensalidades(db())
    mes = request.args.get("mes", "")
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", mes):
        mes = date.today().isoformat()[:7]
    do_mes = listar_cobrancas("substr(p.vencimento,1,7)=?", (mes,))
    validas = [p for p in do_mes if not p["cancelada"]]
    return render_template(
        "cobrancas.html", mes=mes, do_mes=do_mes, total=sum(p["valor"] for p in validas),
        pago=sum(p["valor"] for p in validas if p["pago_em"]),
        antigas=listar_cobrancas("p.pago_em IS NULL AND p.cancelada=0 AND p.vencimento<? AND substr(p.vencimento,1,7)<>?",
                                 (date.today().isoformat(), mes)),
        clientes=ativos())


def ativos():
    return db().execute("SELECT id, nome FROM clientes WHERE ativo=1 ORDER BY nome COLLATE NOCASE").fetchall()


@bp.post("/cobrancas")
def nova_cobranca():
    c, valor = um("clientes", inteiro("cliente_id", "Cliente", 1, 10**9)), dinheiro("valor")
    if not valor:
        raise Invalido("Informe o valor da cobrança.")
    db().execute("INSERT INTO cobrancas(cliente_id,descricao,valor,vencimento) VALUES (?,?,?,?)",
                 (c["id"], texto("descricao", "descrição"), valor, data("vencimento", "Vencimento")))
    db().commit()
    flash("Cobrança criada.")
    return voltar(url_for("painel.cobrancas"))


@bp.post("/cobrancas/<int:pid>/<acao>")
def mudar_cobranca(pid, acao):
    um("cobrancas", pid)
    if acao == "pagar":
        db().execute("UPDATE cobrancas SET pago_em=?, cancelada=0 WHERE id=?", (data("pago_em", "Pagamento"), pid))
    elif acao == "cancelar":
        db().execute("UPDATE cobrancas SET cancelada=1 WHERE id=? AND pago_em IS NULL", (pid,))
    elif acao == "reabrir":
        db().execute("UPDATE cobrancas SET pago_em=NULL, cancelada=0 WHERE id=?", (pid,))
    else:
        abort(404)
    db().commit()
    return voltar(url_for("painel.cobrancas"))


# ---------- chamados ----------
def listar_chamados(filtro, args=()):
    return db().execute(
        "SELECT h.*, c.nome cliente FROM chamados h JOIN clientes c ON c.id=h.cliente_id "
        f"WHERE {filtro} ORDER BY h.situacao='fechado', CASE h.prioridade WHEN 'alta' THEN 0 WHEN 'normal' THEN 1 ELSE 2 END,"
        " h.aberto_em", args).fetchall()


def agora():
    return datetime.now().strftime("%Y-%m-%d %H:%M")


@bp.get("/chamados")
def chamados():
    todos = request.args.get("todos") == "1"
    return render_template("chamados.html", todos=todos, clientes=ativos(),
                           cliente_id=request.args.get("cliente", type=int),
                           chamados=listar_chamados("1" if todos else "h.situacao<>'fechado'"))


@bp.post("/chamados")
def novo_chamado():
    c = um("clientes", inteiro("cliente_id", "Cliente", 1, 10**9))
    hid = db().execute("INSERT INTO chamados(cliente_id,titulo,prioridade,aberto_em) VALUES (?,?,?,?)",
                       (c["id"], texto("titulo", "título"), escolha("prioridade", PRIORIDADES), agora())).lastrowid
    descricao = texto("descricao", limite=5000)
    if descricao:
        db().execute("INSERT INTO notas(chamado_id,texto,criada_em) VALUES (?,?,?)", (hid, descricao, agora()))
    db().commit()
    return redirect(url_for("painel.chamado", hid=hid))


@bp.route("/chamados/<int:hid>", methods=["GET", "POST"])
def chamado(hid):
    h = um("chamados", hid)
    if request.method == "POST":
        nota, sit = texto("nota", limite=5000), escolha("situacao", SITUACOES)
        fechado = (h["fechado_em"] or agora()) if sit == "fechado" else None
        db().execute("UPDATE chamados SET situacao=?, prioridade=?, fechado_em=? WHERE id=?",
                     (sit, escolha("prioridade", PRIORIDADES), fechado, hid))
        if nota:
            db().execute("INSERT INTO notas(chamado_id,texto,criada_em) VALUES (?,?,?)", (hid, nota, agora()))
        db().commit()
        flash("Chamado atualizado.")
        return redirect(url_for("painel.chamado", hid=hid))
    return render_template(
        "chamado.html", h=h, c=um("clientes", h["cliente_id"]),
        notas=db().execute("SELECT * FROM notas WHERE chamado_id=? ORDER BY id", (hid,)).fetchall(),
        visitas=db().execute("SELECT * FROM eventos WHERE chamado_id=? ORDER BY dia, hora", (hid,)).fetchall())


# ---------- agenda ----------
@bp.get("/agenda")
def agenda():
    banco.gerar_mensalidades(db())
    try:
        d = date.fromisoformat(request.args.get("dia", ""))
        inicio_ = d - timedelta(days=d.weekday())
        ant, prox = inicio_ - timedelta(days=7), inicio_ + timedelta(days=7)
    except (ValueError, OverflowError):
        d = date.today()
        inicio_ = d - timedelta(days=d.weekday())
        ant, prox = inicio_ - timedelta(days=7), inicio_ + timedelta(days=7)
    atrasados, grade = banco.agenda(db(), inicio_, 7)
    return render_template("agenda.html", atrasados=atrasados, grade=grade, ant=ant, prox=prox, clientes=ativos())


@bp.post("/agenda")
def novo_evento():
    cid = um("clientes", inteiro("cliente_id", "Cliente", 1, 10**9))["id"] if request.form.get("cliente_id") else None
    hid = None
    if request.form.get("chamado_id"):
        h = um("chamados", inteiro("chamado_id", "Chamado", 1, 10**9))
        hid, cid = h["id"], h["cliente_id"]
    hora = texto("hora")
    if hora and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", hora):
        raise Invalido("Hora inválida.")
    dia = data("dia", "Dia")
    db().execute("INSERT INTO eventos(cliente_id,chamado_id,titulo,dia,hora) VALUES (?,?,?,?,?)",
                 (cid, hid, texto("titulo", "título"), dia, hora))
    db().commit()
    flash("Compromisso agendado.")
    return voltar(url_for("painel.agenda", dia=dia))


@bp.post("/agenda/<int:eid>/<acao>")
def mudar_evento(eid, acao):
    um("eventos", eid)
    if acao == "feito":
        db().execute("UPDATE eventos SET feito=1-feito WHERE id=?", (eid,))
    elif acao == "excluir":
        db().execute("DELETE FROM eventos WHERE id=?", (eid,))
    else:
        abort(404)
    db().commit()
    return voltar(url_for("painel.agenda"))


# ---------- ligacao com o provisionador ----------
def formulario_provisionar(cid):
    """Preenche a tela de instalacao com o cadastro; a senha nunca vai para o HTML."""
    c = um("clientes", cid)
    f = dict(cliente_id=c["id"], cliente=c["nome"], clientes=c["assinantes"], publicos=c["publicos"])
    for eq, tipo in (("mk", "mikrotik"), ("srv", "servidor")):
        a = db().execute("SELECT * FROM acessos WHERE cliente_id=? AND tipo=? ORDER BY id", (cid, tipo)).fetchone()
        if a:
            f.update({f"{eq}_ip": a["endereco"], f"{eq}_porta": a["porta"] or 22, f"{eq}_usuario": a["usuario"],
                      f"{eq}_guardada": bool(a["senha"])})
    return f


def senha_guardada(cid, tipo, d):
    """So devolve a senha para o mesmo endereco, porta e usuario em que ela foi cadastrada."""
    a = db().execute("SELECT senha FROM acessos WHERE cliente_id=? AND tipo=? AND endereco=? AND coalesce(porta,22)=? "
                     "AND usuario=? AND senha IS NOT NULL ORDER BY id",
                     (cid, tipo, d["host"], d["porta"], d["usuario"])).fetchone()
    return cofre.decifrar(a["senha"]) if a else ""
