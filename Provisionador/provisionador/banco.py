"""Banco local (SQLite) e regras de cobranca e agenda. Valores em centavos, datas ISO."""
import calendar
import os
import re
import sqlite3
from datetime import date, timedelta

ESQUEMA = """
CREATE TABLE IF NOT EXISTS cofre(id INTEGER PRIMARY KEY CHECK(id=1), sal BLOB NOT NULL, chave BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS clientes(
  id INTEGER PRIMARY KEY, nome TEXT NOT NULL, documento TEXT NOT NULL DEFAULT '',
  contato TEXT NOT NULL DEFAULT '', telefone TEXT NOT NULL DEFAULT '', email TEXT NOT NULL DEFAULT '',
  assinantes INTEGER NOT NULL DEFAULT 500, publicos TEXT NOT NULL DEFAULT '',
  mensalidade INTEGER NOT NULL DEFAULT 0, dia_vencimento INTEGER NOT NULL DEFAULT 10,
  cobrar_desde TEXT NOT NULL, ativo INTEGER NOT NULL DEFAULT 1, observacoes TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS acessos(
  id INTEGER PRIMARY KEY, cliente_id INTEGER NOT NULL REFERENCES clientes ON DELETE CASCADE,
  tipo TEXT NOT NULL, nome TEXT NOT NULL, endereco TEXT NOT NULL, porta INTEGER,
  usuario TEXT NOT NULL DEFAULT '', senha BLOB);
CREATE TABLE IF NOT EXISTS cobrancas(
  id INTEGER PRIMARY KEY, cliente_id INTEGER NOT NULL REFERENCES clientes ON DELETE CASCADE,
  mes TEXT, descricao TEXT NOT NULL, valor INTEGER NOT NULL, vencimento TEXT NOT NULL,
  pago_em TEXT, cancelada INTEGER NOT NULL DEFAULT 0, UNIQUE(cliente_id, mes));
CREATE TABLE IF NOT EXISTS chamados(
  id INTEGER PRIMARY KEY, cliente_id INTEGER NOT NULL REFERENCES clientes ON DELETE CASCADE,
  titulo TEXT NOT NULL, prioridade TEXT NOT NULL, situacao TEXT NOT NULL DEFAULT 'aberto',
  aberto_em TEXT NOT NULL, fechado_em TEXT);
CREATE TABLE IF NOT EXISTS notas(
  id INTEGER PRIMARY KEY, chamado_id INTEGER NOT NULL REFERENCES chamados ON DELETE CASCADE,
  texto TEXT NOT NULL, criada_em TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS eventos(
  id INTEGER PRIMARY KEY, cliente_id INTEGER REFERENCES clientes ON DELETE CASCADE,
  chamado_id INTEGER REFERENCES chamados ON DELETE SET NULL,
  titulo TEXT NOT NULL, dia TEXT NOT NULL, hora TEXT NOT NULL DEFAULT '', feito INTEGER NOT NULL DEFAULT 0);
"""


def conectar(caminho):
    caminho.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not caminho.exists():
        os.close(os.open(caminho, os.O_WRONLY | os.O_CREAT, 0o600))
    db = sqlite3.connect(caminho, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript(ESQUEMA)
    return db


def centavos(texto):
    """'1.234,56', '1234.56' ou '150' -> centavos."""
    t = texto.replace("R$", "").strip()
    if re.fullmatch(r"\d{1,3}(\.\d{3})+(,\d{1,2})?|\d+(,\d{1,2})?", t):
        t = t.replace(".", "").replace(",", ".")
    elif not re.fullmatch(r"\d+\.\d{1,2}", t):
        raise ValueError(f"Valor inválido: {texto}. Exemplo: 350,00")
    inteiro, _, dec = t.partition(".")
    return int(inteiro) * 100 + int((dec + "00")[:2])


def reais(c):
    return "R$ " + f"{c / 100:,.2f}".translate(str.maketrans(",.", ".,"))


def primeiro_mes(dia_vencimento, hoje=None):
    """Mes atual, ou o proximo se o vencimento deste mes ja passou."""
    hoje = hoje or date.today()
    ultimo = calendar.monthrange(hoje.year, hoje.month)[1]
    if min(dia_vencimento, ultimo) < hoje.day:
        hoje = hoje.replace(day=ultimo) + timedelta(days=1)
    return hoje.isoformat()[:7]


def gerar_mensalidades(db, hoje=None):
    """Cria as mensalidades que faltam ate o mes atual. Pode rodar quantas vezes quiser."""
    hoje = hoje or date.today()
    for c in db.execute("SELECT * FROM clientes WHERE ativo=1 AND mensalidade>0").fetchall():
        ano, mes = map(int, c["cobrar_desde"].split("-"))
        while (ano, mes) <= (hoje.year, hoje.month):
            dia = min(c["dia_vencimento"], calendar.monthrange(ano, mes)[1])
            db.execute("INSERT OR IGNORE INTO cobrancas(cliente_id, mes, descricao, valor, vencimento) "
                       "VALUES (?,?,?,?,?)", (c["id"], f"{ano}-{mes:02d}", f"Mensalidade {mes:02d}/{ano}",
                                              c["mensalidade"], date(ano, mes, dia).isoformat()))
            ano, mes = (ano + 1, 1) if mes == 12 else (ano, mes + 1)
        # meses ja gerados nao sao revistos: mudar o valor so afeta os proximos
        db.execute("UPDATE clientes SET cobrar_desde=? WHERE id=?", (f"{ano}-{mes:02d}", c["id"]))
    db.commit()


def agenda(db, inicio, dias):
    """Compromissos e vencimentos por dia, mais o que ficou para tras."""
    fim = (inicio + timedelta(days=dias - 1)).isoformat()
    itens = [dict(r, tipo="evento") for r in db.execute(
        "SELECT e.*, c.nome cliente FROM eventos e LEFT JOIN clientes c ON c.id=e.cliente_id "
        "WHERE e.dia<=? AND (e.dia>=? OR e.feito=0)", (fim, inicio.isoformat()))]
    itens += [dict(r, tipo="cobranca", hora="", dia=r["vencimento"]) for r in db.execute(
        "SELECT p.*, c.nome cliente FROM cobrancas p JOIN clientes c ON c.id=p.cliente_id "
        "WHERE p.pago_em IS NULL AND p.cancelada=0 AND p.vencimento<=?", (fim,))]
    itens.sort(key=lambda i: (i["dia"], i["hora"]))
    atrasados = [i for i in itens if i["dia"] < inicio.isoformat()]
    grade = [(d, [i for i in itens if i["dia"] == d.isoformat()])
             for d in (inicio + timedelta(days=n) for n in range(dias))]
    return atrasados, grade


def guardar_acesso(db, cofre, cliente_id, tipo, nome, endereco, porta, usuario, senha):
    """Cria ou atualiza pelo nome (usado ao fim da instalacao)."""
    r = db.execute("SELECT id FROM acessos WHERE cliente_id=? AND nome=?", (cliente_id, nome)).fetchone()
    dados = (tipo, endereco, porta, usuario, cofre.cifrar(senha))
    if r:
        db.execute("UPDATE acessos SET tipo=?, endereco=?, porta=?, usuario=?, senha=? WHERE id=?",
                   dados + (r["id"],))
    else:
        db.execute("INSERT INTO acessos(tipo, endereco, porta, usuario, senha, cliente_id, nome) "
                   "VALUES (?,?,?,?,?,?,?)", dados + (cliente_id, nome))
    db.commit()
