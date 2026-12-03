# E2Dub - live AI dubbing and subtitle translation for Enigma2.
# Copyright (c) 2026 Routekernel. All rights reserved.
"""Guards for defects that survive review because the code still runs.

The streamproxy preflight shipped for several releases with doubled escape
sequences: the request carried the four characters ``\\r\\n`` instead of a real
CRLF, so no server ever saw the end of the headers, every probe timed out into
the "inconclusive" branch, and 401/403 detection was silently dead.  Nothing
crashed, so only a byte-level check catches it.
"""
import os
import re
import socket
import sys
import threading
import unittest

ROOT = os.path.dirname(os.path.dirname(__file__))
SOURCES = os.path.join(ROOT, "src", "E2Dub")


def python_sources():
    for name in sorted(os.listdir(SOURCES)):
        if name.endswith(".py"):
            yield name, os.path.join(SOURCES, name)


def load_probe():
    """Import the probe helpers alone; enigma2 is not available under test."""
    path = os.path.join(SOURCES, "plugin.py")
    with open(path, "r", encoding="utf-8") as handle:
        source = handle.read()
    try:
        from urllib.parse import urlsplit
    except ImportError:  # pragma: no cover - Python 2 receivers
        from urlparse import urlsplit
    namespace = {
        "socket": socket, "sys": sys, "urlsplit": urlsplit,
        "VERSION": "test",
    }
    for name in ("_http_status_code", "streamproxy_access_probe"):
        match = re.search(
            r"^def %s\(.*?(?=^def |\Z)" % name, source, re.S | re.M
        )
        assert match, "%s not found in plugin.py" % name
        exec(compile(match.group(0), name, "exec"), namespace)
    return namespace["streamproxy_access_probe"]


class EscapeSequenceTests(unittest.TestCase):
    def test_no_doubled_control_escapes_in_shipped_sources(self):
        """A doubled escape is always a heredoc accident, never intent."""
        offenders = []
        for name, path in python_sources():
            with open(path, "r", encoding="utf-8") as handle:
                for number, line in enumerate(handle, 1):
                    if re.search(r"\\\\[rnt](?![a-zA-Z])", line):
                        offenders.append("%s:%d: %s" % (
                            name, number, line.strip()[:90]
                        ))
        self.assertEqual(offenders, [], "doubled escapes found:\n" +
                         "\n".join(offenders))

    def test_shipped_sources_use_unix_line_endings(self):
        """A CRLF here silently changed what the OE-Alliance package shipped.

        build_oealliance_ipk rewrites the interpreter line by matching
        "#!/usr/bin/python\\n".  A file saved with CRLF does not match, so the
        worker was packaged asking for Python 2 on receivers that need
        Python 3 - and nothing failed at build time.
        """
        offenders = []
        for name, path in python_sources():
            with open(path, "rb") as handle:
                raw = handle.read()
            if b"\r\n" in raw:
                offenders.append("%s (%d lines)" % (name, raw.count(b"\r\n")))
        self.assertEqual(offenders, [],
                         "sources with CRLF endings:\n  " +
                         "\n  ".join(offenders))

    def test_every_worker_declares_an_interpreter_the_builder_can_rewrite(self):
        for name, path in python_sources():
            if not name.startswith("e2dub_"):
                continue
            with open(path, "rb") as handle:
                head = handle.read(32)
            self.assertTrue(
                head.startswith(b"#!/usr/bin/python\n"),
                "%s: the IPK builder matches this exact line to switch the "
                "worker to Python 3; it reads %r" % (name, head[:24]))

    def test_preflight_request_is_a_well_formed_http_message(self):
        path = os.path.join(SOURCES, "plugin.py")
        with open(path, "rb") as handle:
            raw = handle.read()
        self.assertIn(b'"GET %s HTTP/1.0\\r\\nHost: %s\\r\\n"', raw)
        self.assertNotIn(b"HTTP/1.0\\\\r\\\\n", raw)
        self.assertIn(b'marker = b"\\r\\n\\r\\n"', raw)


class StreamproxyProbeTests(unittest.TestCase):
    """The probe must classify, not fall through to inconclusive."""

    def _serve(self, response):
        server = socket.socket()
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        state = {"port": server.getsockname()[1], "request": b""}

        def handle():
            connection, _peer = server.accept()
            connection.settimeout(3.0)
            data = b""
            while b"\r\n\r\n" not in data and len(data) < 8192:
                try:
                    chunk = connection.recv(256)
                except socket.timeout:
                    break
                if not chunk:
                    break
                data += chunk
            state["request"] = data
            connection.sendall(response)
            connection.close()
            server.close()

        thread = threading.Thread(target=handle)
        thread.daemon = True
        thread.start()
        state["thread"] = thread
        return state

    def _probe(self, response):
        probe = load_probe()
        state = self._serve(response)
        result = probe("http://127.0.0.1:%d/1:0:19:2DB5:7:42:1A40000:0:0:0:"
                       % state["port"])
        state["thread"].join(6)
        return result, state["request"]

    def test_headers_are_terminated_so_the_server_can_reply(self):
        _result, request = self._probe(b"HTTP/1.0 200 OK\r\n\r\n")
        self.assertTrue(request.endswith(b"\r\n\r\n"), repr(request))
        self.assertEqual(request.split(b"\r\n")[0].split(b" ")[0], b"GET")
        self.assertIn(b"Host: 127.0.0.1", request)

    def test_401_is_reported_as_authorization(self):
        result, _request = self._probe(
            b"HTTP/1.0 401 Unauthorized\r\nWWW-Authenticate: Basic\r\n\r\n"
        )
        self.assertEqual(result.get("kind"), "authorization")
        self.assertEqual(result.get("code"), 401)

    def test_403_is_reported_as_authorization(self):
        result, _request = self._probe(b"HTTP/1.0 403 Forbidden\r\n\r\n")
        self.assertEqual(result.get("kind"), "authorization")
        self.assertEqual(result.get("code"), 403)

    def test_200_is_reported_as_ok(self):
        result, _request = self._probe(
            b"HTTP/1.0 200 OK\r\nContent-Type: video/mpeg\r\n\r\n"
        )
        self.assertEqual(result.get("kind"), "ok")

    def test_unreachable_streamproxy_stays_inconclusive(self):
        """Transient failures must not be mistaken for a password prompt."""
        probe = load_probe()
        closed = socket.socket()
        closed.bind(("127.0.0.1", 0))
        port = closed.getsockname()[1]
        closed.close()
        result = probe("http://127.0.0.1:%d/x" % port, timeout=0.5)
        self.assertEqual(result.get("kind"), "inconclusive")


if __name__ == "__main__":
    unittest.main()
