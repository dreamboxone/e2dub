# E2Dub - live AI dubbing and subtitle translation for Enigma2.
# Copyright (c) 2026 Routekernel. All rights reserved.
"""A signal must never take the transport down.

The receivers run Python 2.7, which predates PEP 475: a signal makes a
blocking syscall raise EINTR instead of resuming.  A receiver log on 1.2.27
showed the cost - three consecutive failed starts, each ending with

    [http]  HTTP relay failed: (4, 'Interrupted system call')
    [relay] Relay failed: [Errno 4] Interrupted system call

An earlier fix wrapped only two of the twelve blocking calls, which is why the
fault survived it.  These tests check every call site, not a chosen few.
"""
import errno
import importlib.util
import os
import re
import socket
import unittest

ROOT = os.path.dirname(os.path.dirname(__file__))
SOURCES = os.path.join(ROOT, "src", "E2Dub")

# Anything that can block, and therefore anything a signal can interrupt.
BLOCKING_CALL = re.compile(
    r"(?<!eintr_retry\()"
    r"(select\.select\(|\.recv\(|\.recvfrom\(|\.sendto\(|\.sendall\(|"
    r"\.accept\(|os\.read\(|os\.write\()"
)


def load(name):
    path = os.path.join(SOURCES, name)
    spec = importlib.util.spec_from_file_location("eintr_" + name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def source(name):
    with open(os.path.join(SOURCES, name), "r", encoding="utf-8") as handle:
        return handle.read()


class RetryHelperTests(unittest.TestCase):
    """The helper itself, on both exception shapes Python 2 and 3 raise."""

    def setUp(self):
        self.http = load("e2dub_http.py")

    def test_a_call_interrupted_once_is_repeated(self):
        calls = []

        def flaky():
            calls.append(1)
            if len(calls) == 1:
                raise OSError(errno.EINTR, "Interrupted system call")
            return "done"

        self.assertEqual(self.http.eintr_retry(flaky), "done")
        self.assertEqual(len(calls), 2)

    def test_a_python2_style_socket_error_is_recognised(self):
        """socket.error carried its errno in args, not in .errno."""
        calls = []

        def flaky():
            calls.append(1)
            if len(calls) == 1:
                raise socket.error(errno.EINTR, "Interrupted system call")
            return "done"

        self.assertEqual(self.http.eintr_retry(flaky), "done")
        self.assertEqual(len(calls), 2)

    def test_a_real_failure_is_not_swallowed(self):
        def broken():
            raise OSError(errno.EPIPE, "Broken pipe")

        with self.assertRaises(OSError):
            self.http.eintr_retry(broken)

    def test_repeated_interruptions_are_all_absorbed(self):
        calls = []

        def flaky():
            calls.append(1)
            if len(calls) < 5:
                raise socket.error(errno.EINTR, "Interrupted system call")
            return len(calls)

        self.assertEqual(self.http.eintr_retry(flaky), 5)

    def test_arguments_reach_the_wrapped_call(self):
        self.assertEqual(
            self.http.eintr_retry(lambda a, b: (a, b), 1, 2), (1, 2))

    def test_errno_is_read_from_either_shape(self):
        number = self.http.error_number
        self.assertEqual(number(OSError(errno.EINTR, "x")), errno.EINTR)
        self.assertEqual(number(socket.error(errno.EINTR, "x")), errno.EINTR)
        self.assertIsNone(number(ValueError("no errno here")))


class CallSiteCoverageTests(unittest.TestCase):
    """Every blocking call in the transport must go through the helper."""

    def test_no_bare_blocking_call_remains(self):
        offenders = []
        for name in ("e2dub_relay.py", "e2dub_http.py"):
            text = source(name)
            for number, line in enumerate(text.split("\n"), 1):
                stripped = line.strip()
                if stripped.startswith("#") or "def eintr_retry" in stripped:
                    continue
                if "eintr_retry(" in stripped:
                    continue
                if BLOCKING_CALL.search(stripped):
                    offenders.append("%s:%d  %s" % (name, number,
                                                    stripped[:70]))
        self.assertEqual(
            offenders, [],
            "blocking calls a signal can still kill:\n  " +
            "\n  ".join(offenders))

    def test_both_workers_define_the_helper(self):
        for name in ("e2dub_relay.py", "e2dub_http.py"):
            text = source(name)
            self.assertIn("def eintr_retry(", text, name)
            self.assertIn("def error_number(", text, name)

    def test_the_relay_read_loop_is_covered(self):
        """The main read is what failed on the receiver."""
        text = source("e2dub_relay.py")
        body = text.split("class HttpSource", 1)[1].split("class ", 1)[0]
        self.assertIn("eintr_retry(self.stream.recv", body,
                      "the streamproxy read still dies on a signal")


if __name__ == "__main__":
    unittest.main()
