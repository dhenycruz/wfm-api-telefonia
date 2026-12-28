#!/usr/bin/env bash
set -euo pipefail

export ASTERISK_HTTP_PORT="${ASTERISK_HTTP_PORT:-8088}"
export ASTERISK_AMI_PORT="${ASTERISK_AMI_PORT:-5038}"
export ASTERISK_AMI_USER="${ASTERISK_AMI_USER:-wfm_ami}"
export ASTERISK_AMI_SECRET="${ASTERISK_AMI_SECRET:-troque_esta_senha_ami}"
export ASTERISK_SIP_DEFAULT_SECRET="${ASTERISK_SIP_DEFAULT_SECRET:-AvlisSip2026!}"
export ASTERISK_LOCAL_NET="${ASTERISK_LOCAL_NET:-192.168.0.0/16}"
export ASTERISK_WG_LOCAL_IP="${ASTERISK_WG_LOCAL_IP:-}"

# rtp.conf espera host:porta sem prefixo "stun:"
RAW_STUN="${ASTERISK_STUN_URL:-stun.l.google.com:19302}"
export ASTERISK_STUN_HOSTPORT="${RAW_STUN#stun:}"

# Linhas de NAT opcionais (preencher somente em produção atrás de NAT público / VPS)
if [ -n "${ASTERISK_EXTERNAL_IP:-}" ]; then
    if [ -n "${ASTERISK_WG_LOCAL_IP:-}" ]; then
        # Com túnel WireGuard + cloudflared em 127.0.0.1, omitimos 127.0.0.0/8 do local_net
        # para que o Asterisk reescreva o SDP externo para o IP público da VPS.
        export ASTERISK_NAT_BLOCK="external_media_address=${ASTERISK_EXTERNAL_IP}
external_signaling_address=${ASTERISK_EXTERNAL_IP}
local_net=${ASTERISK_LOCAL_NET}
local_net=10.200.0.0/24
local_net=100.64.0.0/10"
        export ASTERISK_STUN_LINE="; stunaddr desativado com ASTERISK_WG_LOCAL_IP para nao anunciar IP do CGNAT"
        export ASTERISK_ICE_CANDIDATES_BLOCK="[ice_host_candidates]
${ASTERISK_WG_LOCAL_IP} => ${ASTERISK_EXTERNAL_IP}"
    else
        export ASTERISK_NAT_BLOCK="external_media_address=${ASTERISK_EXTERNAL_IP}
external_signaling_address=${ASTERISK_EXTERNAL_IP}
local_net=${ASTERISK_LOCAL_NET}
local_net=127.0.0.0/8
local_net=100.64.0.0/10"
        export ASTERISK_STUN_LINE="stunaddr=${ASTERISK_STUN_HOSTPORT}"
        export ASTERISK_ICE_CANDIDATES_BLOCK="; [ice_host_candidates] desativado"
    fi
else
    export ASTERISK_NAT_BLOCK="; NAT externo desativado para testes em LAN/Tailscale"
    export ASTERISK_STUN_LINE="stunaddr=${ASTERISK_STUN_HOSTPORT}"
    export ASTERISK_ICE_CANDIDATES_BLOCK="; [ice_host_candidates] desativado"
fi

mkdir -p /var/run/asterisk /etc/asterisk/keys /etc/asterisk/custom /etc/asterisk/custom/sounds /etc/asterisk/custom/moh /etc/asterisk/custom/.defaults /var/spool/asterisk/monitor /var/log/asterisk

URA_CFG_FILE="/etc/asterisk/custom/sounds/.ura_config.json"
URA_PRINCIPAL_CUSTOM="false"
URA_INVALIDA_CUSTOM="false"
if [ -f "${URA_CFG_FILE}" ]; then
    if grep -Eq '"mode"[[:space:]]*:[[:space:]]*"custom"' "${URA_CFG_FILE}"; then
        URA_PRINCIPAL_CUSTOM="true"
    fi
    if grep -Eq '"invalida_custom"[[:space:]]*:[[:space:]]*true' "${URA_CFG_FILE}"; then
        URA_INVALIDA_CUSTOM="true"
    fi
fi

