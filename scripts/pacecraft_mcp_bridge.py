"""Stdio-to-HTTP bridge between an MCP client and the Pacecraft MCP endpoint.

Claude Desktop starts this script as a local stdio MCP server; Claude Code can
use it too. Each stdin line is one JSON-RPC message, POSTed to ``<base>/mcp``
with the bearer token; the JSON response is written to stdout as one line.

Usage::

    python pacecraft_mcp_bridge.py --url http://<lan-ip>:8080

Rules: stdlib only (Python 3.10+). The token comes from a regular file inside
your home directory that only you can read (POSIX): ``~/.pacecraft/mcp-token``,
or the path in the environment variable ``PACECRAFT_MCP_TOKEN_FILE``. There is
no command-line option for it. The URL is rebuilt from a validated scheme, host
and port; its path is always ``/mcp``. Plain ``http://`` needs an IP literal; a
hostname needs ``https://`` with certificate verification. Before every
connection the host is resolved and refused unless every address is in an
explicit allowlist (loopback, private, shared 100.64/10, link-local, unique
local); the connection goes to the vetted address itself. No cookies, no
redirects, and neither the token nor message bodies are ever printed.
"""

from __future__ import annotations

import argparse
import base64
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import stat
import sys
import urllib.parse

TOKEN_PATTERN = re.compile(r"^pcmcp_[0-9a-f]{8}_[A-Za-z0-9_-]{43}$")
HOSTNAME_PATTERN = re.compile(
    r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)"
    r"(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*$"
)
MCP_PATH = "/mcp"
TOKEN_FILE_ENV = "PACECRAFT_MCP_TOKEN_FILE"
DEFAULT_TOKEN_FILE = "~/.pacecraft/mcp-token"
POSIX = os.name != "nt"  # mode and owner checks of the token file
# A write with a food lookup can take long; a timeout leaves its outcome open.
TIMEOUT_SECONDS = 180
TIMEOUT_MESSAGE = (
    "Bridge error: timeout; the outcome is unknown. Read the current state "
    "before retrying a write."
)
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
VERSION_META_KEY = "io.modelcontextprotocol/protocolVersion"
NAMED_METHODS = ("tools/call", "prompts/get", "resources/read", "skills/get")


class Refused(Exception):
    """A configuration or address the bridge will not use."""


class BadHeader(ValueError):
    """A message field that would have to be sent as a header contains CR or LF."""


class PinnedConnection(http.client.HTTPConnection):
    """Connects to a vetted address; TLS verifies the original hostname."""

    def __init__(self, host: str, port: int, ip: str, tls: bool) -> None:
        super().__init__(host, port, timeout=TIMEOUT_SECONDS)
        self._ip = ip
        self._context = ssl.create_default_context() if tls else None

    def connect(self) -> None:
        sock = socket.create_connection((self._ip, self.port), self.timeout)
        if self._context is not None:
            sock = self._context.wrap_socket(sock, server_hostname=self.host)
        self.sock = sock


def is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def check_host(host: str, tls: bool) -> None:
    """An IP literal, or over https a strictly formed host name."""
    if is_ip_literal(host):
        return
    if not tls:
        raise Refused("a hostname requires https://")
    if not HOSTNAME_PATTERN.match(host):
        raise Refused("invalid host name")


def parse_url(url: str) -> tuple[bool, str, int, str]:
    """Return (tls, host, port, path) or raise Refused."""
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
        host = parts.hostname
    except ValueError as exc:
        raise Refused("invalid URL") from exc
    if parts.scheme not in ("http", "https") or not host:
        raise Refused("URL must be http:// or https:// with a host")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise Refused("URL must not contain user information")
    if parts.query or parts.fragment:
        raise Refused("URL must not contain a query or fragment")
    if parts.path.rstrip("/") not in ("", MCP_PATH):
        raise Refused("URL path must be empty or /mcp")
    tls = parts.scheme == "https"
    host = host.lower()
    check_host(host, tls)
    if port is None:
        port = 443 if tls else 80
    if not 1 <= port <= 65535:
        raise Refused("invalid port")
    return tls, host, port, MCP_PATH


