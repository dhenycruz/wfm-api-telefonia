"""
Cliente síncrono e parser de protocolo AMI (Asterisk Manager Interface - porta 5038).
Usado tanto pelo Worker de eventos quanto pelas rotas HTTP de controle do operador.
"""

from __future__ import annotations

import socket
import uuid
from typing import Any, Dict, List, Optional


def parse_ami_packet(raw_block: str) -> Dict[str, str]:
    """Converte um bloco AMI terminado em linha dupla em dicionário Key: Value."""
    parsed: Dict[str, str] = {}
    output_lines: List[str] = []

    for line in raw_block.splitlines():
        line = line.rstrip("\r")
        if not line:
            continue
        if line.startswith("Output:"):
            output_lines.append(line.split("Output:", 1)[1].strip())
            continue
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip()
        value = value.strip()
        if key in parsed:
            parsed[key] = f"{parsed[key]}\n{value}"
        else:
            parsed[key] = value

    if output_lines:
        parsed["Output"] = "\n".join(output_lines)

    return parsed


def format_ami_action(action: str, params: Optional[Dict[str, Any]] = None) -> bytes:
    """Serializa uma Action AMI válida terminada com CRLF duplo."""
    lines = [f"Action: {action}"]
    if params:
        for key, value in params.items():
            if value is None:
                continue
            lines.append(f"{key}: {value}")
    return ("\r\n".join(lines) + "\r\n\r\n").encode("utf-8")


def extract_ramal_from_interface(interface: Optional[str]) -> str:
    """Extrai o ramal de uma interface Asterisk (ex: 'PJSIP/1001' -> '1001')."""
    if not interface:
        return ""
    raw = str(interface).strip()
    if "/" in raw:
        raw = raw.split("/", 1)[1]
    if "@" in raw:
        raw = raw.split("@", 1)[0]
    if "-" in raw:
        raw = raw.split("-", 1)[0]
    return raw.strip()


class AmiError(RuntimeError):
    """Erro de comunicação ou rejeição de comando na interface AMI."""


class AmiSyncClient:
    """Conexão TCP curta à AMI para executar comandos sob demanda com segurança."""

    def __init__(
        self,
        host: str,
        port: int,
        username: str,
        secret: str,
        timeout: float = 5.0,
    ) -> None:
        self.host = host
        self.port = int(port)
        self.username = username
        self.secret = secret
        self.timeout = timeout
        self._sock: Optional[socket.socket] = None
        self._buffer = ""

    def __enter__(self) -> "AmiSyncClient":
        self.connect()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def connect(self) -> None:
        self._sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        self._sock.settimeout(self.timeout)
        # Lê banner inicial ("Asterisk Call Manager/...")
        self._read_until("\r\n")
        resp = self.send_action(
            "Login",
            {
                "Username": self.username,
                "Secret": self.secret,
                "Events": "off",
            },
        )
        if resp.get("Response") != "Success":
            raise AmiError(resp.get("Message") or "Falha de autenticação na AMI do Asterisk.")

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.sendall(format_ami_action("Logoff"))
            except OSError:
                pass
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    def _read_until(self, delimiter: str) -> str:
        assert self._sock is not None
        while delimiter not in self._buffer:
            chunk = self._sock.recv(4096)
            if not chunk:
                raise AmiError("Conexão encerrada pela AMI do Asterisk.")
            self._buffer += chunk.decode("utf-8", errors="replace")
        head, self._buffer = self._buffer.split(delimiter, 1)
        return head

    def read_packet(self) -> Dict[str, str]:
        while True:
            raw = self._read_until("\r\n\r\n")
            packet = parse_ami_packet(raw)
            if packet:
                return packet

    def send_action(
        self,
        action: str,
        params: Optional[Dict[str, Any]] = None,
        expect_event_list: bool = False,
    ) -> Dict[str, Any]:
        if self._sock is None:
            raise AmiError("Cliente AMI não conectado.")

        action_id = str((params or {}).get("ActionID") or uuid.uuid4().hex[:12])
        payload = dict(params or {})
        payload["ActionID"] = action_id

        self._sock.sendall(format_ami_action(action, payload))

        main_response: Optional[Dict[str, str]] = None
        events: List[Dict[str, str]] = []

        while True:
            pkt = self.read_packet()
            if pkt.get("ActionID") and pkt.get("ActionID") != action_id:
                continue

            if "Response" in pkt and main_response is None:
                main_response = pkt
                if not expect_event_list or pkt.get("Response") != "Success":
                    break
                continue

            if "Event" in pkt:
                events.append(pkt)
                if pkt.get("EventList") == "Complete" or pkt.get("Event", "").endswith("Complete"):
                    break

        result: Dict[str, Any] = dict(main_response or {})
        if expect_event_list:
            result["events"] = events
        return result

    def queue_add(self, queue: str, interface: str, member_name: str = "", paused: bool = False, penalty: int = 0) -> Dict[str, Any]:
        return self.send_action(
            "QueueAdd",
            {
                "Queue": queue,
                "Interface": interface,
                "MemberName": member_name or interface,
                "StateInterface": interface,
                "Penalty": penalty,
                "Paused": "true" if paused else "false",
            },
        )

    def queue_remove(self, queue: str, interface: str) -> Dict[str, Any]:
        return self.send_action(
            "QueueRemove",
            {
                "Queue": queue,
                "Interface": interface,
            },
        )

    def queue_pause(self, interface: str, paused: bool, reason: str = "", queue: Optional[str] = None) -> Dict[str, Any]:
        params: Dict[str, Any] = {
            "Interface": interface,
            "Paused": "true" if paused else "false",
            "Reason": reason or ("Pausa" if paused else "Retorno"),
        }
        if queue:
            params["Queue"] = queue
        return self.send_action("QueuePause", params)

    def originate(
        self,
        channel: str,
        exten: str,
        context: str = "from-internal",
        priority: int = 1,
        caller_id: str = "",
        timeout_ms: int = 30000,
    ) -> Dict[str, Any]:
        return self.send_action(
            "Originate",
            {
                "Channel": channel,
                "Exten": exten,
                "Context": context,
                "Priority": priority,
                "CallerID": caller_id or None,
                "Timeout": timeout_ms,
                "Async": "true",
            },
        )

    def hangup(self, channel: str, cause: int = 16) -> Dict[str, Any]:
        return self.send_action("Hangup", {"Channel": channel, "Cause": cause})

    def core_show_channels(self) -> List[Dict[str, str]]:
        resp = self.send_action("CoreShowChannels", expect_event_list=True)
        return list(resp.get("events") or [])

    def blind_transfer(self, channel: str, context: str, exten: str) -> Dict[str, Any]:
        return self.send_action(
            "BlindTransfer",
            {
                "Channel": channel,
                "Context": context,
                "Exten": exten,
            },
        )

    def redirect(self, channel: str, context: str, exten: str, priority: int = 1) -> Dict[str, Any]:
        return self.send_action(
            "Redirect",
            {
                "Channel": channel,
                "Context": context,
                "Exten": exten,
                "Priority": priority,
            },
        )

    def bridge(self, channel1: str, channel2: str, tone: str = "no") -> Dict[str, Any]:
        return self.send_action(
            "Bridge",
            {
                "Channel1": channel1,
                "Channel2": channel2,
                "Tone": tone,
            },
        )

    def db_put(self, family: str, key: str, val: str) -> Dict[str, Any]:
        return self.send_action(
            "DBPut",
            {
                "Family": family,
                "Key": key,
                "Val": val,
            },
        )

    def command(self, cmd: str) -> Dict[str, Any]:
        return self.send_action("Command", {"Command": cmd})
