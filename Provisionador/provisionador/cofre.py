"""Cofre de senhas: uma chave aleatoria cifra os dados e a senha mestra cifra essa chave."""
import base64
import os

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

MINIMO = 10


class ErroCofre(ValueError):
    pass


def _derivar(senha, sal):
    k = Scrypt(salt=sal, length=32, n=2**16, r=8, p=1).derive(senha.encode())
    return Fernet(base64.urlsafe_b64encode(k))


class Cofre:
    def __init__(self):
        self._f = None

    @property
    def aberto(self):
        return self._f is not None

    @staticmethod
    def existe(db):
        return db.execute("SELECT 1 FROM cofre").fetchone() is not None

    def _embrulhar(self, db, senha, chave):
        if len(senha) < MINIMO:
            raise ErroCofre(f"A senha mestra precisa ter pelo menos {MINIMO} caracteres.")
        sal = os.urandom(16)
        db.execute("INSERT OR REPLACE INTO cofre(id, sal, chave) VALUES (1, ?, ?)",
                   (sal, _derivar(senha, sal).encrypt(chave)))

    @staticmethod
    def _chave(db, senha):
        r = db.execute("SELECT sal, chave FROM cofre").fetchone()
        try:
            return _derivar(senha, r["sal"]).decrypt(r["chave"])
        except InvalidToken:
            raise ErroCofre("Senha mestra incorreta.")

    def criar(self, db, senha):
        if self.existe(db):
            raise ErroCofre("O cofre já existe.")
        chave = Fernet.generate_key()
        self._embrulhar(db, senha, chave)
        self._f = Fernet(chave)

    def abrir(self, db, senha):
        self._f = Fernet(self._chave(db, senha))

    def trocar(self, db, atual, nova):
        self._embrulhar(db, nova, self._chave(db, atual))

    def cifrar(self, texto):
        return self._f.encrypt(texto.encode()) if texto else None

    def decifrar(self, dado):
        return self._f.decrypt(dado).decode() if dado else ""
