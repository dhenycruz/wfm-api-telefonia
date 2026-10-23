"""Converte senhas legadas em texto puro para hash. Execute uma única vez."""

from app import app
from database.connection import db
from database.models import Usuarios
from services.session_service import set_password


def main():
    with app.app_context():
        changed = 0
        for usuario in Usuarios.query.yield_per(100):
            if not (usuario.senha or '').startswith(('scrypt:', 'pbkdf2:')):
                set_password(usuario, usuario.senha)
                changed += 1
        db.session.commit()
        print(f'{changed} senha(s) legada(s) convertida(s) para hash.')


if __name__ == '__main__':
    main()
