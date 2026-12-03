import importlib.util
import os
import re
import sys
import unittest


ROOT = os.path.dirname(os.path.dirname(__file__))
RELAY = os.path.join(ROOT, "src", "E2Dub", "e2dub_relay.py")
SPEC = importlib.util.spec_from_file_location("e2dub_relay", RELAY)
relay = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(relay)


class RelayTests(unittest.TestCase):
    def test_delay_buffer_releases_only_after_wallclock_target(self):
        buffer = relay.DelayBuffer(3.0, maximum_bytes=1024)
        buffer.append(10.0, b"first")
        self.assertEqual(buffer.pop_due(12.99), [])
        self.assertEqual(buffer.pop_due(13.0), [b"first"])
        self.assertEqual(buffer.bytes, 0)

    def test_hard_memory_cap_drops_oldest_transport_data(self):
        buffer = relay.DelayBuffer(3.0, maximum_bytes=8)
        buffer.append(0.0, b"1234")
        buffer.append(0.1, b"5678")
        buffer.append(0.2, b"abcd")
        self.assertLessEqual(buffer.bytes, 8)
        self.assertEqual(buffer.dropped_bytes, 4)
        self.assertEqual(buffer.pop_due(4.0), [b"5678", b"abcd"])

    def test_4k_capacity_is_bounded_but_large_enough_for_normal_uhd(self):
        self.assertEqual(relay.MAX_DELAY_BYTES, 64 * 1024 * 1024)
        # 64 MiB holds over three seconds even at an unusually high
        # 160 Mbit/s transport-stream bitrate.
        required = int(160000000 / 8.0 * 3.0)
        self.assertGreater(relay.MAX_DELAY_BYTES, required)

    def test_pending_output_cap_preserves_mpegts_packet_alignment(self):
        pending = bytearray(b"x" * relay.MAX_PENDING_BYTES)
        dropped = relay.append_capped(pending, [b"y" * 1000])
        self.assertGreater(dropped, 0)
        self.assertEqual(dropped % 188, 0)
        self.assertLessEqual(len(pending), relay.MAX_PENDING_BYTES)

    def test_pending_cap_has_pipe_probe_headroom(self):
        self.assertGreaterEqual(relay.MAX_PENDING_BYTES, 8 * 1024 * 1024)

    def test_relay_uses_one_ipv4_streamproxy_connection_and_nonblocking_outputs(self):
        with open(RELAY, "r", encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn("socket.AF_INET, socket.SOCK_STREAM", source)
        self.assertIn("udp.setblocking(False)", source)
        self.assertIn("set_nonblocking(1)", source)
        self.assertIn("Delay health: bitrate=", source)


    def test_401_failure_is_published_as_nonretryable_stream_auth_state(self):
        old_run = relay.run
        old_state = relay.set_state
        old_argv = list(sys.argv)
        states = []
        try:
            def fail_run(*args, **kwargs):
                raise IOError(
                    "streamproxy authorization required: "
                    "HTTP/1.0 401 Authorization Required"
                )
            relay.run = fail_run
            relay.set_state = lambda path, state, **values: states.append(
                (path, state, values)
            )
            sys.argv = ["e2dub_relay.py", "http://127.0.0.1:8001/x",
                        "4.0", "19878", "/tmp/e2dub-test-relay-state"]
            self.assertEqual(relay.main(), 1)
        finally:
            relay.run = old_run
            relay.set_state = old_state
            sys.argv = old_argv
        self.assertTrue(states)
        self.assertEqual(states[-1][1], "error")
        self.assertEqual(states[-1][2].get("error_type"), "stream_auth")
        self.assertIn("401", states[-1][2].get("detail", ""))


    def test_direct_dvb_source_is_preferred_before_streamproxy(self):
        old_dvb = relay.connect_dvb_service
        old_http = relay.connect_streamproxy
        calls = []
        class Source(object):
            pass
        source = Source()
        try:
            relay.connect_dvb_service = lambda *pids: (source, b"ts")
            def fail_http(url):
                calls.append(url)
                raise AssertionError("streamproxy must not be opened")
            relay.connect_streamproxy = fail_http
            opened, initial, kind = relay.open_input_source(
                "http://127.0.0.1:8001/service", (0x123, 0x100, 0x200, 0x200)
            )
        finally:
            relay.connect_dvb_service = old_dvb
            relay.connect_streamproxy = old_http
        self.assertIs(opened, source)
        self.assertEqual(initial, b"ts")
        self.assertEqual(kind, "dvb-direct")
        self.assertEqual(calls, [])

    def test_direct_dvb_failure_keeps_streamproxy_as_compatibility_fallback(self):
        old_dvb = relay.connect_dvb_service
        old_http = relay.connect_streamproxy
        class Sock(object):
            pass
        sock = Sock()
        try:
            relay.connect_dvb_service = lambda *pids: (_ for _ in ()).throw(
                RuntimeError("no demux")
            )
            relay.connect_streamproxy = lambda url: (sock, b"http")
            opened, initial, kind = relay.open_input_source(
                "http://127.0.0.1:8001/service", (0x123, 0x100, 0x200, 0x200)
            )
        finally:
            relay.connect_dvb_service = old_dvb
            relay.connect_streamproxy = old_http
        self.assertIsInstance(opened, relay.HttpSource)
        self.assertIs(opened.stream, sock)
        self.assertEqual(initial, b"http")
        self.assertEqual(kind, "streamproxy")

    def test_relay_uses_efficient_fixed_ts_reads_for_smooth_playback(self):
        self.assertEqual(relay.READ_BYTES, relay.TS_DATAGRAM_BYTES * 8)
        self.assertEqual(relay.MAX_READ_BYTES, relay.TS_DATAGRAM_BYTES * 8)
        with open(RELAY, "r", encoding="utf-8") as handle:
            source = handle.read()
        self.assertNotIn("recent_mbps", source)
        self.assertIn("read_packets=%d", source)

    def test_python2_relay_disables_cyclic_gc(self):
        with open(RELAY, "r", encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn("sys.version_info[0] < 3", source)
        self.assertIn("gc.disable()", source)


if __name__ == "__main__":
    unittest.main()



class InterruptedSyscallTests(unittest.TestCase):
    """A signal must never take the pipeline down.

    A receiver log showed "Relay failed: [Errno 4] Interrupted system call":
    os.write was interrupted by a signal and the exception killed the relay,
    stopping video for the viewer.  Every blocking I/O site in the transport
    must treat EINTR the way it treats EAGAIN.
    """

    def _source(self, name):
        path = os.path.join(
            os.path.dirname(os.path.dirname(__file__)), "src", "E2Dub", name
        )
        with open(path, "r", encoding="utf-8") as handle:
            return handle.read()

    def test_every_errno_guard_tolerates_eintr(self):
        for name in ("e2dub_relay.py", "e2dub_http.py"):
            source = self._source(name)
            spots = [m.start() for m in re.finditer(r"errno\.EWOULDBLOCK",
                                                    source)]
            self.assertTrue(spots, "no errno guard found in %s" % name)
            for spot in spots:
                guard = source[max(0, spot - 140):spot]
                line = source.count("\n", 0, spot) + 1
                self.assertIn(
                    "errno.EINTR", guard,
                    "%s:%d has an errno guard without EINTR" % (name, line),
                )

    def test_the_delayed_write_goes_through_the_retry_helper(self):
        """The per-site guard was replaced by one helper used everywhere.

        Guarding call sites individually is how the first fix missed ten of
        the twelve blocking calls and the fault survived into 1.2.27.
        """
        source = self._source("e2dub_relay.py")
        self.assertIn("eintr_retry(\n                        os.write, 1,",
                      source)
        self.assertNotIn("count = os.write(1,", source)
