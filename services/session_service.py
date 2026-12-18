import hashlib
import secrets
import uuid
from datetime import datetime, timedelta, timezone

from flask import current_app
from werkzeug.security import check_password_hash, generate_password_hash

from database.connection import db
from database.models import SessaoUsuario, Usuarios


ACTIVE = 'active'
CLOSED_STATUSES = {'logged_out', 'expired', 'revoked'}


def utcnow():
    return datetime.now(timezone.utc)


def _as_utc(value):
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=timezone.utc)


def inactivity_delta():
    minutes = int(current_app.config.get('SESSION_INACTIVITY_MINUTES', 30))
    if minutes <= 0:
        raise RuntimeError('SESSION_INACTIVITY_MINUTES deve ser maior que zero')
    return timedelta(minutes=minutes)


def hash_token(token):
    return hashlib.sha256(token.encode('utf-8')).hexdigest()


def extract_bearer_token(authorization_header):
    if not authorization_header:
        return None
    scheme, separator, token = authorization_header.partition(' ')
    if not separator or scheme.lower() != 'bearer' or not token.strip():
        return None
    return token.strip()


def verify_password(usuario, supplied_password):
    """Valida hash atual e migra, uma única vez, credenciais legadas em texto puro."""
    stored = usuario.senha or ''
    is_hash = stored.startswith(('scrypt:', 'pbkdf2:'))
    if is_hash:
        return check_password_hash(stored, supplied_password), False

    # Compatibilidade transitória: nunca volta a gravar texto puro.
    if secrets.compare_digest(stored, supplied_password):
        usuario.senha = generate_password_hash(supplied_password)
        return True, True
    return False, False


def create_session(usuario, ip_address=None, user_agent=None):
    token_bytes = int(current_app.config.get('SESSION_TOKEN_BYTES', 48))
    if token_bytes < 32:
        raise RuntimeError('SESSION_TOKEN_BYTES deve ser pelo menos 32')

    token = secrets.token_urlsafe(token_bytes)
    now = utcnow()
    session = SessaoUsuario(
        id=str(uuid.uuid4()),
        usuario_id=usuario.id,
        token_hash=hash_token(token),
        criada_em=now,
        ultima_atividade_em=now,
        status=ACTIVE,
        ip_criacao=ip_address if current_app.config.get('SESSION_CAPTURE_IP', False) else None,
        user_agent=(user_agent or '')[:255] or None,
        login=usuario.login,
        matricula=usuario.matricula,
        nome=usuario.nome,
        perfil=usuario.perfil,
    )
    db.session.add(session)
    return session, token


def revoke_previous_sessions_for_single_browser(usuario, keep_session_id, now=None):
    """Para operadores, permite apenas um navegador ativo por vez revogando sessões anteriores."""
    perfil = (getattr(usuario, 'perfil', None) or '').lower().strip()
    if perfil != 'operador':
        return 0
    now = now or utcnow()
    count = (
        SessaoUsuario.query
        .filter(
            SessaoUsuario.usuario_id == usuario.id,
            SessaoUsuario.id != keep_session_id,
            SessaoUsuario.status == ACTIVE,
            SessaoUsuario.encerrada_em.is_(None),
        )
        .update(
            {
                SessaoUsuario.status: 'revoked',
                SessaoUsuario.encerrada_em: now,
                SessaoUsuario.motivo_encerramento: 'novo_login_outro_navegador',
                SessaoUsuario.updated_at: now,
            },
            synchronize_session=False,
        )
    )
    return count


def session_payload(session):
    last_activity = _as_utc(session.ultima_atividade_em)
    return {
        'id': session.id,
        'criada_em': _as_utc(session.criada_em).isoformat(),
        'ultima_atividade_em': last_activity.isoformat(),
        'expira_por_inatividade_em': (last_activity + inactivity_delta()).isoformat(),
        'encerrada_em': _as_utc(session.encerrada_em).isoformat() if session.encerrada_em else None,
        'status': session.status,
        'motivo_encerramento': session.motivo_encerramento,
    }


