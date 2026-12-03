import importlib.util
import json
import os
import socket
import ssl
import struct
import sys
import tempfile
import threading
import time
import re
import unittest


ROOT = os.path.dirname(os.path.dirname(__file__))
AUDIO_HELPER = os.path.join(
    os.path.dirname(os.path.dirname(__file__)), "src", "E2Dub", "e2dub_audio_helper.py"
)
SUBTITLE_HELPER = os.path.join(
    os.path.dirname(os.path.dirname(__file__)), "src", "E2Dub", "e2dub_subtitle_helper.py"
)
AUDIO_SPEC = importlib.util.spec_from_file_location("e2dub_audio_helper_test", AUDIO_HELPER)
helper = importlib.util.module_from_spec(AUDIO_SPEC)
AUDIO_SPEC.loader.exec_module(helper)
SUBTITLE_SPEC = importlib.util.spec_from_file_location("e2dub_subtitle_helper_test", SUBTITLE_HELPER)
subtitle_helper = importlib.util.module_from_spec(SUBTITLE_SPEC)
SUBTITLE_SPEC.loader.exec_module(subtitle_helper)
HELPER = AUDIO_HELPER


class HelperTests(unittest.TestCase):
    def test_gemini_waits_for_real_pcm_but_connection_probe_bypasses_gate(self):
        with open(HELPER, "r", encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn('CONNECTION_PROBE_MODE = "--probe" in sys.argv[1:]', source)
        self.assertIn('set_state("waiting_input")', source)
        self.assertIn('INPUT_READY.wait(0.25)', source)
        self.assertIn('INPUT_READY.set()', source)
        self.assertIn("pcm_has_meaningful_signal(raw)", source)
        self.assertIn("INPUT_SIGNAL_CONFIRM_FRAMES", source)

    def test_api_key_is_read_from_root_home(self):
        self.assertEqual(helper.KEY_FILE, "/root/apikey.txt")
        self.assertEqual(
            helper.command_line_key_file(
                ["--key-file", "/home/root/apikey.txt"]
            ),
            "/home/root/apikey.txt",
        )

    def test_pcm_signal_gate_rejects_digital_silence_and_near_zero_noise(self):
        self.assertFalse(helper.pcm_has_meaningful_signal(b"\x00\x00" * 1600))
        self.assertFalse(helper.pcm_has_meaningful_signal(b"\x01\x00" * 1600))
        self.assertTrue(helper.pcm_has_meaningful_signal(b"\x40\x00" * 8))

    def test_pcm_signal_gate_needs_multiple_meaningful_samples(self):
        sparse = b"\x40\x00" * 7 + b"\x00\x00" * 1593
        self.assertFalse(helper.pcm_has_meaningful_signal(sparse))
        self.assertEqual(
            helper.command_line_key_file(["--key-file", "/tmp/key"]),
            "/root/apikey.txt",
        )

    def test_matroska_pcm_extractor_handles_split_live_cluster(self):
        pcm = bytes(bytearray(range(64)))
        block = b"\x81\x00\x00\x80" + pcm
        simple_block = b"\xA3" + bytes((0x80 | len(block),)) + block
        timecode = b"\xE7\x81\x00"
        payload = timecode + simple_block
        cluster = (b"\x1f\x43\xb6\x75" +
                   bytes((0x80 | len(payload),)) + payload)
        extractor = helper.MatroskaPCMExtractor()
        self.assertEqual(extractor.feed(b"header" + cluster[:9]), [])
        self.assertEqual(extractor.feed(cluster[9:]), [pcm])
        self.assertLessEqual(len(extractor.buffer), 3)


    def test_subtitle_input_queue_is_bounded_to_four_hundred_ms(self):
        subtitle_helper.discard_queued_input()
        try:
            self.assertEqual(subtitle_helper.SUBTITLE_INPUT_QUEUE_FRAMES, 4)
            self.assertEqual(subtitle_helper.INPUT_QUEUE.maxsize, 4)
            self.assertLessEqual(
                subtitle_helper.SUBTITLE_INPUT_MAX_AGE_SECONDS, 0.45
            )
            for index in range(4):
                subtitle_helper.INPUT_QUEUE.put_nowait(
                    (b"\x00\x00" * 1600, index * 0.1, (index + 1) * 0.1, 100.0 + index * 0.1)
                )
            self.assertEqual(subtitle_helper.input_queue_depth(), 4)
            self.assertEqual(subtitle_helper.discard_queued_input(), 4)
            self.assertEqual(subtitle_helper.input_queue_depth(), 0)
        finally:
            subtitle_helper.discard_queued_input()

    def test_subtitle_input_age_gate_rejects_historical_pcm(self):
        fresh = subtitle_helper.input_frame_age_seconds(100.0, 100.20)
        stale = subtitle_helper.input_frame_age_seconds(100.0, 100.60)
        self.assertLess(fresh, subtitle_helper.SUBTITLE_INPUT_MAX_AGE_SECONDS)
        self.assertGreater(stale, subtitle_helper.SUBTITLE_INPUT_MAX_AGE_SECONDS)

    def test_subtitle_helper_reports_queue_latency_telemetry(self):
        with open(SUBTITLE_HELPER, "r", encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn("input_age_ms=", source)
        self.assertIn("queue_depth=", source)
        self.assertIn("stale_dropped=", source)
        self.assertIn("startup_dropped=", source)
        self.assertIn("queue_full_dropped=", source)

    def test_subtitle_helper_reports_bare_profile_latency_telemetry(self):
        with open(SUBTITLE_HELPER, "r", encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn("pcm_to_input=", source)
        self.assertIn("pcm_to_output=", source)
        self.assertIn("output_max_gap=", source)
        self.assertIn("turn_complete=", source)
        self.assertIn("interrupted=", source)
        self.assertIn('profile = "official"', source)

    def test_subtitle_setup_uses_endpoint_compatible_bare_profile(self):
        setup = subtitle_helper.setup_message("official")["setup"]
        generation = setup["generationConfig"]
        self.assertEqual(setup["inputAudioTranscription"], {})
        self.assertEqual(setup["outputAudioTranscription"], {})
        self.assertEqual(generation["responseModalities"], ["AUDIO"])
        self.assertNotIn("inputAudioTranscription", generation)
        self.assertNotIn("outputAudioTranscription", generation)
        self.assertNotIn("realtimeInputConfig", setup)
        self.assertEqual(setup["sessionResumption"], {"handle": None})
        resumed = subtitle_helper.setup_message(
            "official", session_handle="opaque-token"
        )["setup"]
        self.assertEqual(resumed["sessionResumption"]["handle"],
                         "opaque-token")
        self.assertNotIn("contextWindowCompression", setup)

    def test_arabic_target_language_is_sent_to_both_independent_engines(self):
        for module, profile in ((helper, "minimal"), (subtitle_helper, "official")):
            setup = module.setup_message(profile, target_language="ar")["setup"]
            translation = setup["generationConfig"]["translationConfig"]
            self.assertEqual(translation["targetLanguageCode"], "ar")
            self.assertEqual(module.command_line_language(["--language", "ar"]), "ar")
            self.assertEqual(module.command_line_language(["--language", "invalid"]), "fa")

    def test_output_transcription_is_published_atomically(self):
        class FakeWebSocket(object):
            def __init__(self):
                self.messages = [{"serverContent": {
                    "outputTranscription": {"text": "ترجمه فارسی"},
                    "turnComplete": True,
                }}]

            def recv_message(self):
                if not self.messages:
                    raise IOError("done")
                return 1, json.dumps(self.messages.pop(0)).encode("utf-8")

        old_path = subtitle_helper.SUBTITLE_STATE_FILE
        subtitle_helper.SUBTITLE_EVENTS[:] = []
        try:
            with tempfile.TemporaryDirectory() as directory:
                subtitle_helper.SUBTITLE_STATE_FILE = os.path.join(directory, "subtitle")
                flow = {"input_bytes": 0, "output_bytes": 0}
                subtitle_helper.receiver(
                    FakeWebSocket(), threading.Event(), threading.Event(), [],
                    {"profile": "managed", "attempt": 1}, flow,
                )
                with open(subtitle_helper.SUBTITLE_STATE_FILE, "r", encoding="ascii") as handle:
                    state = json.load(handle)
                self.assertEqual(state["text"], "ترجمه فارسی")
                self.assertTrue(state["final"])
        finally:
            subtitle_helper.SUBTITLE_STATE_FILE = old_path
            subtitle_helper.SUBTITLE_EVENTS[:] = []

    def test_incomplete_transcription_chunks_wait_for_stable_cue(self):
        published = []
        old_set_subtitle = subtitle_helper.set_subtitle
        try:
            subtitle_helper.set_subtitle = lambda text, *args, **kwargs: published.append(text)
            flow = {
                "subtitle_current": "", "subtitle_sequence": 0,
                "subtitle_committed_len": 0, "subtitle_cue_id": 1,
            }
            subtitle_helper.publish_subtitle_chunk(flow, "سلام")
            subtitle_helper.publish_subtitle_chunk(flow, " من امشب")
            self.assertEqual(published, [])
            subtitle_helper.publish_subtitle_chunk(flow, " مهمان شما هستم.")
            self.assertEqual(len(published), 1)
            self.assertIn("سلام", published[0])
            self.assertLessEqual(published[0].count("\n"), 2)
        finally:
            subtitle_helper.set_subtitle = old_set_subtitle

    def test_subtitle_preview_wait_is_120ms(self):
        self.assertAlmostEqual(subtitle_helper.SUBTITLE_CUE_MAX_WAIT_SECONDS, 0.12, places=3)

    def test_subtitle_cue_capacity_is_srt_like_without_timing_change(self):
        self.assertEqual(subtitle_helper.SUBTITLE_CUE_MAX_LINES, 2)
        self.assertEqual(subtitle_helper.SUBTITLE_CUE_LINE_CHARS, 46)
        # Derived, so the emergency guard can never outgrow the line budget.
        self.assertEqual(subtitle_helper.SUBTITLE_CUE_MAX_CHARS, 92)
        self.assertAlmostEqual(subtitle_helper.SUBTITLE_CUE_MAX_WAIT_SECONDS, 0.12, places=3)
        cue, consumed = subtitle_helper._next_cue(u"ا" * 80)
        self.assertIsNone(cue)
        self.assertEqual(consumed, 0)
        cue, consumed = subtitle_helper._next_cue(u"ا" * 93)
        self.assertIsNotNone(cue)
        self.assertEqual(consumed, 92)

    def test_line_budget_follows_the_selected_font_size(self):
        """A larger face fits fewer characters; the viewer keeps every size."""
        path = os.path.join(ROOT, "src", "E2Dub", "plugin.py")
        with open(path, "r", encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn("def subtitle_line_budget(self):", source)
        self.assertIn('"subtitle_line_chars": self.subtitle_line_budget()',
                      source)
        engine = os.path.join(ROOT, "src", "E2Dub", "e2dub_subtitle_engine.py")
        with open(engine, "r", encoding="utf-8") as handle:
            engine_source = handle.read()
        self.assertIn('"--line-chars"', engine_source)
        self.assertIn('context.get("subtitle_line_chars")', engine_source)

    def test_helper_honours_the_line_budget_argument(self):
        for requested, expected in ((56, 56), (73, 73), (5, 24), (500, 96)):
            self.assertEqual(
                subtitle_helper.command_line_line_chars(
                    ["--line-chars", str(requested)]
                ),
                expected,
            )
        # No argument keeps the conservative built-in default.
        self.assertEqual(
            subtitle_helper.command_line_line_chars([]),
            subtitle_helper.SUBTITLE_CUE_LINE_CHARS,
        )

    def test_overlay_never_lets_enigma2_break_a_line(self):
        """enigma2 breaks RTL lines after fribidi, scattering the fragment.

        The overlay therefore renders with wrapping disabled and relies on the
        helper's own line budget; if the widget were allowed to wrap, the tail
        of a line would reappear detached at the opposite edge of the screen.
        """
        path = os.path.join(ROOT, "src", "E2Dub", "plugin.py")
        with open(path, "r", encoding="utf-8") as handle:
            source = handle.read()
        widgets = re.findall(r'<widget name="subtitle"[^>]*>', source)
        self.assertTrue(widgets, "no subtitle widget found in the skins")
        for widget in widgets:
            self.assertIn('noWrap="1"', widget)
            self.assertNotIn('noWrap="0"', widget)

    def test_cue_line_budget_matches_the_overlay_window(self):
        """A cue wrapped past the window loses its tail, which reads as a drop.

        The overlay reserves a fixed number of text lines and the helper wraps
        to that same number.  When the window was reduced from three lines to
        two, the wrapper was left at three and the last line of every long cue
        - always the end of the sentence - was rendered off-window.
        """
        path = os.path.join(ROOT, "src", "E2Dub", "plugin.py")
        with open(path, "r", encoding="utf-8") as handle:
            source = handle.read()
        match = re.search(r"^SUBTITLE_OVERLAY_MAX_LINES = (\d+)$", source, re.M)
        self.assertIsNotNone(
            match, "plugin.py must declare SUBTITLE_OVERLAY_MAX_LINES"
        )
        self.assertEqual(
            int(match.group(1)), subtitle_helper.SUBTITLE_CUE_MAX_LINES,
            "helper wrap budget and overlay window height disagree",
        )
        # The window height must be computed from that constant, not a literal.
        self.assertIn("points * SUBTITLE_OVERLAY_MAX_LINES", source)

    def test_no_cue_can_wrap_past_the_window(self):
        """Over-long sentences split into consecutive cues, never clip."""
        limit = subtitle_helper.SUBTITLE_CUE_MAX_LINES
        sentences = [
            u"جاده به دلیل عملیات راهسازی فقط یک لاین در بلوار استفاده می شد که "
            u"راننده نتوانست پیچ را بپیچد و به گالری مقابل برخورد کرد و وارد آن شد.",
            u"مصرف کننده طبیعتا به چنین خریدی تمایل داشته باشد، آن تمایل را هم "
            u"برای تکمیل کردن دارد، بنابراین آن محصول مدل جدید یا محصول دیگری "
            u"را با قیمت بیشتری خریداری می کند.",
            u"ا" * 400,
        ]
        for sentence in sentences:
            remaining = sentence
            recovered = []
            for _guard in range(40):
                if not remaining:
                    break
                cue, consumed = subtitle_helper._next_cue(
                    remaining, force=True, timed_out=True
                )
                self.assertTrue(cue and consumed > 0,
                                "cue splitter made no progress")
                lines = subtitle_helper._format_cue_lines(cue).split(u"\n")
                self.assertLessEqual(
                    len(lines), limit,
                    "cue wrapped to %d lines, window holds %d: %r"
                    % (len(lines), limit, cue),
                )
                recovered.append(cue.strip())
                remaining = remaining[consumed:]
            self.assertEqual(remaining, u"", "sentence was not fully consumed")
            # Nothing may be lost when a sentence is split across cues.  The
            # split point itself may drop the separating space, so compare the
            # characters rather than the spacing.
            self.assertEqual(
                u"".join(u"".join(recovered).split()),
                u"".join(sentence.split()),
            )

    def test_long_subtitle_formats_to_balanced_lines_without_losing_text(self):
        text = u"این یک جمله نسبتا بلند برای آزمایش نمایش زیرنویس زنده است که باید بدون شکستن معنایی متعادل دیده شود"
        formatted = subtitle_helper._format_cue_lines(text)
        self.assertLessEqual(
            formatted.count(u"\n"), subtitle_helper.SUBTITLE_CUE_MAX_LINES - 1
        )
        self.assertEqual(
            formatted.replace(u"\n", u" ").replace(u"  ", u" ").strip(),
            subtitle_helper._normalize_cue_text(text),
        )

    def test_incomplete_subtitle_cue_flushes_after_wallclock_timeout(self):
        published = []
        old_set_subtitle = subtitle_helper.set_subtitle
        old_steady_time = subtitle_helper.steady_time
        clock = [100.0]
        try:
            subtitle_helper.set_subtitle = (
                lambda text, *args, **kwargs: published.append(text)
            )
            subtitle_helper.steady_time = lambda: clock[0]
            flow = {
                "subtitle_current": "", "subtitle_sequence": 0,
                "subtitle_committed_len": 0, "subtitle_cue_id": 1,
                "subtitle_pending_since": 0.0,
            }
            subtitle_helper.publish_subtitle_chunk(
                flow, "این یک زیرنویس زنده است"
            )
            self.assertEqual(published, [])
            clock[0] += subtitle_helper.SUBTITLE_CUE_MAX_WAIT_SECONDS - 0.01
            subtitle_helper.flush_subtitle_cues(flow)
            self.assertEqual(published, [])
            clock[0] += 0.02
            subtitle_helper.flush_subtitle_cues(flow)
            self.assertEqual(len(published), 1)
            self.assertIn("زیرنویس", published[0])
            self.assertLessEqual(published[0].count("\n"), 2)
        finally:
            subtitle_helper.set_subtitle = old_set_subtitle
            subtitle_helper.steady_time = old_steady_time

    def test_short_punctuated_subtitle_does_not_wait_for_minimum_sentence(self):
        published = []
        old_set_subtitle = subtitle_helper.set_subtitle
        try:
            subtitle_helper.set_subtitle = (
                lambda text, *args, **kwargs: published.append(text)
            )
            flow = {
                "subtitle_current": "", "subtitle_sequence": 0,
                "subtitle_committed_len": 0, "subtitle_cue_id": 1,
                "subtitle_pending_since": 0.0,
            }
            subtitle_helper.publish_subtitle_chunk(flow, "بله.")
            self.assertEqual(published, ["بله."])
        finally:
            subtitle_helper.set_subtitle = old_set_subtitle

    def test_subtitle_same_turn_revisions_replace_instead_of_backlogging(self):
        old_path = subtitle_helper.SUBTITLE_STATE_FILE
        subtitle_helper.SUBTITLE_EVENTS[:] = []
        try:
            with tempfile.TemporaryDirectory() as directory:
                subtitle_helper.SUBTITLE_STATE_FILE = os.path.join(directory, "subtitle")
                subtitle_helper.set_subtitle("اول", 1, turn_id=7, revision=1, available_monotonic=51.0)
                subtitle_helper.set_subtitle("اول جدید", 2, turn_id=7, revision=2, available_monotonic=52.0)
                with open(subtitle_helper.SUBTITLE_STATE_FILE, "r", encoding="ascii") as handle:
                    state = json.load(handle)
                self.assertEqual(len(state["events"]), 1)
                self.assertEqual(state["events"][0]["text"], "اول جدید")
                self.assertEqual(state["events"][0]["revision"], 2)
                self.assertEqual(state["events"][0]["available_monotonic"], 52.0)
        finally:
            subtitle_helper.SUBTITLE_STATE_FILE = old_path
            subtitle_helper.SUBTITLE_EVENTS[:] = []

    def test_subtitle_timing_never_uses_translated_pcm_clock(self):
        with open(SUBTITLE_HELPER, "r", encoding="utf-8") as handle:
            source = handle.read()
        self.assertNotIn("output_timeline_bytes", source)
        self.assertNotIn("output_playback_anchor", source)
        self.assertNotIn("audio_position =", source)
        self.assertIn("available_monotonic", source)
        self.assertIn("input_source_start", source)
        self.assertIn("input_source_end", source)

    def test_gemini_connection_is_forced_through_ipv4(self):
        calls = {"family": None, "connected": None}

        class FakeSocket(object):
            def settimeout(self, value):
                calls["timeout"] = value

            def connect(self, address):
                calls["connected"] = address

            def close(self):
                pass

        old_getaddrinfo = helper.socket.getaddrinfo
        old_socket = helper.socket.socket
        try:
            def fake_getaddrinfo(host, port, family, socktype):
                calls["family"] = family
                return [(family, socktype, 6, "", ("203.0.113.5", port))]

            helper.socket.getaddrinfo = fake_getaddrinfo
            helper.socket.socket = lambda *args: FakeSocket()
            result = helper.create_ipv4_connection("example.test", 443, 15)
            self.assertIsInstance(result, FakeSocket)
            self.assertEqual(calls["family"], socket.AF_INET)
            self.assertEqual(calls["connected"], ("203.0.113.5", 443))
            self.assertEqual(calls["timeout"], 15)
        finally:
            helper.socket.getaddrinfo = old_getaddrinfo
            helper.socket.socket = old_socket

    def test_python2_ssl_read_timeout_is_retriable(self):
        self.assertTrue(helper.is_read_timeout(socket.timeout("timed out")))
        self.assertTrue(helper.is_read_timeout(ssl.SSLError("The read operation timed out")))
        self.assertTrue(helper.is_read_timeout(
            ssl.SSLError("The operation did not complete (read) (_ssl.c:1864)")
        ))
        self.assertFalse(helper.is_read_timeout(ssl.SSLError("certificate verify failed")))

    def test_python2_openssl_eagain_is_retriable(self):
        self.assertTrue(helper.is_read_timeout(ssl.SSLError(11, "Resource temporarily unavailable")))
        self.assertTrue(helper.is_read_timeout(OSError(11, "Resource temporarily unavailable")))

    def test_stalled_setup_uses_bounded_timeout_and_backoff(self):
        with open(HELPER, "r", encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn("deadline = steady_time() + SETUP_TIMEOUT_SECONDS", source)
        self.assertIn("backoff = min(backoff * 2, 30)", source)
        self.assertIn('healthy_session = result.get("ready")', source)
        self.assertIn('set_state("retrying", profile=profile', source)
        self.assertIn('"audio" if TRANSLATED_OUTPUT_STARTED.is_set()', source)
        self.assertIn('else "audio_buffering", **metrics', source)
        self.assertIn('set_state("audio", **context)', source)
        self.assertIn('set_state("streaming", profile=profile', source)

    def test_tls_handshake_is_not_limited_to_websocket_poll_timeout(self):
        self.assertEqual(helper.TLS_HANDSHAKE_TIMEOUT_SECONDS, 30)
        self.assertEqual(helper.HTTP_UPGRADE_TIMEOUT_SECONDS, 10)
        self.assertEqual(helper.WEBSOCKET_READ_TIMEOUT_SECONDS, 2)
        with open(HELPER, "r", encoding="utf-8") as handle:
            source = handle.read()
        handshake = source.index(
            "raw.settimeout(TLS_HANDSHAKE_TIMEOUT_SECONDS)"
        )
        wrapped = source.index("context.wrap_socket", handshake)
        websocket_poll = source.index(
            "tls.settimeout(WEBSOCKET_READ_TIMEOUT_SECONDS)", wrapped
        )
        self.assertLess(handshake, wrapped)
        self.assertLess(wrapped, websocket_poll)

    def test_connection_diagnostics_split_tcp_tls_and_websocket_stages(self):
        with open(HELPER, "r", encoding="utf-8") as handle:
            source = handle.read()
        for stage in ("tcp_connect", "tls_handshake", "websocket_upgrade"):
            self.assertIn("stage=%s" % stage, source)
        self.assertIn("tls_session_summary", source)
        self.assertIn("version=%s cipher=%s verified=%s", source)
        self.assertIn("subject_cn=%s issuer_cn=%s", source)
        self.assertIn("request_sent", source)
        self.assertNotIn("log(request", source)

    def test_tls_summary_exposes_only_public_session_metadata(self):
        class FakeTLS(object):
            def version(self):
                return "TLSv1.3"

            def cipher(self):
                return ("TLS_AES_256_GCM_SHA384", "TLSv1.3", 256)

            def getpeercert(self):
                return {
                    "subject": ((('commonName', '*.googleapis.com'),),),
                    "issuer": ((('commonName', 'Google Trust Services'),),),
                }

        summary = helper.tls_session_summary(FakeTLS(), True)
        self.assertIn("version=TLSv1.3", summary)
        self.assertIn("cipher=TLS_AES_256_GCM_SHA384", summary)
        self.assertIn("verified=yes", summary)
        self.assertIn("subject_cn=*.googleapis.com", summary)
        self.assertIn("issuer_cn=Google Trust Services", summary)

    def test_upgrade_failure_keeps_safe_http_status_only(self):
        code, line = helper.parse_http_status(
            "HTTP/1.1 429 Too Many Requests\r\nContent-Length: 0\r\n\r\n"
        )
        self.assertEqual(code, 429)
        self.assertEqual(line, "HTTP/1.1 429 Too Many Requests")
        error = helper.WebSocketUpgradeError(code, line)
        self.assertIn("HTTP/1.1 429", str(error))
        self.assertNotIn("?key=", str(error))
        detail = helper.parse_http_error_body(json.dumps({"error": {
            "code": 429,
            "status": "RESOURCE_EXHAUSTED",
            "message": "quota exhausted",
        }}).encode("utf-8"))
        self.assertIn("status=RESOURCE_EXHAUSTED", detail)
        self.assertIn("message=quota exhausted", detail)

    def test_websocket_preserves_bytes_read_after_upgrade_headers(self):
        class FakeSocket(object):
            def recv(self, size):
                return b"cd"[:size]

        ws = helper.WebSocket("unused")
        ws.sock = FakeSocket()
        ws.recv_buffer = bytearray(b"ab")
        self.assertEqual(ws._recv_exact(4), b"abcd")

    def test_header_reader_preserves_first_websocket_bytes(self):
        class FakeSocket(object):
            def __init__(self):
                self.data = (
                    b"HTTP/1.1 101 Switching Protocols\r\n"
                    b"Upgrade: websocket\r\n\r\n\x81\x00"
                )

            def recv(self, size):
                result, self.data = self.data[:size], self.data[size:]
                return result

        ws = helper.WebSocket("unused")
        headers, remainder = ws._read_headers(FakeSocket())
        self.assertTrue(headers.startswith("HTTP/1.1 101"))
        self.assertEqual(remainder, b"\x81\x00")

    def test_live_translation_interruption_preserves_received_audio(self):
        encoded = helper.base64.b64encode(b"translated")
        if not isinstance(encoded, str):
            encoded = encoded.decode("ascii")

        class FakeWebSocket(object):
            def __init__(self):
                self.messages = [
                    {"serverContent": {"modelTurn": {"parts": [{
                        "inlineData": {"data": encoded}
                    }]}}},
                    {"serverContent": {"interrupted": True}},
                ]

            def recv_message(self):
                if not self.messages:
                    raise IOError("done")
                return 1, json.dumps(self.messages.pop(0)).encode("utf-8")

        helper.OUTPUT.clear()
        dead = threading.Event()
        ready = threading.Event()
        failure = []
        flow = {"input_bytes": 0, "output_bytes": 0}
        helper.receiver(
            FakeWebSocket(), dead, ready, failure,
            {"profile": "managed", "attempt": 1},
            flow,
        )
        self.assertTrue(dead.is_set())
        self.assertEqual(helper.OUTPUT.take(len(b"translated")), b"translated")
        self.assertEqual(flow["interruptions"], 1)

    def test_goaway_notice_keeps_receiving_until_socket_closes(self):
        encoded = helper.base64.b64encode(b"after notice")
        if not isinstance(encoded, str):
            encoded = encoded.decode("ascii")

        class FakeWebSocket(object):
            def __init__(self):
                self.messages = [
                    {"goAway": {"timeLeft": "50s"}},
                    {"serverContent": {"modelTurn": {"parts": [{
                        "inlineData": {"data": encoded}
                    }]}}},
                ]

            def recv_message(self):
                if not self.messages:
                    raise IOError("server closed")
                return 1, json.dumps(self.messages.pop(0)).encode("utf-8")

        helper.OUTPUT.clear()
        dead = threading.Event()
        failure = []
        flow = {"input_bytes": 0, "output_bytes": 0}
        helper.receiver(
            FakeWebSocket(), dead, threading.Event(), failure,
            {"profile": "official", "attempt": 1}, flow,
        )
        self.assertTrue(flow["go_away_seen"])
        self.assertEqual(helper.OUTPUT.take(len(b"after notice")), b"after notice")
        self.assertEqual(str(failure[0]), "server closed")

    def test_goaway_reconnect_leaves_setup_margin(self):
        self.assertEqual(helper.goaway_reconnect_delay("50s"), 42.0)
        self.assertEqual(helper.goaway_reconnect_delay("5.5 seconds"), 0.0)
        self.assertEqual(helper.goaway_reconnect_delay("unknown"), 0.0)

    def test_fast_reconnect_preserves_audio_while_hard_failure_clears_it(self):
        with open(helper.__file__, "r", encoding="utf-8") as handle:
            source = handle.read()
        fast = source.split("if fast_reconnect:", 1)[1]
        preserve, clear = fast.split("else:", 1)
        self.assertNotIn("OUTPUT.clear()", preserve)
        self.assertIn("OUTPUT.clear()", clear)

    def test_fast_reconnect_resumes_session_and_keeps_recent_source_audio(self):
        with open(helper.__file__, "r", encoding="utf-8") as handle:
            source = handle.read()
        body = source.split("def connect_and_stream", 1)[1]
        body = body.split("def stop_handler", 1)[0]
        self.assertIn("if not resume:", body)
        self.assertIn("SESSION_HANDLE[0] if resume else None", body)
        self.assertIn("input_age_allowance", body)

    def test_audio_buffer_can_discard_stale_session_audio(self):
        audio = helper.AudioBuffer()
        audio.append(b"old audio")
        audio.clear()
        self.assertEqual(audio.take(2), b"\x00\x00")

    def test_helper_shutdown_joins_worker_threads_briefly(self):
        with open(HELPER, "r", encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn("thread.join(0.4)", source)

    def test_translated_pcm_output_cannot_block_on_player(self):
        with open(HELPER, "r", encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn("udp.setblocking(False)", source)
        self.assertIn("udp.sendto(frame, destination)", source)
        self.assertNotIn("os.write(1, frame", source)
        self.assertIn("catchup=%.2fs udp_drops=%d", source)

    def test_audio_sync_uses_first_gemini_source_anchor_not_engine_start(self):
        with open(HELPER, "r", encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn("FIRST_TRANSLATED_SOURCE_ANCHOR", source)
        self.assertIn("translated_source_anchor + playback_delay", source)
        self.assertIn("AUDIO_SYNC_CORRECTION_SECONDS", source)
        self.assertIn("translated_due = video_due", source)
        self.assertNotIn("startTimeshift", source)

    def test_pcm_writer_emits_one_realtime_udp_datagram(self):
        receiver = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        receiver.bind(("127.0.0.1", 0))
        receiver.settimeout(1.0)
        old_port = helper.DUB_UDP_PORT
        old_delay = helper.PLAYBACK_DELAY_SECONDS
        old_sync = helper.AUDIO_SYNC_CORRECTION_SECONDS
        old_anchor = helper.SOURCE_CAPTURE_ANCHOR[0]
        old_first = helper.FIRST_TRANSLATED_AT[0]
        old_translated_source = helper.FIRST_TRANSLATED_SOURCE_ANCHOR[0]
        helper.DUB_UDP_PORT = receiver.getsockname()[1]
        helper.PLAYBACK_DELAY_SECONDS = 0.0
        helper.AUDIO_SYNC_CORRECTION_SECONDS = 0.0
        helper.STOP.clear()
        helper.OUTPUT.clear()
        now = helper.steady_time()
        helper.SOURCE_CAPTURE_ANCHOR[0] = now - 0.05
        helper.FIRST_TRANSLATED_AT[0] = now
        helper.FIRST_TRANSLATED_SOURCE_ANCHOR[0] = now - 0.05
        helper.TRANSLATED_OUTPUT_STARTED.set()
        helper.OUTPUT.append(b"\x55" * helper.OUTPUT_FRAME_BYTES)
        thread = threading.Thread(target=helper.pcm_writer)
        thread.start()
        try:
            packet, _address = receiver.recvfrom(65535)
            deadline = time.monotonic() + 1.0
            while packet == b"\x00" * helper.OUTPUT_FRAME_BYTES and time.monotonic() < deadline:
                packet, _address = receiver.recvfrom(65535)
            self.assertEqual(packet, b"\x55" * helper.OUTPUT_FRAME_BYTES)
        finally:
            helper.STOP.set()
            thread.join(1.0)
            helper.STOP.clear()
            helper.DUB_UDP_PORT = old_port
            helper.PLAYBACK_DELAY_SECONDS = old_delay
            helper.AUDIO_SYNC_CORRECTION_SECONDS = old_sync
            helper.SOURCE_CAPTURE_ANCHOR[0] = old_anchor
            helper.FIRST_TRANSLATED_AT[0] = old_first
            helper.FIRST_TRANSLATED_SOURCE_ANCHOR[0] = old_translated_source
            helper.TRANSLATED_OUTPUT_STARTED.clear()
            receiver.close()
        self.assertFalse(thread.is_alive())

    def test_audio_buffer_pads_silence(self):
        audio = helper.AudioBuffer()
        audio.append(b"\x01\x02")
        self.assertEqual(audio.size(), 2)
        self.assertEqual(audio.take(4), b"\x01\x02\x00\x00")

    def test_audio_buffer_caps_old_data(self):
        audio = helper.AudioBuffer()
        audio.append(b"x" * (helper.MAX_OUTPUT_BYTES + 4))
        self.assertEqual(len(audio._data), helper.MAX_OUTPUT_BYTES)
        self.assertEqual(audio.dropped_size(), 4)

    def test_burst_capacity_and_startup_jitter_are_separate(self):
        self.assertEqual(helper.OUTPUT_FRAME_BYTES, 960)
        self.assertGreaterEqual(helper.MAX_OUTPUT_BYTES / 48000.0, 3.0)
        self.assertLessEqual(helper.MAX_OUTPUT_BYTES, 512 * 1024)
        self.assertLessEqual(helper.AUDIO_JITTER_SECONDS, 0.3)

    def test_bytearray_conversion_preserves_binary_data(self):
        value = bytearray([0, 1, 127, 128, 255])
        self.assertEqual(helper.to_bytes(value), b"\x00\x01\x7f\x80\xff")

    def test_setup_uses_continuous_translation_without_conversational_vad(self):
        helper.SESSION_HANDLE[0] = "resume-token"
        setup = helper.setup_message("managed")["setup"]
        self.assertEqual(setup["model"], "models/gemini-3.5-live-translate-preview")
        self.assertEqual(
            setup["generationConfig"]["translationConfig"]["targetLanguageCode"],
            "fa",
        )
        self.assertNotIn("inputAudioTranscription", setup)
        self.assertNotIn(
            "inputAudioTranscription", setup["generationConfig"]
        )
        self.assertFalse(
            setup["generationConfig"]["translationConfig"]["echoTargetLanguage"]
        )
        self.assertEqual(setup["sessionResumption"], {"handle": None})
        self.assertNotIn("contextWindowCompression", setup)
        self.assertNotIn("realtimeInputConfig", setup)
        helper.SESSION_HANDLE[0] = None

    def test_setup_attaches_opaque_session_resumption_handle(self):
        setup = helper.setup_message(
            "official", session_handle="opaque-server-token"
        )["setup"]
        self.assertEqual(
            setup["sessionResumption"], {"handle": "opaque-server-token"}
        )

    def test_minimal_setup_matches_translation_baseline(self):
        setup = helper.setup_message("minimal")["setup"]
        self.assertEqual(
            set(setup), {"model", "generationConfig", "sessionResumption"}
        )
        self.assertEqual(setup["generationConfig"]["responseModalities"], ["AUDIO"])

    def test_structured_state_is_atomic_and_sanitized(self):
        old = helper.STATE_FILE
        directory = tempfile.mkdtemp()
        helper.STATE_FILE = os.path.join(directory, "state")
        try:
            helper.set_state(
                "retrying", profile="minimal", attempt=2,
                detail="bad https://example.test/ws?key=SECRET\nnext",
            )
            with open(helper.STATE_FILE, "r", encoding="utf-8") as handle:
                state = json.load(handle)
            self.assertEqual(state["state"], "retrying")
            self.assertEqual(state["attempt"], 2)
            self.assertNotIn("SECRET", state["detail"])
            self.assertNotIn("\n", state["detail"])
        finally:
            helper.STATE_FILE = old

    def test_close_frame_preserves_code_and_reason(self):
        class FakeSocket:
            def __init__(self, data):
                self.data = data

            def recv(self, size):
                result, self.data = self.data[:size], self.data[size:]
                return result

            def sendall(self, data):
                pass

        reason = b"quota"
        payload = struct.pack("!H", 1013) + reason
        ws = helper.WebSocket("unused")
        ws.sock = FakeSocket(bytes([0x88, len(payload)]) + payload)
        with self.assertRaises(helper.WebSocketClosed) as raised:
            ws.recv_message()
        self.assertEqual(raised.exception.code, 1013)
        self.assertEqual(raised.exception.reason, "quota")

    def test_fast_reconnect_is_limited_to_transport_and_migration(self):
        self.assertTrue(helper.should_fast_reconnect(IOError("connection lost")))
        self.assertTrue(helper.should_fast_reconnect(helper.GoAwayError("move")))
        self.assertFalse(helper.should_fast_reconnect(
            helper.LiveAPIError("RESOURCE_EXHAUSTED")
        ))
        self.assertFalse(helper.should_fast_reconnect(
            helper.WebSocketClosed(1013, "try again later")
        ))

    def test_subtitle_transport_loss_is_fast_but_http_403_uses_backoff(self):
        self.assertTrue(subtitle_helper.should_fast_reconnect(
            IOError("The write operation timed out")
        ))
        self.assertTrue(subtitle_helper.should_fast_reconnect(
            subtitle_helper.GoAwayError("move")
        ))
        self.assertFalse(subtitle_helper.should_fast_reconnect(
            subtitle_helper.WebSocketUpgradeError(
                403, "HTTP/1.1 403 Forbidden"
            )
        ))

    def test_subtitle_input_is_gated_while_connection_is_unavailable(self):
        with open(SUBTITLE_HELPER, "r", encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn("STREAM_ACCEPTING_INPUT.is_set()", source)
        self.assertIn("STREAM_ACCEPTING_INPUT.set()", source)
        self.assertIn("STREAM_ACCEPTING_INPUT.clear()", source)
        self.assertIn("disconnected_dropped=%d", source)

    def test_receiver_surfaces_live_api_error(self):
        class FakeWebSocket:
            def recv_message(self):
                return 1, json.dumps({"error": {
                    "code": 429, "status": "RESOURCE_EXHAUSTED",
                    "message": "rate limit",
                }}).encode("utf-8")

        dead = threading.Event()
        ready = threading.Event()
        failure = []
        helper.receiver(FakeWebSocket(), dead, ready, failure,
                        {"profile": "minimal", "attempt": 3},
                        {"input_bytes": 0, "output_bytes": 0})
        self.assertTrue(dead.is_set())
        self.assertIsInstance(failure[0], helper.LiveAPIError)
        self.assertIn("RESOURCE_EXHAUSTED", str(failure[0]))

    def test_audio_first_translation_latency_is_published_for_receiver_tuning(self):
        with open(AUDIO_HELPER, "r", encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn("first_input_captured_at", source)
        self.assertIn("first_input_sent_at", source)
        self.assertIn("first_audio_latency_ms", source)
        self.assertIn("first_audio_send_latency_ms", source)


    def test_healthy_session_uses_fast_reconnect_and_flow_telemetry(self):
        with open(HELPER, "r", encoding="utf-8") as handle:
            source = handle.read()
        self.assertEqual(helper.HEALTHY_RECONNECT_DELAY_SECONDS, 0.25)
        self.assertIn('if fast_reconnect else backoff', source)
        self.assertIn('"Audio flow: source=', source)


if __name__ == "__main__":
    unittest.main()
