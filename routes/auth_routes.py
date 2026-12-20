from flask import Blueprint, g, jsonify, request
from flask_cors import CORS
from sqlalchemy import func

from database.connection import db
from database.models import Funcionarios, SessaoUsuario, TelefoniaRamais, Usuarios
from services.auth_service import AuthService
from services.auth_middleware import require_permission
from services.session_service import (
    authenticate_token,
    create_session,
    expire_inactive_sessions,
    extract_bearer_token,
    inactivity_delta,
    revoke_previous_sessions_for_single_browser,
    session_payload,
    set_password,
    utcnow,
    verify_password,
)
from services.telephony_service import (
    emit_telephony_socket,
    enrich_user_dict,
    find_inactive_queue_codes,
    force_disconnect_operator_telephony,
    get_active_queue_codes,
    sync_collaborator_bindings,
)


auth_bp = Blueprint('auth_bp', __name__)
CORS(auth_bp)


def _is_admin_profile() -> bool:
    perfil = str(getattr(g, 'perfil', None) or '').strip().lower()
    return perfil in ('dev', 'admin', 'administrador')


@auth_bp.route('/login-externo', methods=['POST'])
def login_externo_melhorado():
    if not request.is_json:
        return jsonify({'erro': "A requisição deve usar 'Content-Type: application/json'"}), 415
    data = request.get_json(silent=True) or {}
    if not data.get('name') or not data.get('password'):
        return jsonify({'erro': "Parâmetros 'name' e 'password' são obrigatórios"}), 400
    user_data, error = AuthService.login_and_get_user(data['name'], data['password'])
    if error:
        return jsonify({'erro': error}), 401
    return jsonify({
        'id': user_data['id'],
        'name': user_data['fullname'],
        'email': user_data['email'],
    }), 200


@auth_bp.route('/login', methods=['POST'])
def login_simples():
    data = request.get_json(silent=True) or {}
    login = data.get('login')
    password = data.get('senha')
    if not login or not password:
        return jsonify({'erro': 'Login e senha são obrigatórios'}), 400

    usuario = Usuarios.query.filter_by(login=login).first()
    password_ok = False
    if usuario:
        password_ok, _ = verify_password(usuario, password)
    if not password_ok:
        return jsonify({'erro': 'Login ou senha inválidos'}), 401

    try:
        sessao, token = create_session(
            usuario,
            ip_address=request.remote_addr,
            user_agent=request.headers.get('User-Agent'),
        )
        evicted_count = revoke_previous_sessions_for_single_browser(usuario, sessao.id)
        db.session.commit()
        if evicted_count:
            emit_telephony_socket(
                'session_revoked',
                {
                    'usuario_id': usuario.id,
                    'keep_session_id': sessao.id,
                    'reason': 'other_browser',
                },
            )
        return jsonify({
            'mensagem': 'Login realizado com sucesso!',
            # Campo legado preservado; agora contém o UUID auditável da sessão.
            'id_log_acesso': sessao.id,
            'usuario': usuario.to_dict(),
            'token': token,
            'sessao': session_payload(sessao),
            'sessoes_anteriores_encerradas': evicted_count,
        }), 200
    except Exception:
        db.session.rollback()
        return jsonify({'erro': 'Não foi possível criar a sessão'}), 500


@auth_bp.route('/logout', methods=['POST'])
def logout():
    """Encerra apenas a sessão indicada pelo Bearer token, desloga filas Asterisk e é idempotente."""
    try:
        payload = request.get_json(silent=True) or {}
        motivo = str(payload.get('motivo') or 'logout')[:60]
        token = extract_bearer_token(request.headers.get('Authorization'))
        sessao, usuario, error = authenticate_token(token, allow_closed=True, lock=True)
        if error:
            return jsonify({'erro': error}), 401
        if sessao.status == 'active' and sessao.encerrada_em is None:
            sessao.status = 'logged_out'
            sessao.encerrada_em = utcnow()
            sessao.motivo_encerramento = motivo
            sessao.updated_at = sessao.encerrada_em

        if sessao.motivo_encerramento != 'novo_login_outro_navegador':
            other_active = SessaoUsuario.query.filter(
                SessaoUsuario.usuario_id == sessao.usuario_id,
                SessaoUsuario.id != sessao.id,
                SessaoUsuario.status == 'active',
                SessaoUsuario.encerrada_em.is_(None),
            ).first()
            if not other_active:
                force_disconnect_operator_telephony(
                    usuario_id=sessao.usuario_id,
                    matricula=(usuario.matricula if usuario else sessao.matricula),
                )

        db.session.commit()
        return jsonify({
            'mensagem': 'Logout registrado com sucesso',
            'sessao': session_payload(sessao),
        }), 200
    except Exception:
        db.session.rollback()
        return jsonify({'erro': 'Não foi possível encerrar a sessão'}), 500