for snd in ura_principal.wav ura_invalida.wav ura_music_bed.wav; do
    SRC="/etc/asterisk/sounds_defaults/${snd}"
    DST="/etc/asterisk/custom/sounds/${snd}"
    SHA_MARK="/etc/asterisk/custom/.defaults/${snd}.sha256"
    if [ -f "${SRC}" ]; then
        SRC_SHA="$(sha256sum "${SRC}")"
        SRC_SHA="${SRC_SHA%% *}"
        PREV_SHA=""
        if [ -f "${SHA_MARK}" ]; then
            PREV_SHA="$(cat "${SHA_MARK}" 2>/dev/null || true)"
        fi

        IS_CUSTOM="false"
        if [ "${snd}" = "ura_principal.wav" ] && [ "${URA_PRINCIPAL_CUSTOM}" = "true" ]; then
            IS_CUSTOM="true"
        elif [ "${snd}" = "ura_invalida.wav" ] && [ "${URA_INVALIDA_CUSTOM}" = "true" ]; then
            IS_CUSTOM="true"
        fi

        if [ ! -f "${DST}" ] || { [ "${IS_CUSTOM}" != "true" ] && [ "${SRC_SHA}" != "${PREV_SHA}" ]; }; then
            echo "[entrypoint] Atualizando áudio padrão da URA no volume: ${snd}"
            cp "${SRC}" "${DST}"
            chmod 644 "${DST}"
            printf "%s" "${SRC_SHA}" > "${SHA_MARK}"
            chmod 644 "${SHA_MARK}"
        elif [ ! -f "${SHA_MARK}" ]; then
            printf "%s" "${SRC_SHA}" > "${SHA_MARK}"
        fi
    fi
done

# Música de espera real padrão (copiada para o volume compartilhado /etc/asterisk/custom/moh)
DEFAULT_MOH_SRC=""
if [ -f "/usr/share/asterisk/moh/manolo_camp-morning_coffee.wav" ]; then
    DEFAULT_MOH_SRC="/usr/share/asterisk/moh/manolo_camp-morning_coffee.wav"
else
    DEFAULT_MOH_SRC="$(ls /usr/share/asterisk/moh/*.wav 2>/dev/null | head -n 1 || true)"
fi
if [ -n "${DEFAULT_MOH_SRC}" ] && [ -f "${DEFAULT_MOH_SRC}" ]; then
    cp "${DEFAULT_MOH_SRC}" "/etc/asterisk/custom/.defaults/hold_music.wav"
    chmod 644 "/etc/asterisk/custom/.defaults/hold_music.wav"
    if [ -z "$(ls -A /etc/asterisk/custom/moh/*.wav 2>/dev/null || true)" ]; then
        cp "${DEFAULT_MOH_SRC}" "/etc/asterisk/custom/moh/hold_music.wav"
        chmod 644 "/etc/asterisk/custom/moh/hold_music.wav"
    fi
fi

# Gera certificados DTLS autoassinados caso não existam (exigido pelo WebRTC)
if [ ! -f /etc/asterisk/keys/asterisk.crt ] || [ ! -f /etc/asterisk/keys/asterisk.key ]; then
    openssl req -x509 -newkey rsa:2048 -nodes \
        -keyout /etc/asterisk/keys/asterisk.key \
        -out /etc/asterisk/keys/asterisk.crt \
        -days 3650 \
        -subj "/CN=${ASTERISK_SIP_DOMAIN:-avlis-pbx.local}" >/dev/null 2>&1
    cat /etc/asterisk/keys/asterisk.crt /etc/asterisk/keys/asterisk.key > /etc/asterisk/keys/asterisk.pem
fi

# Lista explícita de variáveis evita substituir ${EXTEN} e ${CALLERID(...)} no dialplan
SUBST_VARS='${ASTERISK_HTTP_PORT} ${ASTERISK_AMI_PORT} ${ASTERISK_AMI_USER} ${ASTERISK_AMI_SECRET} ${ASTERISK_SIP_DEFAULT_SECRET} ${ASTERISK_STUN_HOSTPORT} ${ASTERISK_NAT_BLOCK} ${ASTERISK_STUN_LINE} ${ASTERISK_ICE_CANDIDATES_BLOCK}'