def ipv4_block(b: bytes) -> str | None:
    """The allowlisted block of a packed IPv4 address, else None."""
    if b[0] == 127:  # 127.0.0.0/8 loopback
        return "loopback"
    if b[0] == 10:  # 10.0.0.0/8
        return "10/8"
    if b[0] == 172 and 16 <= b[1] <= 31:  # 172.16.0.0/12
        return "172.16/12"
    if b[0] == 192 and b[1] == 168:  # 192.168.0.0/16
        return "192.168/16"
    if b[0] == 169 and b[1] == 254:  # 169.254.0.0/16 link-local
        return "169.254/16"
    if b[0] == 100 and 64 <= b[1] <= 127:  # 100.64.0.0/10 shared (CGNAT, tailnet)
        return "100.64/10"
    return None


def private_block(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> str | None:
    """Name the loopback or private block an address lies in, else None.

    An explicit allowlist on the packed bytes; IPv4-mapped IPv6 counts as IPv4.
    """
    address = getattr(address, "ipv4_mapped", None) or address
    b = address.packed
    if address.version == 4:
        return ipv4_block(b)
    if address == ipaddress.IPv6Address(1):  # ::1/128 loopback
        return "loopback"
    if (b[0] & 0xFE) == 0xFC:  # fc00::/7 unique local
        return "fc00::/7"
    if b[0] == 0xFE and (b[1] & 0xC0) == 0x80:  # fe80::/10 link-local
        return "fe80::/10"
    return None


def vet_address(host: str, port: int) -> str:
    """Resolve the host; return one address if all are loopback or private."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise Refused("host does not resolve") from exc
    addresses = []
    for info in infos:
        address = ipaddress.ip_address(str(info[4][0]).split("%", 1)[0])
        addresses.append(getattr(address, "ipv4_mapped", None) or address)
    if not addresses or any(private_block(a) is None for a in addresses):
        raise Refused("host resolves to a non-private address")
    return str(addresses[0])


def read_token(path: str) -> str:
    """Open a file inside the home directory, check the descriptor, then read it."""
    home = os.path.normcase(os.path.realpath(os.path.expanduser("~")))
    resolved = os.path.realpath(os.path.expanduser(path))
    try:
        inside = os.path.commonpath([home, os.path.normcase(resolved)]) == home
    except ValueError:
        inside = False
    if not inside:
        raise Refused("token file must be inside your home directory")
    fd = None
    try:
        fd = os.open(resolved, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise Refused("token file is not a regular file")
        if POSIX and (info.st_mode & 0o077 or info.st_uid != os.getuid()):
            raise Refused(
                "token file permission or owner problem: it must belong to the"
                " current user with no group or other access; chmod 600"
            )
        with os.fdopen(fd, encoding="utf-8") as handle:
            fd = None
            token = handle.read(256).strip()
    except OSError as exc:
        raise Refused("token file cannot be read") from exc
    finally:
        if fd is not None:
            os.close(fd)
    if not TOKEN_PATTERN.match(token):
        raise Refused("token file does not contain a valid token")
    return token


def rpc_error(msg_id: object, code: int, message: str) -> str:
    error = {"code": code, "message": message}
    return json.dumps({"jsonrpc": "2.0", "id": msg_id, "error": error})


def header_value(value: str) -> str:
    """Plain visible ASCII as is, anything else Base64-wrapped; CR/LF refused."""
    if "\r" in value or "\n" in value:
        raise BadHeader("line break in header value")
    if all(0x20 <= ord(char) <= 0x7E for char in value):
        return value
    return "=?base64?" + base64.b64encode(value.encode("utf-8")).decode("ascii") + "?="


def request_headers(message: dict, token: str) -> dict[str, str]:
    """Headers for one POST; the Mcp-* ones mirror the message (MCP 2026-07-28)."""
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "Authorization": f"Bearer {token}",
    }
    method = message.get("method")
    params = message.get("params")
    params = params if isinstance(params, dict) else {}
    if isinstance(method, str):
        headers["Mcp-Method"] = header_value(method)
    if method in NAMED_METHODS:
        names = (params.get("name"), params.get("uri"))
        name = next((value for value in names if isinstance(value, str)), None)
        if name is not None:
            headers["Mcp-Name"] = header_value(name)
    meta = params.get("_meta")
    version = meta.get(VERSION_META_KEY) if isinstance(meta, dict) else None
    if isinstance(version, str):
        headers["MCP-Protocol-Version"] = header_value(version)
    return headers


def post(
    target: tuple[bool, str, int, str], line: str, headers: dict[str, str]
) -> str | None:
    """POST one message; return the response line, or None for 202/204."""
    tls, host, port, path = target
    conn = PinnedConnection(host, port, vet_address(host, port), tls)
    try:
        conn.request("POST", path, body=line.encode("utf-8"), headers=headers)
        response = conn.getresponse()
        body = response.read(MAX_RESPONSE_BYTES + 1)
        if response.status in (202, 204):
            return None
        content_type = (
            (response.getheader("Content-Type") or "").split(";")[0].strip().lower()
        )
        if content_type == "text/event-stream":
            raise Refused("unsupported content type text/event-stream")
        if len(body) > MAX_RESPONSE_BYTES:
            raise Refused("response too large")
        text = body.decode("utf-8", "replace").strip()
        try:
            parsed = json.loads(text)
        except ValueError:
            parsed = None
        if parsed is not None and "\n" in text:
            text = json.dumps(parsed, ensure_ascii=False)
        if response.status == 200 and parsed is None:
            raise Refused("response is not JSON")
        if response.status == 200 or (isinstance(parsed, dict) and "jsonrpc" in parsed):
            return text
        raise Refused(f"HTTP {response.status}")
    finally:
        conn.close()


def handle(target: tuple[bool, str, int, str], token: str, line: str) -> str | None:
    """Return the stdout line for one input line, or None to write nothing."""
    try:
        message = json.loads(line)
    except ValueError:
        message = None
    if not isinstance(message, dict):
        return rpc_error(None, -32700, "Parse error")
    try:
        return post(target, line, request_headers(message, token))
    except (OSError, http.client.HTTPException, ValueError, Refused) as exc:
        label = str(exc) if isinstance(exc, Refused) else type(exc).__name__
        print(f"pacecraft-mcp-bridge: {label}", file=sys.stderr, flush=True)
        if "id" not in message:
            return None
        code = -32600 if isinstance(exc, BadHeader) else -32000
        text = (
            TIMEOUT_MESSAGE
            if isinstance(exc, TimeoutError)
            else f"Bridge error: {label}"
        )
        return rpc_error(message["id"], code, text)


def run(target: tuple[bool, str, int, str], token: str) -> None:
    for raw in sys.stdin:
        line = raw.strip()
        reply = handle(target, token, line) if line else None
        if reply is not None:
            print(reply, flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Pacecraft MCP stdio bridge")
    parser.add_argument("--url", required=True, help="base URL of the Pacecraft app")
    args = parser.parse_args(argv)
    try:
        target = parse_url(args.url)
        vet_address(target[1], target[2])
        token = read_token(os.environ.get(TOKEN_FILE_ENV) or DEFAULT_TOKEN_FILE)
    except Refused as exc:
        print(f"pacecraft-mcp-bridge: {exc}", file=sys.stderr)
        return 2
    for stream in (sys.stdin, sys.stdout):
        getattr(stream, "reconfigure", lambda **_: None)(encoding="utf-8")
    run(target, token)
    return 0


if __name__ == "__main__":
    sys.exit(main())
