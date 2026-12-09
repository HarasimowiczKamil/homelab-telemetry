from __future__ import annotations

from dataclasses import dataclass

_UNESCAPE_MAP = {
    "\\\\": "\\",
    "\\/": "/",
    "\\s": " ",
    "\\p": "|",
    "\\a": "\a",
    "\\b": "\b",
    "\\f": "\f",
    "\\n": "\n",
    "\\r": "\r",
    "\\t": "\t",
    "\\v": "\v",
}

_ESCAPE_SEQ = [
    ("\\", "\\\\"),
    ("/", "\\/"),
    (" ", "\\s"),
    ("|", "\\p"),
    ("\n", "\\n"),
    ("\r", "\\r"),
    ("\t", "\\t"),
]


def ts3_escape(value: str) -> str:
    out = value
    for src, dst in _ESCAPE_SEQ:
        out = out.replace(src, dst)
    return out


def ts3_unescape(value: str) -> str:
    result: list[str] = []
    i = 0
    length = len(value)
    while i < length:
        if value[i] == "\\" and i + 1 < length:
            pair = value[i : i + 2]
            if pair in _UNESCAPE_MAP:
                result.append(_UNESCAPE_MAP[pair])
                i += 2
                continue
        result.append(value[i])
        i += 1
    return "".join(result)


def parse_kv_line(line: str) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for token in line.strip().split(" "):
        if not token:
            continue
        if "=" in token:
            key, val = token.split("=", 1)
            parsed[key] = ts3_unescape(val)
        else:
            parsed[token] = ""
    return parsed


def parse_list_response(line: str) -> list[dict[str, str]]:
    stripped = line.strip()
    if not stripped:
        return []
    return [parse_kv_line(item) for item in stripped.split("|") if item.strip()]


@dataclass(frozen=True)
class Ts3Snapshot:
    clients_online: int
    query_clients_online: int
    channels_occupied: int | None = None


def parse_serverinfo(line: str) -> Ts3Snapshot:
    kv = parse_kv_line(line)
    if "virtualserver_clientsonline" not in kv:
        raise ValueError("Missing virtualserver_clientsonline in serverinfo response")

    total_clients = int(kv["virtualserver_clientsonline"])
    query_clients = int(kv.get("virtualserver_queryclientsonline", "0"))
    real_clients = max(total_clients - query_clients, 0)
    return Ts3Snapshot(clients_online=real_clients, query_clients_online=query_clients)


def parse_clientlist_stats(line: str) -> tuple[int, int]:
    """Returns (real_clients_count, occupied_channels_count) filtering out ServerQuery clients (client_type=1)."""
    clients = parse_list_response(line)
    real_clients = [c for c in clients if c.get("client_type") == "0"]
    occupied_channels = {c["cid"] for c in real_clients if c.get("cid")}
    return len(real_clients), len(occupied_channels)
