import importlib.util
import os
import unittest
import socket
import subprocess
import sys
import tempfile
import time


ROOT = os.path.dirname(os.path.dirname(__file__))
HTTP_RELAY = os.path.join(ROOT, "src", "E2Dub", "e2dub_http.py")


def load_http_relay():
    spec = importlib.util.spec_from_file_location("e2dub_http_test", HTTP_RELAY)
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


class HttpRelayTests(unittest.TestCase):
    @unittest.skipUnless(os.name == 'posix', 'receiver HTTP server needs POSIX fcntl')
    def test_vbr_burst_reaches_client_without_second_byte_rate_delay(self):
        with tempfile.TemporaryDirectory() as directory:
            with socket.socket() as reservation:
                reservation.bind(('127.0.0.1', 0))
                port = reservation.getsockname()[1]
            process = subprocess.Popen([sys.executable, HTTP_RELAY, str(port),
                                        os.path.join(directory, 'state')],
                                       stdin=subprocess.PIPE, stderr=subprocess.PIPE)
            client = None
            try:
                deadline = time.monotonic() + 3
                while client is None and time.monotonic() < deadline:
                    try:
                        client = socket.create_connection(('127.0.0.1', port), .2)
                    except OSError:
                        time.sleep(.02)
                self.assertIsNotNone(client)
                client.settimeout(2)
                client.sendall(b'GET /e2dub.ts HTTP/1.0\r\n\r\n')
                headers = b''
                while b'\r\n\r\n' not in headers:
                    headers += client.recv(4096)
                payload = (b'\x47' + b'x' * 187) * 4000
                started = time.monotonic()
                process.stdin.write(payload)
                process.stdin.flush()
                received = bytearray()
                while len(received) < len(payload):
                    received.extend(client.recv(65536))
                self.assertEqual(received, payload)
                self.assertLess(time.monotonic() - started, 1.5)
            finally:
                if client is not None:
                    client.close()
                process.terminate()
                process.communicate(timeout=3)

    def test_rate_estimator_smooths_pipe_bursts(self):
        relay = load_http_relay()
        estimator = relay.InputRateEstimator()
        self.assertIsNone(estimator.feed(0.0, 250000))
        rate = estimator.feed(0.5, 250000)
        self.assertAlmostEqual(rate, 1000000.0)
        rate = estimator.feed(1.0, 1000000)
        self.assertGreater(rate, 1000000.0)
        self.assertLess(rate, 2000000.0)

    def test_token_pacer_prevents_catchup_bursts(self):
        relay = load_http_relay()
        pacer = relay.TokenPacer()
        pacer.set_rate(10.0, 1000000.0)
        pacer.reset_client(10.0)
        first = pacer.budget(10.0, 500000)
        self.assertEqual(first, relay.HTTP_IO_BYTES)
        pacer.consume(first)
        self.assertEqual(pacer.budget(10.0, 500000), 0)
        after_ten_ms = pacer.budget(10.01, 500000)
        self.assertGreaterEqual(after_ten_ms, 9900)
        self.assertLessEqual(after_ten_ms, 10100)
        pacer.consume(after_ten_ms)
        # A long scheduler pause is capped and cannot dump an unbounded queue.
        self.assertLessEqual(
            pacer.budget(20.0, 500000), relay.HTTP_IO_BYTES
        )

    def test_client_state_is_published_immediately(self):
        with open(os.path.join(ROOT, "src", "E2Dub", "e2dub_http.py"),
                  "r", encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn("client=True, pending_kb=0", source)
        self.assertGreaterEqual(source.count("client=False"), 2)

    def test_pending_media_is_bounded_and_dropped_on_ts_boundaries(self):
        relay = load_http_relay()
        pending = bytearray(
            b"x" * (relay.MAX_PENDING_BYTES + relay.TS_PACKET_BYTES * 5 + 17)
        )
        dropped = relay.trim_pending(pending)
        self.assertEqual(dropped % relay.TS_PACKET_BYTES, 0)
        self.assertLessEqual(len(pending), relay.MAX_PENDING_BYTES)
        self.assertGreater(dropped, 0)

    def test_http_response_declares_mpeg_transport_stream(self):
        relay = load_http_relay()
        with open(HTTP_RELAY, "r", encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn("Content-Type: video/MP2T", source)
        self.assertIn("SO_SNDBUF, 256 * 1024", source)
        self.assertIn("socket.TCP_NODELAY, 1", source)
        self.assertIn("pending[:send_bytes]", source)
        self.assertEqual(relay.HTTP_IO_BYTES % relay.TS_PACKET_BYTES, 0)
        self.assertIn("Before the HTTP request is complete", source)
        self.assertIn("MPEG-TS media is ready", source)
        self.assertIn("PACE_SELECT_SECONDS = 0.01", source)
        self.assertIn("pacing_mbps", source)


if __name__ == "__main__":
    unittest.main()