@auth_bp.route('/logout-all', methods=['POST'])
def logout_all():
    now = utcnow()
    try:
        count = SessaoUsuario.query.filter(
            SessaoUsuario.usuario_id == g.usuario_id,
            SessaoUsuario.status == 'active',
            SessaoUsuario.encerrada_em.is_(None),
        ).update({
            SessaoUsuario.status: 'revoked',
            SessaoUsuario.encerrada_em: now,
            SessaoUsuario.motivo_encerramento: 'logout_all',
            SessaoUsuario.updated_at: now,
        }, synchronize_session=False)
        force_disconnect_operator_telephony(usuario_id=g.usuario_id)
        db.session.commit()
        emit_telephony_socket(
            'session_revoked',
            {'usuario_id': g.usuario_id, 'keep_session_id': None, 'reason': 'logout_all'},
        )
        return jsonify({'mensagem': 'Sessões encerradas', 'sessoes_encerradas': count}), 200
    except Exception:
        db.session.rollback()
        return jsonify({'erro': 'Não foi possível encerrar as sessões'}), 500


@auth_bp.route('/session/heartbeat', methods=['POST'])
def session_heartbeat():
    now = utcnow()
    try:
        if g.session_id and g.usuario_id:
            sessao = SessaoUsuario.query.filter_by(
                id=g.session_id,
                usuario_id=g.usuario_id,
            ).with_for_update(of=SessaoUsuario).first()
        else:
            token = extract_bearer_token(request.headers.get('Authorization'))
            sessao, _, error = authenticate_token(token, lock=True)
            if error:
                return jsonify({'erro': error}), 401
        if not sessao or sessao.status != 'active' or sessao.encerrada_em is not None:
            db.session.rollback()
            return jsonify({'erro': 'Sessão encerrada'}), 401
        sessao.ultima_atividade_em = now
        sessao.updated_at = now
        db.session.commit()
        return jsonify({'sessao': session_payload(sessao)}), 200
    except Exception:
        db.session.rollback()
        return jsonify({'erro': 'Não foi possível atualizar a sessão'}), 500


@auth_bp.route('/usuarios/<int:user_id>/sessions/revoke', methods=['POST'])
@require_permission('usuarios', 'encerrar_sessoes')
def revoke_user_sessions(user_id):
    """Revoga, administrativamente, todas as sessões ativas do usuário."""
    try:
        usuario = db.session.get(Usuarios, user_id)
        if not usuario:
            return jsonify({'erro': 'Usuário não encontrado'}), 404

        now = utcnow()
        count = SessaoUsuario.query.filter(
            SessaoUsuario.usuario_id == user_id,
            SessaoUsuario.status == 'active',
            SessaoUsuario.encerrada_em.is_(None),
        ).update({
            SessaoUsuario.status: 'revoked',
            SessaoUsuario.encerrada_em: now,
            SessaoUsuario.motivo_encerramento: 'encerramento_administrativo',
            SessaoUsuario.updated_at: now,
        }, synchronize_session=False)
        force_disconnect_operator_telephony(usuario_id=user_id, matricula=usuario.matricula)
        db.session.commit()
        emit_telephony_socket(
            'session_revoked',
            {'usuario_id': user_id, 'keep_session_id': None, 'reason': 'admin_revoke'},
        )
        return jsonify({
            'mensagem': 'Sessões encerradas com sucesso',
            'revoked_sessions': count,
            'sessoes_encerradas': count,
        }), 200
    except Exception:
        db.session.rollback()
        return jsonify({'erro': 'Não foi possível encerrar as sessões'}), 500


