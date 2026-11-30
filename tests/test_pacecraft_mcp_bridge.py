"""Tests for the stdio-to-HTTP MCP bridge (MD7); no real network is used."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import socket
import stat
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

_SPEC = importlib.util.spec_from_file_location(
    "pacecraft_mcp_bridge",
    Path(__file__).resolve().parents[1] / "scripts/pacecraft_mcp_bridge.py",
)
assert _SPEC is not None and _SPEC.loader is not None
bridge = importlib.util.module_from_spec(_SPEC)
sys.modules["pacecraft_mcp_bridge"] = bridge
_SPEC.loader.exec_module(bridge)

FAKE_TOKEN = "pcmcp_0123abcd_" + "x" * 43
REQUEST = '{"jsonrpc":"2.0","id":7,"method":"tools/list"}'
NOTIFICATION = '{"jsonrpc":"2.0","method":"notifications/initialized"}'


def resolved(*addresses: str):
    infos = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, 0)) for a in addresses]
    return mock.patch.object(socket, "getaddrinfo", return_value=infos)


@contextlib.contextmanager
def home_tmp():
    """A temporary directory that is also the home directory (token files live there)."""
    with (
        tempfile.TemporaryDirectory() as tmp,
        mock.patch.dict(os.environ, {"HOME": tmp, "USERPROFILE": tmp}),
    ):
        yield tmp


def fake_connection(
    status: int = 200,
    body: bytes = b"",
    error: Exception | None = None,
    content_type: str = "application/json",
):
    """Return a PinnedConnection stand-in and the list of calls it received."""
    calls: list[dict] = []

    class FakeConnection:
        def __init__(self, host, port, ip, tls):
            calls.append({"host": host, "port": port, "ip": ip, "tls": tls})

        def request(self, method, path, body=None, headers=None):
            if error is not None:
                raise error
            calls[-1].update(method=method, path=path, body=body, headers=headers)

        def getresponse(self):
            response = mock.Mock(status=status)
            response.read.return_value = body
            response.getheader.return_value = content_type
            return response

        def close(self):
            pass

    return FakeConnection, calls


def run_bridge(url, lines, *, token=FAKE_TOKEN, addresses=("192.168.1.20",), conn=None):
    """Run main() with a temporary token file; return (exit code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    conn = conn or fake_connection(200, b"{}")[0]
    with home_tmp() as tmp:
        token_file = Path(tmp) / "token"
        token_file.write_text(token + "\n", encoding="utf-8")
        if os.name != "nt":
            token_file.chmod(0o600)
        with (
            resolved(*addresses),
            mock.patch.dict(os.environ, {bridge.TOKEN_FILE_ENV: str(token_file)}),
            mock.patch.object(bridge, "PinnedConnection", conn),
            mock.patch.object(sys, "stdin", io.StringIO("\n".join(lines) + "\n")),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = bridge.main(["--url", url])
    return code, out.getvalue(), err.getvalue()


class UrlPolicyTests(unittest.TestCase):
    def test_http_ip_literal_is_accepted(self):
        conn, calls = fake_connection(200, b'{"ok":1}')
        code, out, _ = run_bridge("http://192.168.1.20:8080", [REQUEST], conn=conn)
        self.assertEqual(code, 0)
        self.assertEqual(out, '{"ok":1}\n')
        self.assertEqual(calls[0]["path"], "/mcp")
        self.assertEqual((calls[0]["ip"], calls[0]["port"]), ("192.168.1.20", 8080))

    def test_path_is_always_mcp_and_other_paths_are_refused(self):
        for url in ("http://10.0.0.5", "http://10.0.0.5/", "http://10.0.0.5/mcp/"):
            with self.subTest(url=url):
                self.assertEqual(bridge.parse_url(url)[3], "/mcp")
        for url in (
            "http://10.0.0.5/admin",
            "http://10.0.0.5/mcp/x",
            "http://10.0.0.5//mcp",
        ):
            with self.subTest(url=url), self.assertRaises(bridge.Refused):
                bridge.parse_url(url)

    def test_host_is_validated_and_lowercased_and_port_defaults(self):
        self.assertEqual(
            bridge.parse_url("https://Pacecraft.Example.TS.net"),
            (True, "pacecraft.example.ts.net", 443, "/mcp"),
        )
        self.assertEqual(bridge.parse_url("http://10.0.0.5")[2], 80)
        self.assertEqual(
            bridge.parse_url("http://[::1]:9000"), (False, "::1", 9000, "/mcp")
        )

    def test_malformed_hosts_and_ports_are_refused(self):
        for url in (
            "https://-bad.example.net",
            "https://bad_name.example.net",
            "https://exa mple.net",
            "https://" + "a" * 64 + ".example.net",
            "http://10.0.0.5:0",
            "http://10.0.0.5:65536",
            "http://10.0.0.5:abc",
        ):
            with self.subTest(url=url), self.assertRaises(bridge.Refused):
                bridge.parse_url(url)

    def test_http_hostname_is_refused_before_sending(self):
        conn, calls = fake_connection()
        code, out, err = run_bridge("http://pacecraft.local", [REQUEST], conn=conn)
        self.assertEqual((code, out, calls), (2, "", []))
        self.assertIn("https", err)

    def test_https_hostname_with_private_address_is_accepted(self):
        conn, calls = fake_connection(200, b"{}")
        code, _, _ = run_bridge(
            "https://pacecraft.example.ts.net",
            [REQUEST],
            addresses=("100.64.0.9",),
            conn=conn,
        )
        self.assertEqual(code, 0)
        self.assertEqual(calls[0]["host"], "pacecraft.example.ts.net")
        self.assertEqual(
            (calls[0]["ip"], calls[0]["port"], calls[0]["tls"]),
            ("100.64.0.9", 443, True),
        )

    def test_https_hostname_resolving_public_is_refused(self):
        conn, calls = fake_connection()
        code, out, _ = run_bridge(
            "https://pacecraft.example.org",
            [REQUEST],
            addresses=("93.184.216.34",),
            conn=conn,
        )
        self.assertEqual((code, out, calls), (2, "", []))

    def test_one_public_address_among_several_is_refused(self):
        conn, calls = fake_connection()
        code, _, _ = run_bridge(
            "https://pacecraft.example.org",
            [REQUEST],
            addresses=("192.168.1.20", "93.184.216.34"),
            conn=conn,
        )
        self.assertEqual((code, calls), (2, []))

    def test_ipv4_mapped_private_address_is_accepted(self):
        with resolved("::ffff:192.168.1.20"):
            self.assertEqual(bridge.vet_address("host", 443), "192.168.1.20")
        with resolved("::ffff:93.184.216.34"), self.assertRaises(bridge.Refused):
            bridge.vet_address("host", 443)

    def test_loopback_private_shared_and_link_local_addresses_are_accepted(self):
        for address in (
            "127.0.0.1",
            "10.1.2.3",
            "172.16.0.1",
            "172.31.255.254",
            "192.168.1.20",
            "169.254.1.1",
            "100.64.0.9",
            "100.127.255.254",
            "fd00::1",
            "fe80::1",
            "::1",
        ):
            with self.subTest(address=address), resolved(address):
                self.assertEqual(bridge.vet_address("host", 443), address)

    def test_mapped_private_address_is_judged_as_ipv4(self):
        with resolved("::ffff:10.0.0.1"):
            self.assertEqual(bridge.vet_address("host", 443), "10.0.0.1")

    def test_other_addresses_are_refused(self):
        for address in (
            "8.8.8.8",
            "2606:4700::1111",
            "224.0.0.1",
            "ff02::1",
            "0.0.0.0",
            "172.15.0.1",
            "172.32.0.1",
            "100.63.255.255",
            "100.128.0.1",
            "192.0.0.9",
            "192.169.0.1",
            "2001:0::1",  # Teredo, inside 2001::/23
            "64:ff9b:1::1",  # local-use NAT64
            "64:ff9b::808:808",  # well-known NAT64 of a public IPv4 address
            "2002::1",  # 6to4
            "::",
            "fec0::1",
        ):
            with (
                self.subTest(address=address),
                resolved(address),
                self.assertRaises(bridge.Refused),
            ):
                bridge.vet_address("host", 443)

    def test_url_with_userinfo_query_or_fragment_is_refused(self):
        for url in (
            "http://user:pw@192.168.1.20",
            "http://192.168.1.20?x=1",
            "http://192.168.1.20#frag",
            "ftp://192.168.1.20",
        ):
            with self.subTest(url=url), self.assertRaises(bridge.Refused):
                bridge.parse_url(url)

    def test_connection_is_pinned_to_the_vetted_address(self):
        with mock.patch.object(socket, "create_connection") as create:
            bridge.PinnedConnection(
                "pacecraft.example.ts.net", 443, "100.64.0.9", False
            ).connect()
        create.assert_called_once_with(("100.64.0.9", 443), bridge.TIMEOUT_SECONDS)
        context = mock.Mock()
        with (
            mock.patch.object(socket, "create_connection"),
            mock.patch.object(
                bridge.ssl, "create_default_context", return_value=context
            ),
        ):
            bridge.PinnedConnection(
                "pacecraft.example.ts.net", 443, "100.64.0.9", True
            ).connect()
        self.assertEqual(
            context.wrap_socket.call_args.kwargs,
            {"server_hostname": "pacecraft.example.ts.net"},
        )


class TokenFileTests(unittest.TestCase):
    def test_bad_token_is_refused_without_echoing_content(self):
        bad = "not-a-token-SECRETCONTENT"
        code, out, err = run_bridge("http://192.168.1.20", [REQUEST], token=bad)
        self.assertEqual((code, out), (2, ""))
        self.assertNotIn("SECRETCONTENT", err)

    def check_token_file(self, st_mode, st_uid=1000, uid=1000, posix=True):
        """Run read_token on a real file whose fstat result is patched.

        Returns (token or None, refusal message or None, fdopen mock)."""
        with home_tmp() as tmp:
            token_file = Path(tmp) / "token"
            token_file.write_text(FAKE_TOKEN, encoding="utf-8")
            fstat = types.SimpleNamespace(st_mode=st_mode, st_uid=st_uid)
            with (
                mock.patch.object(bridge, "POSIX", posix),
                mock.patch.object(os, "fstat", return_value=fstat),
                mock.patch.object(os, "getuid", return_value=uid, create=True),
                mock.patch.object(os, "fdopen", wraps=os.fdopen) as fdopen,
            ):
                try:
                    return bridge.read_token(str(token_file)), None, fdopen
                except bridge.Refused as exc:
                    return None, str(exc), fdopen

    def test_private_file_owned_by_the_user_is_read(self):
        token, refusal, _ = self.check_token_file(stat.S_IFREG | 0o600)
        self.assertEqual((token, refusal), (FAKE_TOKEN, None))

    def test_group_readable_token_file_is_refused_unread(self):
        for mode in (0o644, 0o640, 0o604):
            with self.subTest(mode=oct(mode)):
                token, refusal, fdopen = self.check_token_file(stat.S_IFREG | mode)
                self.assertIsNone(token)
                self.assertIn("permission", refusal)
                self.assertNotIn(FAKE_TOKEN, refusal)
                fdopen.assert_not_called()

    def test_token_file_of_another_owner_is_refused_unread(self):
        token, refusal, fdopen = self.check_token_file(
            stat.S_IFREG | 0o600, st_uid=1001, uid=1000
        )
        self.assertIsNone(token)
        self.assertIn("owner", refusal)
        fdopen.assert_not_called()

    def test_non_regular_token_file_is_refused_unread(self):
        for kind in (stat.S_IFDIR, stat.S_IFIFO, stat.S_IFCHR):
            with self.subTest(kind=kind):
                for posix in (True, False):
                    token, refusal, fdopen = self.check_token_file(
                        kind | 0o600, posix=posix
                    )
                    self.assertIsNone(token)
                    self.assertIn("regular file", refusal)
                    fdopen.assert_not_called()

    def test_token_file_outside_home_is_refused_unread(self):
        with tempfile.TemporaryDirectory() as outside, home_tmp():
            token_file = Path(outside) / "token"
            token_file.write_text(FAKE_TOKEN, encoding="utf-8")
            with (
                mock.patch.object(os, "open", side_effect=AssertionError("opened")),
                self.assertRaises(bridge.Refused) as caught,
            ):
                bridge.read_token(str(token_file))
        self.assertIn("home directory", str(caught.exception))
        self.assertNotIn(FAKE_TOKEN, str(caught.exception))

    def test_dot_dot_escape_out_of_home_is_refused(self):
        with tempfile.TemporaryDirectory() as outside, home_tmp() as home:
            (Path(outside) / "token").write_text(FAKE_TOKEN, encoding="utf-8")
            escape = os.path.join(home, "..", os.path.relpath(outside, home), "token")
            with self.assertRaises(bridge.Refused):
                bridge.read_token(escape)

    def test_token_file_in_a_home_subfolder_is_accepted(self):
        with home_tmp() as home:
            folder = Path(home) / ".pacecraft"
            folder.mkdir()
            token_file = folder / "mcp-token"
            token_file.write_text(FAKE_TOKEN, encoding="utf-8")
            if os.name != "nt":
                token_file.chmod(0o600)
            self.assertEqual(bridge.read_token(str(token_file)), FAKE_TOKEN)

    def run_main(self, argv, env=None):
        err = io.StringIO()
        with (
            resolved("192.168.1.20"),
            mock.patch.object(sys, "stdin", io.StringIO("")),
            mock.patch.dict(os.environ, env or {}),
            contextlib.redirect_stderr(err),
        ):
            return bridge.main(argv), err.getvalue()

    def test_default_token_path_is_used_without_the_environment_variable(self):
        with home_tmp() as home:
            folder = Path(home) / ".pacecraft"
            folder.mkdir()
            token_file = folder / "mcp-token"
            token_file.write_text(FAKE_TOKEN, encoding="utf-8")
            if os.name != "nt":
                token_file.chmod(0o600)
            os.environ.pop(bridge.TOKEN_FILE_ENV, None)
            self.assertEqual(self.run_main(["--url", "http://192.168.1.20"]), (0, ""))

    def test_environment_variable_path_is_used_over_the_default(self):
        with home_tmp() as home:
            token_file = Path(home) / "elsewhere"
            token_file.write_text(FAKE_TOKEN, encoding="utf-8")
            if os.name != "nt":
                token_file.chmod(0o600)
            env = {bridge.TOKEN_FILE_ENV: str(token_file)}
            self.assertEqual(
                self.run_main(["--url", "http://192.168.1.20"], env), (0, "")
            )

    def test_environment_path_outside_home_is_refused(self):
        with tempfile.TemporaryDirectory() as outside, home_tmp():
            token_file = Path(outside) / "token"
            token_file.write_text(FAKE_TOKEN, encoding="utf-8")
            env = {bridge.TOKEN_FILE_ENV: str(token_file)}
            code, err = self.run_main(["--url", "http://192.168.1.20"], env)
        self.assertEqual(code, 2)
        self.assertIn("home directory", err)
        self.assertNotIn(FAKE_TOKEN, err)

    def test_token_file_option_no_longer_exists(self):
        with (
            self.assertRaises(SystemExit) as caught,
            contextlib.redirect_stderr(io.StringIO()),
        ):
            bridge.main(["--url", "http://192.168.1.20", "--token-file", "x"])
        self.assertEqual(caught.exception.code, 2)

    def test_windows_skips_mode_and_owner_checks(self):
        token, refusal, _ = self.check_token_file(
            stat.S_IFREG | 0o666, st_uid=1001, posix=False
        )
        self.assertEqual((token, refusal), (FAKE_TOKEN, None))

    def test_check_uses_the_open_descriptor_not_the_path(self):
        with home_tmp() as tmp:
            token_file = Path(tmp) / "token"
            token_file.write_text(FAKE_TOKEN, encoding="utf-8")
            if os.name != "nt":
                token_file.chmod(0o600)
            real_fstat = os.fstat
            with (
                mock.patch.object(os, "stat", side_effect=AssertionError("stat")),
                mock.patch.object(os, "fstat", wraps=real_fstat) as fstat,
            ):
                token = bridge.read_token(str(token_file))
        self.assertEqual(token, FAKE_TOKEN)
        fstat.assert_called_once()

    @unittest.skipIf(os.name == "nt", "POSIX permission bits")
    def test_real_group_readable_file_is_refused(self):
        with home_tmp() as tmp:
            token_file = Path(tmp) / "token"
            token_file.write_text(FAKE_TOKEN, encoding="utf-8")
            token_file.chmod(0o644)
            err = io.StringIO()
            with (
                resolved("192.168.1.20"),
                mock.patch.dict(os.environ, {bridge.TOKEN_FILE_ENV: str(token_file)}),
                contextlib.redirect_stderr(err),
            ):
                code = bridge.main(["--url", "http://192.168.1.20"])
        self.assertEqual(code, 2)
        self.assertIn("permission", err.getvalue())
        self.assertNotIn(FAKE_TOKEN, err.getvalue())


class ForwardingTests(unittest.TestCase):
    def test_200_is_forwarded_verbatim_with_bearer_header(self):
        body = b'{"jsonrpc":"2.0","id":7,"result":{"tools":[]}}'
        conn, calls = fake_connection(200, body)
        code, out, _ = run_bridge("http://192.168.1.20", [REQUEST], conn=conn)
        self.assertEqual((code, out), (0, body.decode() + "\n"))
        headers = calls[0]["headers"]
        self.assertEqual(headers["Authorization"], f"Bearer {FAKE_TOKEN}")
        self.assertEqual(headers["Content-Type"], "application/json")
        self.assertEqual(headers["Accept"], "application/json, text/event-stream")
        self.assertEqual(headers["Mcp-Method"], "tools/list")
        self.assertNotIn("Mcp-Name", headers)
        self.assertNotIn("MCP-Protocol-Version", headers)
        self.assertEqual(calls[0]["body"], REQUEST.encode())

    def test_202_writes_nothing(self):
        conn, _ = fake_connection(202)
        code, out, err = run_bridge("http://192.168.1.20", [NOTIFICATION], conn=conn)
        self.assertEqual((code, out, err), (0, "", ""))

    def test_blank_lines_are_skipped_and_garbage_is_a_parse_error(self):
        conn, calls = fake_connection(200, b"{}")
        _, out, _ = run_bridge(
            "http://192.168.1.20", ["", "not json", "[1]"], conn=conn
        )
        self.assertEqual(calls, [])
        errors = [json.loads(line) for line in out.splitlines()]
        self.assertEqual(len(errors), 2)
        for reply in errors:
            self.assertEqual(reply["error"]["code"], -32700)
            self.assertIsNone(reply["id"])

    def test_401_with_id_becomes_error_without_body_text(self):
        conn, _ = fake_connection(401, b"LEAKEDBODY")
        _, out, err = run_bridge("http://192.168.1.20", [REQUEST], conn=conn)
        reply = json.loads(out)
        self.assertEqual((reply["id"], reply["error"]["code"]), (7, -32000))
        self.assertIn("401", reply["error"]["message"])
        self.assertNotIn("LEAKEDBODY", out + err)

    def test_tools_call_headers_wrap_non_ascii_name_and_use_meta_version(self):
        message = {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "énergie_ü",
                "_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28"},
            },
        }
        conn, calls = fake_connection(200, b"{}")
        run_bridge("http://192.168.1.20", [json.dumps(message)], conn=conn)
        headers = calls[0]["headers"]
        self.assertEqual(headers["Mcp-Method"], "tools/call")
        self.assertEqual(headers["Mcp-Name"], "=?base64?w6luZXJnaWVfw7w=?=")
        self.assertEqual(headers["MCP-Protocol-Version"], "2026-07-28")

    def test_plain_ascii_name_is_sent_as_is(self):
        message = {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "prompts/get",
            "params": {"name": "plan"},
        }
        conn, calls = fake_connection(200, b"{}")
        run_bridge("http://192.168.1.20", [json.dumps(message)], conn=conn)
        self.assertEqual(calls[0]["headers"]["Mcp-Name"], "plan")

    def test_line_break_in_header_value_is_rejected_without_sending(self):
        message = {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "a\r\nX-Evil: 1"},
        }
        conn, calls = fake_connection(200, b"{}")
        _, out, err = run_bridge(
            "http://192.168.1.20", [json.dumps(message)], conn=conn
        )
        self.assertEqual(calls, [])
        reply = json.loads(out)
        self.assertEqual((reply["id"], reply["error"]["code"]), (4, -32600))
        self.assertNotIn("X-Evil", out + err)

    def test_json_rpc_error_body_on_400_is_forwarded_verbatim(self):
        body = b'{"jsonrpc":"2.0","id":7,"error":{"code":-32022,"message":"Unsupported protocol version"}}'
        conn, _ = fake_connection(400, body)
        _, out, _ = run_bridge("http://192.168.1.20", [REQUEST], conn=conn)
        self.assertEqual(out, body.decode() + "\n")

    def test_non_json_401_body_becomes_own_error(self):
        conn, _ = fake_connection(401, b"<html>LEAKEDBODY</html>")
        _, out, err = run_bridge("http://192.168.1.20", [REQUEST], conn=conn)
        reply = json.loads(out)
        self.assertEqual(reply["error"]["code"], -32000)
        self.assertIn("401", reply["error"]["message"])
        self.assertNotIn("LEAKEDBODY", out + err)

    def test_event_stream_response_is_an_error(self):
        conn, _ = fake_connection(
            200, b"data: {}", content_type="text/event-stream; charset=utf-8"
        )
        _, out, _ = run_bridge("http://192.168.1.20", [REQUEST], conn=conn)
        reply = json.loads(out)
        self.assertEqual(reply["error"]["code"], -32000)
        self.assertIn("text/event-stream", reply["error"]["message"])

    def test_error_without_id_writes_nothing_to_stdout(self):
        conn, _ = fake_connection(500)
        _, out, _ = run_bridge("http://192.168.1.20", [NOTIFICATION], conn=conn)
        self.assertEqual(out, "")

    def test_redirect_is_an_error(self):
        conn, _ = fake_connection(302, b"")
        _, out, _ = run_bridge("http://192.168.1.20", [REQUEST], conn=conn)
        reply = json.loads(out)
        self.assertEqual(reply["id"], 7)
        self.assertIn("302", reply["error"]["message"])

    def test_timeout_says_the_outcome_is_unknown(self):
        conn, _ = fake_connection(error=TimeoutError("timed out"))
        _, out, _ = run_bridge("http://192.168.1.20", [REQUEST], conn=conn)
        reply = json.loads(out)
        self.assertEqual((reply["id"], bridge.TIMEOUT_SECONDS), (7, 180))
        self.assertIn("outcome is unknown", reply["error"]["message"])

    def test_network_error_becomes_error_response_and_token_stays_private(self):
        conn, _ = fake_connection(error=ConnectionRefusedError(f"boom {FAKE_TOKEN}"))
        _, out, err = run_bridge("http://192.168.1.20", [REQUEST], conn=conn)
        reply = json.loads(out)
        self.assertEqual(reply["id"], 7)
        self.assertIn("ConnectionRefusedError", reply["error"]["message"])
        self.assertNotIn(FAKE_TOKEN, out + err)
        self.assertEqual(len(err.splitlines()), 1)

    def test_address_change_to_public_refuses_the_message(self):
        conn, calls = fake_connection(200, b"{}")
        infos = [
            [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.20", 0))],
            [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))],
        ]
        with home_tmp() as tmp:
            token_file = Path(tmp) / "token"
            token_file.write_text(FAKE_TOKEN, encoding="utf-8")
            if os.name != "nt":
                token_file.chmod(0o600)
            out = io.StringIO()
            with (
                mock.patch.object(socket, "getaddrinfo", side_effect=infos),
                mock.patch.dict(os.environ, {bridge.TOKEN_FILE_ENV: str(token_file)}),
                mock.patch.object(bridge, "PinnedConnection", conn),
                mock.patch.object(sys, "stdin", io.StringIO(REQUEST + "\n")),
                contextlib.redirect_stdout(out),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                code = bridge.main(["--url", "http://192.168.1.20"])
        self.assertEqual((code, calls), (0, []))
        self.assertEqual(json.loads(out.getvalue())["id"], 7)


if __name__ == "__main__":
    unittest.main()
