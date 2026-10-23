from functools import wraps
from types import SimpleNamespace

from flask import current_app, g, jsonify, request
from sqlalchemy import func

from database.models import PermissaoPerfil
from services.session_service import authenticate_token, extract_bearer_token


PUBLIC_ENDPOINTS = {
    'auth_bp.login_simples',
    'auth_bp.login_externo_melhorado',
    'auth_bp.primeiro_acesso',
    # Consumida pelos coletores internos de estados e login/logout.
    'agents_bp.get_usuarios_por_supervisor_teste',
    # Logout faz a própria validação para permanecer idempotente após encerrar.
    'auth_bp.logout',
}

MASTER_PROFILES = {'administrador', 'admin', 'dev', 'desenvolvedor'}


def _unauthorized(message):
    return jsonify({'erro': message}), 401


def _auth_enabled():
    return current_app.config.get('AUTH_ENABLED', False)


def _set_public_context():
    g.session_id = None
    g.usuario_id = None
    g.perfil = 'publico'
    g.usuario = SimpleNamespace(id=None, nome='Sistema', perfil='publico')


def init_auth_middleware(app):
    @app.before_request
    def authenticate_api_request():
        if request.method == 'OPTIONS':
            return None
        if not _auth_enabled():
            _set_public_context()
            return None
        if not request.path.startswith('/api/'):
            return None
        if request.endpoint in PUBLIC_ENDPOINTS:
            return None
        if request.path.startswith(('/api/apidocs/', '/api/flasgger_static/', '/api/apispec_')):
            return None

        token = extract_bearer_token(request.headers.get('Authorization'))
        session, usuario, error = authenticate_token(token)
        if error:
            return _unauthorized(error)

        # Identidade e perfil vêm exclusivamente do banco.
        g.session_id = session.id
        g.usuario_id = usuario.id
        g.perfil = usuario.perfil
        g.usuario = usuario
        return None


def require_profiles(*allowed_profiles):
    normalized = {value.casefold() for value in allowed_profiles}
    normalized.update(MASTER_PROFILES)

    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not _auth_enabled():
                return view(*args, **kwargs)
            profile = (getattr(g, 'perfil', None) or '').casefold()
            if profile not in normalized:
                return jsonify({'erro': 'Permissão insuficiente'}), 403
            return view(*args, **kwargs)
        return wrapped
    return decorator


def profile_has_permission(permission, subpermission=None):
    if not _auth_enabled():
        return True
    profile = getattr(g, 'perfil', None)
    if not profile:
        return False
    if profile.casefold() in MASTER_PROFILES:
        return True
    return PermissaoPerfil.query.filter(
        func.lower(PermissaoPerfil.perfil) == profile.casefold(),
        PermissaoPerfil.permissao == permission,
        PermissaoPerfil.subpermissao == (subpermission or ''),
        PermissaoPerfil.permitido.is_(True),
    ).first() is not None


def require_permission(permission, subpermission=None):
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not profile_has_permission(permission, subpermission):
                return jsonify({'erro': 'Permissão insuficiente'}), 403
            return view(*args, **kwargs)
        return wrapped
    return decorator