for tmpl in http.conf.tmpl rtp.conf.tmpl manager.conf.tmpl pjsip.conf.tmpl; do
    out="/etc/asterisk/${tmpl%.tmpl}"
    envsubst "${SUBST_VARS}" < "/etc/asterisk/templates/${tmpl}" > "${out}"
done

cp /etc/asterisk/templates/queues.conf.tmpl /etc/asterisk/queues.conf
cp /etc/asterisk/templates/extensions.conf.tmpl /etc/asterisk/extensions.conf

# Tronco SIP externo persistente gerado via variáveis de ambiente (.env)
SIP_TRUNK_ENABLED_NORM="$(printf '%s' "${SIP_TRUNK_ENABLED:-false}" | tr '[:upper:]' '[:lower:]')"
SIP_TRUNK_NAME_VAL="${SIP_TRUNK_NAME:-numera_trunk}"
SIP_TRUNK_HOST_VAL="${SIP_TRUNK_HOST:-}"
SIP_TRUNK_PORT_VAL="${SIP_TRUNK_PORT:-5060}"
SIP_TRUNK_USER_VAL="${SIP_TRUNK_USER:-}"
SIP_TRUNK_PASSWORD_VAL="${SIP_TRUNK_PASSWORD:-}"
SIP_TRUNK_CONTEXT_VAL="${SIP_TRUNK_CONTEXT:-from-trunk}"
SIP_TRUNK_OUTBOUND_NORM="$(printf '%s' "${SIP_TRUNK_OUTBOUND_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')"

if { [ "${SIP_TRUNK_ENABLED_NORM}" = "true" ] || [ "${SIP_TRUNK_ENABLED_NORM}" = "1" ] || [ "${SIP_TRUNK_ENABLED_NORM}" = "yes" ]; } && \
   [ -n "${SIP_TRUNK_HOST_VAL}" ] && [ -n "${SIP_TRUNK_USER_VAL}" ] && [ -n "${SIP_TRUNK_PASSWORD_VAL}" ]; then
    echo "[entrypoint] Configurando tronco SIP '${SIP_TRUNK_NAME_VAL}' (${SIP_TRUNK_HOST_VAL}:${SIP_TRUNK_PORT_VAL})"
    {
        printf '; Gerado automaticamente no boot do container via .env\n'
        printf '[%s]\n' "${SIP_TRUNK_NAME_VAL}"
        printf 'type=registration\n'
        printf 'transport=transport-udp\n'
        printf 'outbound_auth=%s\n' "${SIP_TRUNK_NAME_VAL}"
        printf 'server_uri=sip:%s:%s\n' "${SIP_TRUNK_HOST_VAL}" "${SIP_TRUNK_PORT_VAL}"
        printf 'client_uri=sip:%s@%s:%s\n' "${SIP_TRUNK_USER_VAL}" "${SIP_TRUNK_HOST_VAL}" "${SIP_TRUNK_PORT_VAL}"
        printf 'contact_user=%s\n' "${SIP_TRUNK_USER_VAL}"
        printf 'retry_interval=60\n'
        printf 'forbidden_retry_interval=600\n'
        printf 'expiration=300\n'
        printf 'line=yes\n'
        printf 'endpoint=%s\n\n' "${SIP_TRUNK_NAME_VAL}"

        printf '[%s]\n' "${SIP_TRUNK_NAME_VAL}"
        printf 'type=auth\n'
        printf 'auth_type=userpass\n'
        printf 'username=%s\n' "${SIP_TRUNK_USER_VAL}"
        printf 'password=%s\n\n' "${SIP_TRUNK_PASSWORD_VAL}"

        printf '[%s]\n' "${SIP_TRUNK_NAME_VAL}"
        printf 'type=aor\n'
        printf 'contact=sip:%s:%s\n' "${SIP_TRUNK_HOST_VAL}" "${SIP_TRUNK_PORT_VAL}"
        printf 'qualify_frequency=30\n\n'

        printf '[%s]\n' "${SIP_TRUNK_NAME_VAL}"
        printf 'type=endpoint\n'
        printf 'transport=transport-udp\n'
        printf 'context=%s\n' "${SIP_TRUNK_CONTEXT_VAL}"
        printf 'disallow=all\n'
        printf 'allow=ulaw,alaw\n'
        printf 'outbound_auth=%s\n' "${SIP_TRUNK_NAME_VAL}"
        printf 'aors=%s\n' "${SIP_TRUNK_NAME_VAL}"
        printf 'from_user=%s\n' "${SIP_TRUNK_USER_VAL}"
        printf 'from_domain=%s\n' "${SIP_TRUNK_HOST_VAL}"
        printf 'direct_media=no\n'
        printf 'rtp_symmetric=yes\n'
        printf 'force_rport=yes\n'
        printf 'rewrite_contact=yes\n'
        printf 'dtmf_mode=rfc4733\n'
        printf 'timers=no\n\n'

        printf '[%s]\n' "${SIP_TRUNK_NAME_VAL}"
        printf 'type=identify\n'
        printf 'endpoint=%s\n' "${SIP_TRUNK_NAME_VAL}"
        printf 'match=%s\n' "${SIP_TRUNK_HOST_VAL}"
    } > /etc/asterisk/pjsip_trunk.conf

    if [ "${SIP_TRUNK_OUTBOUND_NORM}" = "true" ] || [ "${SIP_TRUNK_OUTBOUND_NORM}" = "1" ] || [ "${SIP_TRUNK_OUTBOUND_NORM}" = "yes" ]; then
        {
            printf '[outbound-trunk]\n'
            printf '; Chamadas externas de saida (8+ digitos) via tronco SIP\n'
            printf 'exten => _XXXXXXXX.,1,NoOp(Chamada externa via %s -> ${EXTEN})\n' "${SIP_TRUNK_NAME_VAL}"
            printf ' same => n,Set(__AV_REC_STARTED=1)\n'
            printf ' same => n,MixMonitor(/var/spool/asterisk/monitor/${UNIQUEID}.wav,ab)\n'
            printf ' same => n,Set(CALLERID(num)=%s)\n' "${SIP_TRUNK_USER_VAL}"
            printf ' same => n,Dial(PJSIP/${EXTEN}@%s,60,tT)\n' "${SIP_TRUNK_NAME_VAL}"
            printf ' same => n,Hangup()\n\n'
            printf 'exten => _+XXXXXXXX.,1,NoOp(Chamada externa E164 via %s -> ${EXTEN})\n' "${SIP_TRUNK_NAME_VAL}"
            printf ' same => n,Set(__AV_REC_STARTED=1)\n'
            printf ' same => n,MixMonitor(/var/spool/asterisk/monitor/${UNIQUEID}.wav,ab)\n'
            printf ' same => n,Set(CALLERID(num)=%s)\n' "${SIP_TRUNK_USER_VAL}"
            printf ' same => n,Dial(PJSIP/${EXTEN:1}@%s,60,tT)\n' "${SIP_TRUNK_NAME_VAL}"
            printf ' same => n,Hangup()\n'
        } > /etc/asterisk/extensions_trunk.conf
    else
        printf '[outbound-trunk]\n; Discagem externa de saida desativada\n' > /etc/asterisk/extensions_trunk.conf
    fi
else
    printf '; Tronco SIP externo desativado (defina SIP_TRUNK_ENABLED=true no .env)\n' > /etc/asterisk/pjsip_trunk.conf
    printf '[outbound-trunk]\n; Tronco SIP externo desativado\n' > /etc/asterisk/extensions_trunk.conf
fi

# Arquivos customizáveis opcionais compartilhados via volume com a wfm-api
touch /etc/asterisk/custom/pjsip_custom.conf /etc/asterisk/custom/queues_custom.conf /etc/asterisk/custom/extensions_custom.conf
ln -sf /etc/asterisk/custom/pjsip_custom.conf /etc/asterisk/pjsip_custom.conf
ln -sf /etc/asterisk/custom/queues_custom.conf /etc/asterisk/queues_custom.conf
ln -sf /etc/asterisk/custom/extensions_custom.conf /etc/asterisk/extensions_custom.conf

chown -R asterisk:asterisk /var/run/asterisk /etc/asterisk /var/spool/asterisk /var/log/asterisk /var/lib/asterisk
chmod 600 /etc/asterisk/keys/asterisk.key /etc/asterisk/keys/asterisk.pem /etc/asterisk/pjsip_trunk.conf

exec "$@"