@auth_bp.route('/usuarios/sessions/revoke-all', methods=['POST'])
@require_permission('usuarios', 'encerrar_sessoes')
def revoke_all_user_sessions():
    """Revoga todas as sessões ativas, inclusive a sessão do solicitante."""
    try:
        now = utcnow()
        active_ops = SessaoUsuario.query.filter(
            SessaoUsuario.status == 'active',
            SessaoUsuario.encerrada_em.is_(None),
        ).all()
        count = SessaoUsuario.query.filter(
            SessaoUsuario.status == 'active',
            SessaoUsuario.encerrada_em.is_(None),
        ).update({
            SessaoUsuario.status: 'revoked',
            SessaoUsuario.encerrada_em: now,
            SessaoUsuario.motivo_encerramento: 'encerramento_administrativo_em_lote',
            SessaoUsuario.updated_at: now,
        }, synchronize_session=False)
        for sess in active_ops:
            if (sess.perfil or '').lower().strip() == 'operador':
                force_disconnect_operator_telephony(usuario_id=sess.usuario_id, matricula=sess.matricula)
        db.session.commit()
        for sess in active_ops:
            emit_telephony_socket(
                'session_revoked',
                {'usuario_id': sess.usuario_id, 'keep_session_id': None, 'reason': 'admin_revoke'},
            )
        return jsonify({
            'mensagem': 'Todas as sessões ativas foram encerradas',
            'revoked_sessions': count,
            'sessoes_encerradas': count,
        }), 200
    except Exception:
        db.session.rollback()
        return jsonify({'erro': 'Não foi possível encerrar todas as sessões'}), 500


def _session_history_response(data_key):
    expire_inactive_sessions()
    query = SessaoUsuario.query
    usuario_id = request.args.get('id_usuario', type=int)
    if usuario_id:
        query = query.filter_by(usuario_id=usuario_id)
    if request.args.get('apenas_online', 'false').lower() == 'true':
        query = query.filter(
            SessaoUsuario.status == 'active',
            SessaoUsuario.encerrada_em.is_(None),
        )
    page = max(1, request.args.get('page', 1, type=int))
    per_page = min(200, max(1, request.args.get('per_page', 50, type=int)))
    pagination = query.order_by(SessaoUsuario.criada_em.desc()).paginate(
        page=page, per_page=per_page, error_out=False,
    )
    payload = {
        'total': pagination.total,
        'total_logs': pagination.total,
        'pages': pagination.pages,
        'current_page': page,
        'per_page': per_page,
        data_key: [item.to_dict() for item in pagination.items],
    }
    return payload


@auth_bp.route('/logs-acesso', methods=['GET'])
def listar_logs_acesso():
    try:
        return jsonify(_session_history_response('data')), 200
    except Exception:
        db.session.rollback()
        return jsonify({'erro': 'Não foi possível consultar o histórico'}), 500


@auth_bp.route('/login_log_usuarios', methods=['GET'])
def login_log_usuarios():
    try:
        expire_inactive_sessions()
        cutoff = utcnow() - inactivity_delta()
        active_filter = (
            SessaoUsuario.status == 'active',
            SessaoUsuario.encerrada_em.is_(None),
            SessaoUsuario.ultima_atividade_em > cutoff,
        )
        active_sessions = db.session.query(func.count(SessaoUsuario.id)).filter(*active_filter).scalar() or 0
        online = db.session.query(func.count(func.distinct(SessaoUsuario.usuario_id))).filter(*active_filter).scalar() or 0
        total_users = db.session.query(func.count(Usuarios.id)).scalar() or 0

        payload = _session_history_response('logs')
        payload.pop('total', None)
        payload.update({
            'online': online,
            'offline': max(0, total_users - online),
            'active_sessions': active_sessions,
        })
        return jsonify(payload), 200
    except Exception:
        db.session.rollback()
        return jsonify({'erro': 'Não foi possível consultar a presença'}), 500