def _expire_locked(session):
    session.status = 'expired'
    session.encerrada_em = session.ultima_atividade_em
    session.motivo_encerramento = 'inatividade'
    session.updated_at = utcnow()


def authenticate_token(token, allow_closed=False, now=None, lock=False):
    if not token:
        return None, None, 'Token ausente ou malformado'

    now = now or utcnow()
    query = SessaoUsuario.query.filter_by(token_hash=hash_token(token))
    if lock:
        query = query.with_for_update(of=SessaoUsuario)
    session = query.first()
    if not session:
        return None, None, 'Sessão inválida'

    if session.status == ACTIVE and session.encerrada_em is None:
        last_activity = _as_utc(session.ultima_atividade_em)
        cutoff = now - inactivity_delta()
        if last_activity <= cutoff:
            if lock:
                _expire_locked(session)
                expired = True
            else:
                expired = SessaoUsuario.query.filter(
                    SessaoUsuario.id == session.id,
                    SessaoUsuario.status == ACTIVE,
                    SessaoUsuario.encerrada_em.is_(None),
                    SessaoUsuario.ultima_atividade_em <= cutoff,
                ).update({
                    SessaoUsuario.status: 'expired',
                    SessaoUsuario.encerrada_em: SessaoUsuario.ultima_atividade_em,
                    SessaoUsuario.motivo_encerramento: 'inatividade',
                    SessaoUsuario.updated_at: now,
                }, synchronize_session=False) == 1
            db.session.commit()
            if expired and not allow_closed:
                return None, None, 'Sessão expirada'
            db.session.expire_all()
            session = SessaoUsuario.query.filter_by(token_hash=hash_token(token)).first()

    if not allow_closed and (session.status != ACTIVE or session.encerrada_em is not None):
        return None, None, 'Sessão encerrada'

    usuario = db.session.get(Usuarios, session.usuario_id)
    if not usuario:
        if session.status == ACTIVE:
            session.status = 'revoked'
            session.encerrada_em = now
            session.motivo_encerramento = 'usuario_inexistente'
            db.session.commit()
        return None, None, 'Usuário da sessão não existe'
    return session, usuario, None


def expire_inactive_sessions(now=None, reason='inatividade'):
    now = now or utcnow()
    cutoff = now - inactivity_delta()
    to_expire = (
        SessaoUsuario.query
        .filter(
            SessaoUsuario.status == ACTIVE,
            SessaoUsuario.encerrada_em.is_(None),
            SessaoUsuario.ultima_atividade_em <= cutoff,
        )
        .all()
    )
    count = (
        SessaoUsuario.query
        .filter(
            SessaoUsuario.status == ACTIVE,
            SessaoUsuario.encerrada_em.is_(None),
            SessaoUsuario.ultima_atividade_em <= cutoff,
        )
        .update(
            {
                SessaoUsuario.status: 'expired',
                SessaoUsuario.encerrada_em: SessaoUsuario.ultima_atividade_em,
                SessaoUsuario.motivo_encerramento: reason,
                SessaoUsuario.updated_at: now,
            },
            synchronize_session=False,
        )
    )
    if count:
        for sess in to_expire:
            if (sess.perfil or '').lower().strip() == 'operador':
                still_active = SessaoUsuario.query.filter(
                    SessaoUsuario.usuario_id == sess.usuario_id,
                    SessaoUsuario.status == ACTIVE,
                    SessaoUsuario.encerrada_em.is_(None),
                ).first()
                if not still_active:
                    try:
                        from services.telephony_service import force_disconnect_operator_telephony
                        force_disconnect_operator_telephony(
                            usuario_id=sess.usuario_id,
                            matricula=sess.matricula,
                        )
                    except Exception:
                        pass
    db.session.commit()
    return count


def set_password(usuario, raw_password):
    usuario.senha = generate_password_hash(raw_password)
