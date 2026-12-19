FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive \
    TZ=America/Sao_Paulo

RUN apt-get update && apt-get install -y --no-install-recommends \
    asterisk \
    asterisk-modules \
    asterisk-core-sounds-en-gsm \
    asterisk-moh-opsound-wav \
    ca-certificates \
    curl \
    gettext-base \
    openssl \
    tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && rm -rf /var/lib/asterisk/moh \
    && ln -s /usr/share/asterisk/moh /var/lib/asterisk/moh

RUN mkdir -p /etc/asterisk/templates /etc/asterisk/keys /etc/asterisk/sounds_defaults /var/spool/asterisk/monitor /var/log/asterisk \
    && chown -R asterisk:asterisk /etc/asterisk /var/spool/asterisk /var/log/asterisk /var/lib/asterisk

COPY config/modules.conf /etc/asterisk/modules.conf
COPY config/logger.conf /etc/asterisk/logger.conf
COPY config/musiconhold.conf /etc/asterisk/musiconhold.conf
COPY templates/ /etc/asterisk/templates/
COPY sounds/ /etc/asterisk/sounds_defaults/
COPY entrypoint.sh /entrypoint.sh

RUN sed -i 's/\r$//' /entrypoint.sh && chmod +x /entrypoint.sh

ENTRYPOINT ["/entrypoint.sh"]
CMD ["asterisk", "-f", "-U", "asterisk", "-G", "asterisk", "-vvv"]
