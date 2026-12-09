from __future__ import annotations

import logging
import socket
import time
from typing import Protocol

import paramiko

from .parser import (
    Ts3Snapshot,
    parse_clientlist_stats,
    parse_kv_line,
    parse_serverinfo,
    ts3_escape,
)

logger = logging.getLogger(__name__)


class Ts3QueryError(RuntimeError):
    pass


class _Transport(Protocol):
    def send_command(self, cmd: str) -> list[str]: ...
    def close(self) -> None: ...


class RawTcpTransport:
    def __init__(self, host: str, port: int, timeout: float = 10.0) -> None:
        self._sock = socket.create_connection((host, port), timeout=timeout)
        self._sock.settimeout(timeout)
        self._file = self._sock.makefile("rwb", buffering=0)
        # Consume TS3 greeting (2 lines: "TS3" and welcome banner)
        self._read_line()
        self._read_line()

    def _read_line(self) -> str:
        raw = self._file.readline()
        if not raw:
            raise Ts3QueryError("Unexpected EOF from TS3 ServerQuery")
        return raw.decode("utf-8", errors="replace").strip()

    def send_command(self, cmd: str) -> list[str]:
        self._file.write((cmd + "\n").encode("utf-8"))
        lines: list[str] = []
        while True:
            line = self._read_line()
            if not line:
                continue
            if line.startswith("error "):
                err = parse_kv_line(line[len("error ") :])
                err_id = err.get("id", "-1")
                if err_id != "0":
                    raise Ts3QueryError(f"TS3 error id={err_id} msg={err.get('msg', '')}")
                return lines
            lines.append(line)

    def close(self) -> None:
        try:
            self._file.write(b"quit\n")
        except OSError:
            pass
        try:
            self._file.close()
        except OSError:
            pass
        try:
            self._sock.close()
        except OSError:
            pass


class SshQueryTransport:
    def __init__(self, host: str, port: int, username: str, password: str, timeout: float = 10.0) -> None:
        self._client = paramiko.SSHClient()
        self._client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        self._client.connect(
            hostname=host,
            port=port,
            username=username,
            password=password,
            timeout=timeout,
            look_for_keys=False,
            allow_agent=False,
        )
        self._chan = self._client.invoke_shell()
        self._chan.settimeout(timeout)
        self._buf = ""
        # Drain initial TS3 banner
        self._drain_until_banner(timeout)

    def _drain_until_banner(self, timeout: float) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._chan.recv_ready():
                self._buf += self._chan.recv(4096).decode("utf-8", errors="replace")
                if "Welcome to the TeamSpeak 3 ServerQuery interface" in self._buf:
                    idx = self._buf.find("\n", self._buf.find("Welcome to the TeamSpeak 3 ServerQuery interface"))
                    self._buf = self._buf[idx + 1 :] if idx != -1 else ""
                    return
            time.sleep(0.05)

    def send_command(self, cmd: str) -> list[str]:
        self._chan.sendall((cmd + "\n").encode("utf-8"))
        lines: list[str] = []
        while True:
            while "\n" not in self._buf:
                chunk = self._chan.recv(4096)
                if not chunk:
                    raise Ts3QueryError("Unexpected EOF from TS3 SSH ServerQuery")
                self._buf += chunk.decode("utf-8", errors="replace")
            line, self._buf = self._buf.split("\n", 1)
            line = line.strip()
            if not line:
                continue
            if line.startswith("error "):
                err = parse_kv_line(line[len("error ") :])
                err_id = err.get("id", "-1")
                if err_id != "0":
                    raise Ts3QueryError(f"TS3 SSH error id={err_id} msg={err.get('msg', '')}")
                return lines
            lines.append(line)

    def close(self) -> None:
        try:
            self._chan.sendall(b"quit\n")
        except OSError:
            pass
        try:
            self._chan.close()
        except Exception:
            pass
        try:
            self._client.close()
        except Exception:
            pass


class Ts3CollectorClient:
    def __init__(
        self,
        host: str,
        port: int,
        protocol: str = "tcp",
        username: str = "",
        password: str = "",
        voice_port: int | None = 9987,
        sid: int | None = None,
        collect_channels: bool = True,
        timeout: float = 10.0,
    ) -> None:
        self.host = host
        self.port = port
        self.protocol = protocol.lower()
        self.username = username
        self.password = password
        self.voice_port = voice_port
        self.sid = sid
        self.collect_channels = collect_channels
        self.timeout = timeout

    def _open_transport(self) -> _Transport:
        if self.protocol == "ssh":
            return SshQueryTransport(
                host=self.host,
                port=self.port,
                username=self.username,
                password=self.password,
                timeout=self.timeout,
            )
        if self.protocol == "tcp":
            transport = RawTcpTransport(host=self.host, port=self.port, timeout=self.timeout)
            if self.username:
                transport.send_command(f"login {ts3_escape(self.username)} {ts3_escape(self.password)}")
            return transport
        raise ValueError(f"Unsupported TS3_PROTOCOL: {self.protocol}")

    def collect(self) -> Ts3Snapshot:
        transport = self._open_transport()
        try:
            if self.sid is not None:
                transport.send_command(f"use sid={self.sid}")
            elif self.voice_port is not None:
                transport.send_command(f"use port={self.voice_port}")
            else:
                transport.send_command("use sid=1")

            info_lines = transport.send_command("serverinfo")
            if not info_lines:
                raise Ts3QueryError("Empty serverinfo response")
            snapshot = parse_serverinfo(info_lines[0])

            channels_occupied: int | None = None
            clients_online = snapshot.clients_online
            if self.collect_channels:
                try:
                    cl_lines = transport.send_command("clientlist")
                    if cl_lines:
                        cl_count, channels_occupied = parse_clientlist_stats(cl_lines[0])
                        clients_online = cl_count
                    else:
                        channels_occupied = 0
                except Ts3QueryError as exc:
                    logger.debug("clientlist skipped (%s); using serverinfo counts only", exc)

            return Ts3Snapshot(
                clients_online=clients_online,
                query_clients_online=snapshot.query_clients_online,
                channels_occupied=channels_occupied,
            )
        finally:
            transport.close()