@auth_bp.route('/usuarios', methods=['GET', 'POST'])
@auth_bp.route('/usuarios/<int:user_id>', methods=['GET', 'PUT', 'DELETE'])
@require_permission('usuarios', 'gerenciar')
def gerenciar_usuarios(user_id=None):
    if request.method == 'GET':
        ramais_all = TelefoniaRamais.query.all()
        active_codes = get_active_queue_codes()
        ramais_by_uid = {r.usuario_id: r for r in ramais_all if r.usuario_id}
        ramais_by_mat = {str(r.matricula).strip(): r for r in ramais_all if r.matricula}
        funcs_by_mat = {str(f.matricula).strip(): f for f in Funcionarios.query.all() if f.matricula}

        if user_id:
            usuario = db.session.get(Usuarios, user_id)
            if not usuario:
                return jsonify({'erro': 'Usuário não encontrado'}), 404
            return jsonify(enrich_user_dict(usuario, ramais_by_uid, ramais_by_mat, funcs_by_mat, active_codes=active_codes)), 200
        return jsonify([
            enrich_user_dict(usuario, ramais_by_uid, ramais_by_mat, funcs_by_mat, active_codes=active_codes)
            for usuario in Usuarios.query.order_by(Usuarios.nome).all()
        ]), 200

    if request.method == 'POST':
        data = request.get_json(silent=True) or {}
        if not all(data.get(key) for key in ('nome', 'login', 'senha')):
            return jsonify({'erro': 'Nome, login e senha são obrigatórios'}), 400
        if 'allow_internal_calls' in data and bool(data.get('allow_internal_calls')) and not _is_admin_profile():
            return jsonify({'erro': 'Somente o administrador pode conceder permissão para ligações internas.'}), 403
        if 'queues' in data and data.get('queues'):
            inactive_queues = find_inactive_queue_codes(data.get('queues'))
            if inactive_queues:
                return jsonify({'erro': f"Não é permitido vincular filas inativas: {', '.join(inactive_queues)}."}), 400
        primeiro_login_flag = bool(data.get('primeiro_login', True))
        force_reset_flag = bool(data.get('force_reset', primeiro_login_flag))
        perfil_val = str(data.get('perfil') or 'operador').strip().lower()
        raw_ramal = str(data.get('ramal') or '').strip()
        if data.get('sem_ramal') is True or perfil_val == 'tv':
            resolved_ramal_input = raw_ramal or None
        else:
            resolved_ramal_input = raw_ramal or 'auto'
        allow_internal_val = bool(data.get('allow_internal_calls', False)) if _is_admin_profile() else False
        usuario = Usuarios(
            nome=data['nome'],
            login=data['login'],
            perfil=data.get('perfil') or 'operador',
            equipe_filtro=data.get('equipe_filtro') or data.get('celula') or 'TODAS',
            matricula=data.get('matricula') or None,
            codigo_verificacao=data.get('codigo_verificacao'),
            primeiro_login=primeiro_login_flag,
            force_reset=force_reset_flag,
        )
        set_password(usuario, data['senha'])
        try:
            db.session.add(usuario)
            db.session.flush()
            sync_info = sync_collaborator_bindings(
                usuario=usuario,
                ramal_number=resolved_ramal_input,
                queues=data.get('queues'),
                criar_no_rh=bool(data.get('criar_no_rh', True)),
                nome_completo=data.get('nome'),
                matricula=data.get('matricula'),
                perfil=usuario.perfil,
                cargo=data.get('cargo'),
                supervisor=data.get('supervisor'),
                coordenador=data.get('coordenador'),
                celula=data.get('celula'),
                equipe=data.get('equipe') or data.get('equipe_filtro'),
                canal=data.get('canal'),
                horario_entrada=data.get('horario_entrada'),
                horario_saida=data.get('horario_saida'),
                carga_horaria=data.get('carga_horaria'),
                editor_name=getattr(getattr(g, 'usuario', None), 'nome', 'Sistema WFM'),
                editor_id=getattr(g, 'usuario_id', None),
                reload_ami=bool(resolved_ramal_input),
                allow_internal_calls=allow_internal_val,
            )
            db.session.commit()
            return jsonify({
                'mensagem': 'Criado com sucesso',
                'usuario': enrich_user_dict(usuario),
                'ramal': sync_info.get('ramal'),
                'rh_criado': sync_info.get('created_rh'),
            }), 201
        except Exception as exc:
            db.session.rollback()
            return jsonify({'erro': f'Login/matrícula já existe ou dados inválidos ({exc})'}), 400

    usuario = db.session.get(Usuarios, user_id) if user_id else None
    if not usuario:
        return jsonify({'erro': 'Usuário não encontrado'}), 404

    if request.method == 'DELETE':
        try:
            force_disconnect_operator_telephony(usuario_id=usuario.id, matricula=usuario.matricula)
            for r in TelefoniaRamais.query.filter_by(usuario_id=usuario.id).all():
                r.usuario_id = None
            db.session.delete(usuario)
            db.session.commit()
            return jsonify({'mensagem': f'Usuário {user_id} removido com sucesso'}), 200
        except Exception:
            db.session.rollback()
            return jsonify({'erro': 'Não foi possível remover o usuário'}), 409

    data = request.get_json(silent=True) or {}
    if 'allow_internal_calls' in data and not _is_admin_profile():
        return jsonify({'erro': 'Somente o administrador pode alterar a permissão de ligações internas.'}), 403
    if 'queues' in data and data.get('queues'):
        inactive_queues = find_inactive_queue_codes(data.get('queues'))
        if inactive_queues:
            return jsonify({'erro': f"Não é permitido vincular filas inativas: {', '.join(inactive_queues)}."}), 400
    for field in ('nome', 'login', 'perfil', 'equipe_filtro', 'matricula'):
        if field in data:
            setattr(usuario, field, data[field] or None if field == 'matricula' else data[field])
    if data.get('senha'):
        set_password(usuario, data['senha'])
    if 'force_reset' in data:
        usuario.force_reset = bool(data['force_reset'])
    if 'primeiro_login' in data:
        usuario.primeiro_login = bool(data['primeiro_login'])
    try:
        db.session.flush()
        allow_internal_arg = bool(data['allow_internal_calls']) if 'allow_internal_calls' in data else None
        ramal_arg = data.get('ramal')
        if allow_internal_arg is True and not ramal_arg:
            existing_r = TelefoniaRamais.query.filter_by(usuario_id=usuario.id).first()
            if not existing_r and usuario.matricula:
                existing_r = TelefoniaRamais.query.filter_by(matricula=usuario.matricula).first()
            ramal_arg = existing_r.ramal if existing_r else 'auto'

        if any(k in data for k in ('ramal', 'queues', 'matricula', 'nome', 'perfil', 'supervisor', 'celula', 'cargo', 'canal', 'criar_no_rh', 'allow_internal_calls')):
            sync_info = sync_collaborator_bindings(
                usuario=usuario,
                ramal_number=ramal_arg,
                queues=data.get('queues'),
                criar_no_rh=bool(data.get('criar_no_rh', False)),
                nome_completo=data.get('nome'),
                matricula=usuario.matricula,
                perfil=usuario.perfil,
                cargo=data.get('cargo'),
                supervisor=data.get('supervisor'),
                coordenador=data.get('coordenador'),
                celula=data.get('celula'),
                equipe=data.get('equipe') or data.get('equipe_filtro'),
                canal=data.get('canal'),
                horario_entrada=data.get('horario_entrada'),
                horario_saida=data.get('horario_saida'),
                carga_horaria=data.get('carga_horaria'),
                editor_name=getattr(getattr(g, 'usuario', None), 'nome', 'Sistema WFM'),
                editor_id=getattr(g, 'usuario_id', None),
                reload_ami=bool(ramal_arg or data.get('queues') or allow_internal_arg is not None),
                allow_internal_calls=allow_internal_arg,
            )
            if allow_internal_arg is not None and sync_info.get('ramal'):
                emit_telephony_socket(
                    'station_permission_change',
                    {'ramal': sync_info['ramal'], 'allow_internal_calls': allow_internal_arg},
                )
        db.session.commit()
        return jsonify({'mensagem': 'Atualizado com sucesso', 'usuario': enrich_user_dict(usuario)}), 200
    except Exception:
        db.session.rollback()
        return jsonify({'erro': 'Possível conflito de login/matrícula'}), 400


