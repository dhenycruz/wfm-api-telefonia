"""
Daemon da Ponte AMI (Asterisk Manager Interface) na porta 5038.
Mantém conexão TCP persistente com o Asterisk, alimenta o Redis com o estado
em tempo real, grava histórico WFM no PostgreSQL e emite eventos Socket.IO.
"""

from __future__ import annotations

import logging
import os
import signal
import socket
import sys
import time
from pathlib import Path

import redis
from flask_socketio import SocketIO

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app import app
from ami_worker.event_processor import AmiEventProcessor
from config import Config
from services.ami_client import AmiError, format_ami_action, parse_ami_packet
from services.session_service import expire_inactive_sessions
from services.telephony_service import open_ami_client

logging.basicConfig(
    level=os.getenv("AMI_WORKER_LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("ami_worker")

RECONCILE_INTERVAL_SECONDS = int(os.getenv("AMI_RECONCILE_INTERVAL_SECONDS", "15"))
HEARTBEAT_INTERVAL_SECONDS = int(os.getenv("AMI_HEARTBEAT_INTERVAL_SECONDS", "8"))
INTRADAY_INTERVAL_SECONDS = int(os.getenv("INTRADAY_SNAPSHOT_INTERVAL_SECONDS", "300"))
SESSION_SWEEP_INTERVAL_SECONDS = int(os.getenv("SESSION_SWEEP_INTERVAL_SECONDS", "30"))


class AmiBridgeWorker:
    def __init__(self) -> None:
        self.running = True
        self.redis_client = None
        if Config.REDIS_URL:
            self.redis_client = redis.from_url(
                Config.REDIS_URL,
                decode_responses=True,
                socket_connect_timeout=3,
            )

        self.sio = SocketIO(message_queue=Config.REDIS_URL) if Config.REDIS_URL else None
        self.processor = AmiEventProcessor(
            redis_client=self.redis_client,
            emit_fn=self._emit_socketio,
            server_name=Config.ASTERISK_SERVER_NAME,
            disconnect_stale_cb=self._disconnect_stale_operator,
        )

    def _disconnect_stale_operator(self, ramal: str, queues: list[str]) -> None:
        if not queues:
            return
        try:
            with open_ami_client() as ami:
                for q_code in queues:
                    ami.queue_remove(queue=q_code, interface=f"PJSIP/{ramal}")
            logger.info("Ramal offline sem sessão ativa '%s' removido das filas %s.", ramal, queues)
        except (AmiError, OSError) as exc:
            logger.warning("Não foi possível remover ramal órfão '%s' das filas %s: %s", ramal, queues, exc)

    def _emit_socketio(self, event_name: str, payload: dict) -> None:
        if self.sio is not None:
            self.sio.emit(event_name, payload)

    def stop(self, *_args) -> None:
        logger.info("Encerrando Worker Ponte AMI...")
        self.running = False

    def run_forever(self) -> None:
        backoff = 2
        while self.running:
            try:
                self._connect_and_stream()
                backoff = 2
            except (OSError, AmiError) as exc:
                logger.warning("Desconectado da AMI (%s:%s): %s. Reconectando em %ss...", Config.AMI_HOST, Config.AMI_PORT, exc, backoff)
                with app.app_context():
                    self.processor.update_heartbeat(False, Config.AMI_HOST, Config.AMI_PORT)
            except Exception as exc:
                logger.exception("Erro inesperado no Worker AMI: %s", exc)

            if self.running:
                time.sleep(backoff)
                backoff = min(15, backoff * 2)

    def _connect_and_stream(self) -> None:
        logger.info("Conectando à AMI em %s:%s...", Config.AMI_HOST, Config.AMI_PORT)
        sock = socket.create_connection((Config.AMI_HOST, Config.AMI_PORT), timeout=5.0)
        sock.settimeout(2.0)

        buffer = ""
        try:
            # Lê banner inicial
            while "\r\n" not in buffer:
                chunk = sock.recv(4096)
                if not chunk:
                    raise AmiError("AMI encerrou conexão antes do banner.")
                buffer += chunk.decode("utf-8", errors="replace")
            banner, buffer = buffer.split("\r\n", 1)
            logger.info("Banner AMI: %s", banner.strip())

            # Login com Events: on
            sock.sendall(
                format_ami_action(
                    "Login",
                    {
                        "Username": Config.AMI_USER,
                        "Secret": Config.AMI_SECRET,
                        "Events": "on",
                    },
                )
            )

            authenticated = False
            last_heartbeat = 0.0
            last_reconcile = 0.0
            last_intraday = time.monotonic()
            last_session_sweep = time.monotonic()

            while self.running:
                now_mono = time.monotonic()

                if authenticated and (now_mono - last_heartbeat) >= HEARTBEAT_INTERVAL_SECONDS:
                    sock.sendall(format_ami_action("Ping"))
                    with app.app_context():
                        self.processor.update_heartbeat(True, Config.AMI_HOST, Config.AMI_PORT)
                    last_heartbeat = now_mono

                if authenticated and (now_mono - last_reconcile) >= RECONCILE_INTERVAL_SECONDS:
                    sock.sendall(format_ami_action("QueueStatus"))
                    last_reconcile = now_mono

                if authenticated and (now_mono - last_session_sweep) >= SESSION_SWEEP_INTERVAL_SECONDS:
                    with app.app_context():
                        try:
                            expire_inactive_sessions()
                        except Exception as exc:
                            logger.warning("Falha ao expirar sessões inativas no worker: %s", exc)
                    last_session_sweep = now_mono

                if authenticated and (now_mono - last_intraday) >= INTRADAY_INTERVAL_SECONDS:
                    with app.app_context():
                        count = self.processor.persist_intraday_snapshot()
                        logger.info("Snapshot intraday gravado (%s filas).", count)
                    last_intraday = now_mono

                try:
                    chunk = sock.recv(8192)
                    if not chunk:
                        raise AmiError("Socket AMI fechado pelo servidor.")
                    buffer += chunk.decode("utf-8", errors="replace")
                except socket.timeout:
                    continue

                while "\r\n\r\n" in buffer:
                    raw_block, buffer = buffer.split("\r\n\r\n", 1)
                    packet = parse_ami_packet(raw_block)
                    if not packet:
                        continue

                    if not authenticated and "Response" in packet:
                        if packet.get("Response") != "Success":
                            raise AmiError(packet.get("Message") or "Falha de autenticação na AMI.")
                        authenticated = True
                        logger.info("Autenticado na AMI como '%s'. Solicitando estado inicial...", Config.AMI_USER)
                        sock.sendall(format_ami_action("QueueStatus"))
                        with app.app_context():
                            self.processor.update_heartbeat(True, Config.AMI_HOST, Config.AMI_PORT)
                        last_heartbeat = time.monotonic()
                        last_reconcile = time.monotonic()
                        continue

                    if "Event" in packet:
                        with app.app_context():
                            self.processor.process_event(packet)
        finally:
            try:
                sock.sendall(format_ami_action("Logoff"))
            except OSError:
                pass
            sock.close()


def main() -> None:
    worker = AmiBridgeWorker()
    signal.signal(signal.SIGINT, worker.stop)
    signal.signal(signal.SIGTERM, worker.stop)
    worker.run_forever()


if __name__ == "__main__":
    main()