@auth_bp.route('/usuarios/<string:matricula>/primeiro-acesso', methods=['PUT'])
def primeiro_acesso(matricula):
    data = request.get_json(silent=True) or {}
    password = data.get('senha')
    verification_code = data.get('codigo_verificacao')
    if not password or not verification_code:
        return jsonify({'erro': 'Senha e código de verificação são obrigatórios'}), 400
    usuario = Usuarios.query.filter_by(matricula=matricula).first()
    if not usuario:
        return jsonify({'erro': 'Usuário não encontrado'}), 404
    if not usuario.primeiro_login or usuario.codigo_verificacao != verification_code:
        return jsonify({'erro': 'Primeiro acesso indisponível ou código inválido'}), 403
    set_password(usuario, password)
    usuario.primeiro_login = False
    usuario.codigo_verificacao = None
    try:
        db.session.commit()
        return jsonify({'mensagem': 'Senha definida com sucesso. Você já pode fazer login.'}), 200
    except Exception:
        db.session.rollback()
        return jsonify({'erro': 'Não foi possível definir a senha'}), 500


@auth_bp.route('/usuarios/matricula/<string:matricula>', methods=['GET'])
def buscar_usuario_matricula(matricula):
    usuario = Usuarios.query.filter_by(matricula=matricula).first()
    if not usuario:
        return jsonify({'erro': 'Usuário não encontrado'}), 404
    return jsonify(usuario.to_dict()), 200
