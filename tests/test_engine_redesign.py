# -*- coding: utf-8 -*-
import importlib.util
import json
import os
import tempfile
import threading
import unittest

ROOT = os.path.dirname(os.path.dirname(__file__))
SRC = os.path.join(ROOT, "src", "E2Dub")


def load_file(name, module_name):
    path = os.path.join(SRC, name)
    spec = importlib.util.spec_from_file_location(module_name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class EngineSplitTests(unittest.TestCase):
    def test_audio_helper_has_no_subtitle_scheduler_or_state(self):
        path = os.path.join(SRC, "e2dub_audio_helper.py")
        source = open(path, "r", encoding="utf-8").read()
        self.assertNotIn("def set_subtitle", source)
        self.assertNotIn("def publish_subtitle_chunk", source)
        self.assertNotIn("SUBTITLE_STATE_FILE", source)
        self.assertIn("def pcm_writer", source)
        setup = load_file("e2dub_audio_helper.py", "split_audio_helper").setup_message("minimal")["setup"]
        self.assertNotIn("inputAudioTranscription", setup)
        self.assertNotIn("outputAudioTranscription", setup)

    def test_subtitle_helper_has_no_translated_pcm_output_path(self):
        path = os.path.join(SRC, "e2dub_subtitle_helper.py")
        source = open(path, "r", encoding="utf-8").read()
        self.assertNotIn("class AudioBuffer", source)
        self.assertNotIn("def pcm_writer", source)
        self.assertNotIn("DUB_UDP_PORT", source)
        self.assertNotIn("output_timeline_bytes", source)
        helper = load_file("e2dub_subtitle_helper.py", "split_subtitle_helper")
        setup = helper.setup_message("official")["setup"]
        self.assertEqual(setup["inputAudioTranscription"], {})
        self.assertEqual(setup["outputAudioTranscription"], {})
        self.assertNotIn("inputAudioTranscription", setup["generationConfig"])
        self.assertNotIn("outputAudioTranscription", setup["generationConfig"])
        self.assertNotIn("realtimeInputConfig", setup)
        self.assertEqual(setup["sessionResumption"], {"handle": None})

    def test_subtitle_partial_updates_revise_one_cue_until_sentence_end(self):
        helper = load_file("e2dub_subtitle_helper.py", "split_subtitle_cues")
        published = []
        old_set = helper.set_subtitle
        old_time = helper.steady_time
        clock = [100.0]
        try:
            helper.set_subtitle = lambda text, *args, **kwargs: published.append((text, kwargs))
            helper.steady_time = lambda: clock[0]
            flow = {
                "subtitle_current": "", "subtitle_sequence": 0,
                "subtitle_committed_len": 0, "subtitle_cue_id": 1,
                "subtitle_active_cue_id": None,
                "subtitle_active_revision": 0,
                "subtitle_active_text": "",
                "subtitle_pending_since": 0.0,
                "input_transcription": "source",
            }

            # Low latency: after ~400 ms show a provisional beginning.
            helper.publish_subtitle_chunk(flow, "سلام")
            self.assertEqual(published, [])
            clock[0] += 0.41
            helper.flush_subtitle_cues(flow)
            self.assertEqual(len(published), 1)
            self.assertEqual(published[-1][1]["turn_id"], 1)
            self.assertEqual(published[-1][1]["revision"], 1)
            self.assertFalse(published[-1][1]["final"])

            # More words revise the same visible cue; they do not create a
            # second short subtitle that pushes the first one off-screen.
            helper.publish_subtitle_chunk(flow, " به برنامه امشب خوش آمدید")
            clock[0] += 0.41
            helper.flush_subtitle_cues(flow)
            self.assertEqual(len(published), 2)
            self.assertEqual(published[-1][1]["turn_id"], 1)
            self.assertEqual(published[-1][1]["revision"], 2)
            self.assertFalse(published[-1][1]["final"])

            # Sentence punctuation finalizes that same cue.
            helper.publish_subtitle_chunk(flow, "؟")
            self.assertEqual(len(published), 3)
            self.assertEqual(published[-1][1]["turn_id"], 1)
            self.assertEqual(published[-1][1]["revision"], 3)
            self.assertTrue(published[-1][1]["final"])
            self.assertIn("سلام", published[-1][0])

            # The following sentence is the first event allowed to replace it.
            helper.publish_subtitle_chunk(flow, " حال شما چطور است؟")
            self.assertEqual(len(published), 4)
            self.assertEqual(published[-1][1]["turn_id"], 2)
            self.assertEqual(published[-1][1]["revision"], 1)
            self.assertTrue(published[-1][1]["final"])
        finally:
            helper.set_subtitle = old_set
            helper.steady_time = old_time

    def test_dreamos_subtitle_engine_uses_passive_dvb_tap_not_streamproxy(self):
        import sys
        if SRC not in sys.path:
            sys.path.insert(0, SRC)
        engine_module = load_file("e2dub_subtitle_engine.py", "split_subtitle_passive")
        spawned = []

        class Pipe(object):
            def close(self):
                pass

        class Process(object):
            def __init__(self):
                self.stdout = Pipe()

        def spawn(args, stdin=None, stdout=None, **kwargs):
            spawned.append((list(args), stdin, stdout))
            return Process()

        engine = engine_module.SubtitleEngine({"spawn": spawn, "log": lambda message: None})
        context = {
            "worker_python": "/usr/bin/python",
            "dvb_audio_tap": "/plugin/e2dub_dvb_audio_tap.py",
            "audio_pid": 0x123,
            "pmt_pid": 0x100,
            "ffmpeg_path": "/usr/bin/ffmpeg",
            "subtitle_helper": "/plugin/e2dub_subtitle_helper.py",
            "target_language": "fa",
            "key_file": "/root/apikey.txt",
            "is_oe_alliance": False,
            "source_url": "http://127.0.0.1:8001/SHOULD-NOT-BE-USED",
            "audio_stream": "0:i:0x123",
            "capture_backend": {"mode": "dreamos-raw-pcm"},
        }
        self.assertTrue(engine.start(context))
        self.assertEqual(len(spawned), 3)
        self.assertIn("--pid", spawned[0][0])
        self.assertIn("291", spawned[0][0])
        self.assertIn("--pmt-pid", spawned[0][0])
        self.assertIn("256", spawned[0][0])
        self.assertIn("pipe:0", spawned[1][0])
        self.assertEqual(spawned[2][0][2], context["subtitle_helper"])
        self.assertFalse(any("127.0.0.1:8001" in arg for call in spawned for arg in call[0]))

    def test_oe_subtitle_tap_maps_the_active_pid_without_audio_engine_relay(self):
        """VU+ subtitle capture stays standalone despite a multi-service PAT."""
        import sys
        if SRC not in sys.path:
            sys.path.insert(0, SRC)
        engine_module = load_file("e2dub_subtitle_engine.py", "oe_subtitle_pid_map")
        spawned = []

        class Pipe(object):
            def close(self):
                pass

        class Process(object):
            def __init__(self):
                self.stdout = Pipe()

        def spawn(args, stdin=None, stdout=None, **kwargs):
            spawned.append((list(args), stdin, stdout))
            return Process()

        engine = engine_module.SubtitleEngine({"spawn": spawn,
                                               "log": lambda message: None})
        context = {
            "worker_python": "/usr/bin/python3",
            "dvb_audio_tap": "/plugin/e2dub_dvb_audio_tap.py",
            "audio_pid": 0x22A, "pmt_pid": 0x227,
            "video_pid": 0x228, "pcr_pid": 0x228,
            "ffmpeg_path": "/usr/bin/ffmpeg",
            "subtitle_helper": "/plugin/e2dub_subtitle_helper.py",
            "target_language": "fa", "key_file": "/home/root/apikey.txt",
            "is_oe_alliance": True,
            "source_url": "http://127.0.0.1:8001/SHOULD-NOT-BE-USED",
            "audio_stream": "0:i:0x22A",
            "capture_backend": {"mode": "ffmpeg-raw-pcm"},
            "relay": "/plugin/e2dub_relay.py",
        }

        self.assertTrue(engine.start(context))
        self.assertEqual(len(spawned), 3)
        tap, capture, helper = [item[0] for item in spawned]
        self.assertIn("--video-pid", tap)
        self.assertIn("552", tap)
        self.assertEqual(capture[capture.index("-map") + 1], "0:i:0x22A")
        self.assertEqual(helper[2], context["subtitle_helper"])
        self.assertFalse(any(context["relay"] in call[0] for call in spawned))
        self.assertFalse(any("127.0.0.1:8001" in arg
                             for call in spawned for arg in call[0]))

    def test_audio_engine_oealliance_uses_one_mixed_track_dreamos_keeps_dual_fallback(self):
        import sys
        if SRC not in sys.path:
            sys.path.insert(0, SRC)
        engine_module = load_file("e2dub_audio_engine.py", "split_audio_layout")
        engine = engine_module.AudioEngine({"spawn": lambda *args, **kwargs: None,
                                            "log": lambda message: None})
        context = {
            "ffmpeg_path": "/usr/bin/ffmpeg",
            "is_oe_alliance": True,
            "audio_stream": "0:i:0x123",
            "original_volume": 50,
            "dub_udp_port": 19877,
            "translated_audio_pid": 0x110,
            "original_audio_pid": 0x111,
            "target_language": "fa",
            "local_service_id": 1,
            "local_tsid": 1,
            "local_onid": 1,
        }
        oe_args = engine._playback_args(dict(context))
        self.assertIn("[mixed]", oe_args)
        self.assertNotIn("[fallback]", oe_args)
        self.assertIn("1:272", oe_args)
        self.assertNotIn("2:273", oe_args)
        self.assertEqual(oe_args.count("-map"), 2)
        self.assertIn("title=E2Dub Translation", oe_args)
        self.assertNotIn("title=Original Audio", oe_args)
        self.assertLess(oe_args.index("pipe:0"),
                        next(i for i, value in enumerate(oe_args)
                             if value.startswith("udp://127.0.0.1:19877")))

        dream_context = dict(context)
        dream_context["is_oe_alliance"] = False
        dream_args = engine._playback_args(dream_context)
        self.assertIn("[fallback]", dream_args)
        self.assertIn("1:272", dream_args)
        self.assertIn("2:273", dream_args)
        self.assertEqual(dream_args.count("-map"), 3)
        self.assertIn("title=Original Audio", dream_args)
        self.assertGreater(dream_args.index("pipe:0"),
                           next(i for i, value in enumerate(dream_args)
                                if value.startswith("udp://127.0.0.1:19877")))
        self.assertIn("-re", dream_args)
        self.assertLess(dream_args.index("-re"), dream_args.index("pipe:0"))
        self.assertNotIn("-re", oe_args)

        source = open(os.path.join(SRC, "e2dub_audio_engine.py"), "r", encoding="utf-8").read()
        self.assertIn('"--playback-delay"', source)
        self.assertIn('"--sync-correction"', source)
        self.assertNotIn('http_args.append("paced")', source)
        self.assertIn('receiver_audio=%s http_pacing=%s', source)

    def test_oe_audio_engine_passes_direct_dvb_service_pids_to_relay(self):
        import sys
        if SRC not in sys.path:
            sys.path.insert(0, SRC)
        engine_module = load_file("e2dub_audio_engine.py", "oe_direct_dvb_audio")
        spawned = []

        class Pipe(object):
            def close(self):
                pass

        class Process(object):
            def __init__(self, with_stdout=False):
                self.stdout = Pipe() if with_stdout else None

        def spawn(args, stdin=None, stdout=None, **kwargs):
            process = Process(stdout == engine_module.subprocess.PIPE)
            spawned.append((list(args), stdin, stdout, kwargs, process))
            return process

        engine = engine_module.AudioEngine({"spawn": spawn, "log": lambda message: None})
        context = {
            "ffmpeg_path": "/usr/bin/ffmpeg",
            "is_oe_alliance": True,
            "audio_stream": "0:i:0x123",
            "audio_pid": 0x123, "pmt_pid": 0x100,
            "video_pid": 0x200, "pcr_pid": 0x200,
            "original_volume": 50,
            "dub_udp_port": 19877, "live_ts_udp_port": 19878,
            "translated_audio_pid": 0x110, "original_audio_pid": 0x111,
            "target_language": "fa",
            "local_service_id": 1, "local_tsid": 1, "local_onid": 1,
            "fixed_delay": 4.0, "audio_sync_correction": 0.0,
            "capture_backend": {"mode": "ffmpeg-raw-pcm"},
            "worker_python": "/usr/bin/python3",
            "key_file": "/home/root/apikey.txt",
            "audio_helper": "/plugin/e2dub_audio_helper.py",
            "relay": "/plugin/e2dub_relay.py",
            "http_relay": "/plugin/e2dub_http.py",
            "relay_state_file": "/tmp/relay",
            "http_state_file": "/tmp/http",
            "http_port": 19876,
            "source_url": "http://127.0.0.1:8001/service",
        }
        self.assertTrue(engine.start(context))
        relay_calls = [call for call in spawned if len(call[0]) > 2 and
                       call[0][2] == context["relay"]]
        self.assertEqual(len(relay_calls), 1)
        relay_args = relay_calls[0][0]
        self.assertEqual(relay_args[-6:-2], ["291", "256", "512", "512"])
        self.assertEqual(relay_args[-2:], ["--audio-startup-state", "/tmp/e2dub-audio-helper-state"])
        self.assertIn(context["source_url"], relay_args)

    def test_subtitle_engine_fixed_delay_uses_pre_delay_capture_and_bitexact_remux(self):
        import sys
        if SRC not in sys.path:
            sys.path.insert(0, SRC)
        engine_module = load_file("e2dub_subtitle_engine.py", "split_subtitle_delay")
        spawned = []

        class Pipe(object):
            def close(self):
                pass

        class Process(object):
            def __init__(self, with_stdout=False):
                self.stdout = Pipe() if with_stdout else None

        def spawn(args, stdin=None, stdout=None, **kwargs):
            process = Process(stdout == engine_module.subprocess.PIPE)
            spawned.append((list(args), stdin, stdout, kwargs, process))
            return process

        engine = engine_module.SubtitleEngine({"spawn": spawn, "log": lambda message: None})
        context = {
            "worker_python": "/usr/bin/python",
            "dvb_audio_tap": "/plugin/e2dub_dvb_audio_tap.py",
            "audio_pid": 0x123, "pmt_pid": 0x100,
            "ffmpeg_path": "/usr/bin/ffmpeg",
            "subtitle_helper": "/plugin/e2dub_subtitle_helper.py",
            "target_language": "fa", "key_file": "/root/apikey.txt",
            "is_oe_alliance": False,
            "source_url": "http://127.0.0.1:8001/SERVICE",
            "audio_stream": "0:i:0x123",
            "capture_backend": {"mode": "dreamos-raw-pcm"},
            "live_ts_udp_port": 19878,
            "subtitle_fixed_delay": 0.60,
            "subtitle_relay_delay": 0.50,
            "subtitle_native_buffer_ms": 100,
            "relay": "/plugin/e2dub_relay.py",
            "relay_state_file": "/tmp/relay",
            "http_relay": "/plugin/e2dub_http.py",
            "http_state_file": "/tmp/http",
            "http_port": 19876,
            "local_service_id": 1, "local_tsid": 1, "local_onid": 1,
        }
        self.assertTrue(engine.start(context))
        self.assertEqual(len(spawned), 5)
        capture, helper, relay, remux, http = [item[0] for item in spawned]
        self.assertTrue(any("udp://127.0.0.1:19878" in value for value in capture))
        self.assertIn("262144", capture)
        self.assertEqual(helper[2], context["subtitle_helper"])
        self.assertEqual(relay[2], context["relay"])
        self.assertIn("0.500", relay)
        self.assertIn("-c:v", remux)
        self.assertIn("copy", remux)
        self.assertIn("-c:a", remux)
        self.assertNotIn("filter_complex", " ".join(remux))
        self.assertNotEqual(http[-1], "paced")
        self.assertTrue(spawned[2][3].get("latency_sensitive"))
        self.assertTrue(spawned[3][3].get("latency_sensitive"))
        self.assertTrue(spawned[4][3].get("latency_sensitive"))

        spawned[:] = []
        engine = engine_module.SubtitleEngine({"spawn": spawn, "log": lambda message: None})
        context.update(
            is_oe_alliance=True, video_pid=0x200,
            capture_backend={"mode": "ffmpeg-raw-pcm"},
            subtitle_fixed_delay=5.0, subtitle_relay_delay=5.0,
            subtitle_av_delay=5.0, subtitle_native_buffer_ms=0,
        )
        self.assertTrue(engine.start(context))
        capture, helper, relay, remux, http = [item[0] for item in spawned]
        self.assertEqual(capture[capture.index("-map") + 1], "0:i:0x123")
        self.assertEqual(helper[-2:], ["--av-delay", "5.00"])
        self.assertEqual(relay[4], "5.000")
        self.assertEqual(relay[-4:], ["291", "256", "512", "512"])
        self.assertEqual(remux[remux.index("-map") + 1], "0:i:0x200")
        self.assertEqual(remux[remux.index("-c:a") + 1], "copy")


class PluginRecoveryTests(unittest.TestCase):
    def _plugin_test_support(self):
        path = os.path.join(ROOT, "tests", "test_plugin_smoke.py")
        spec = importlib.util.spec_from_file_location("redesign_plugin_support", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_audio_retry_switches_track_only_and_preserves_pipeline(self):
        support = self._plugin_test_support()
        plugin = support.load_plugin()
        plugin.config.plugins.e2dub.outputMode.value = "audio"
        session = support.FakeSession()
        # local reference makes audio-track selection legal
        session.nav.ref = support.FakeRef("1:0:1:1:1:1:0:0:0:0:http://127.0.0.1:19876/e2dub.ts")
        controller = plugin.E2DubController(session)
        controller.enabled = True
        controller.active = True
        controller._connection_retry_since = plugin.time.time() - 2.0
        controller._read_helper_state = lambda: {"state": "retrying", "detail": "network lost"}
        cleaned = []
        played = []
        controller._cleanup_processes = lambda: cleaned.append(True)
        original_play = session.nav.playService
        session.nav.playService = lambda ref: played.append(ref)
        controller._notify = lambda *args, **kwargs: None
        controller._log = lambda *args, **kwargs: None
        controller._monitor_gemini_connection()
        self.assertTrue(controller._audio_fallback_active)
        self.assertEqual(session.nav.service.audio_tracks.current, 1)
        self.assertEqual(cleaned, [])
        self.assertEqual(played, [])
        session.nav.playService = original_play

    def test_audio_recovery_returns_to_translation_track_without_video_restart(self):
        support = self._plugin_test_support()
        plugin = support.load_plugin()
        plugin.config.plugins.e2dub.outputMode.value = "audio"
        session = support.FakeSession()
        session.nav.ref = support.FakeRef("1:0:1:1:1:1:0:0:0:0:http://127.0.0.1:19876/e2dub.ts")
        controller = plugin.E2DubController(session)
        controller.enabled = True
        controller.active = True
        controller._audio_fallback_active = True
        controller._preferred_local_audio_track = 1
        session.nav.service.audio_tracks.current = 1
        controller._read_helper_state = lambda: {"state": "audio"}
        played = []
        session.nav.playService = lambda ref: played.append(ref)
        controller._log = lambda *args, **kwargs: None
        controller._monitor_gemini_connection()
        self.assertFalse(controller._audio_fallback_active)
        self.assertEqual(session.nav.service.audio_tracks.current, 0)
        self.assertEqual(played, [])

    def test_subtitle_retry_never_changes_dvb_service(self):
        support = self._plugin_test_support()
        plugin = support.load_plugin()
        plugin.config.plugins.e2dub.outputMode.value = "subtitles"
        session = support.FakeSession()
        original_ref = session.nav.ref
        controller = plugin.E2DubController(session)
        controller.enabled = True
        controller.active = True
        controller._read_helper_state = lambda: {"state": "retrying", "detail": "network lost"}
        controller._clear_stale_subtitle = lambda: None
        controller._log = lambda *args, **kwargs: None
        played = []
        session.nav.playService = lambda ref: played.append(ref)
        controller._monitor_gemini_connection()
        self.assertEqual(played, [])
        self.assertIs(session.nav.ref, original_ref)
        self.assertTrue(controller.active)

    def test_audio_and_subtitle_settings_are_independent(self):
        support = self._plugin_test_support()
        plugin = support.load_plugin()
        controller = plugin.E2DubController(support.FakeSession())
        plugin.config.plugins.e2dub.audio.language.value = "ar"
        plugin.config.plugins.e2dub.subtitle.language.value = "fa"
        plugin.config.plugins.e2dub.audio.syncCorrection.value = "0.50"
        plugin.config.plugins.e2dub.subtitle.syncCorrection.value = "-0.50"
        plugin.config.plugins.e2dub.outputMode.value = "audio"
        self.assertEqual(controller.target_language(), "ar")
        self.assertEqual(controller.sync_correction("audio"), 0.5)
        plugin.config.plugins.e2dub.outputMode.value = "subtitles"
        self.assertEqual(controller.target_language(), "fa")
        self.assertEqual(controller.sync_correction("subtitles"), -0.5)
        self.assertEqual(controller.sync_delay("subtitles"), -0.5)


if __name__ == "__main__":
    unittest.main()


class AudioMixHeadroomTests(unittest.TestCase):
    """The viewer's chosen original level must survive to the speakers.

    The dub used to carry a fixed 1.35 gain.  amix halves both inputs and the
    trailing volume=2.0 undoes that, so the dub alone reached 1.35x full scale:
    measured on a Dreambox One, 40% of output samples clipped with programme-
    loud audio, heard as the dub crackling.  It also put the dub permanently
    above the original, so the original-volume setting felt dead no matter what
    the viewer picked before starting.
    """

    def _engine(self):
        import sys
        if SRC not in sys.path:
            sys.path.insert(0, SRC)
        module = load_file("e2dub_audio_engine.py", "audio_mix_headroom")
        return module.AudioEngine({"spawn": lambda *a, **k: None,
                                   "log": lambda message: None})

    def _context(self, **overrides):
        context = {
            "ffmpeg_path": "/usr/bin/ffmpeg",
            "is_oe_alliance": False,
            "audio_stream": "0:i:0x123",
            "original_volume": 90,
            "dub_udp_port": 19877,
            "translated_audio_pid": 0x110,
            "original_audio_pid": 0x111,
            "target_language": "fa",
            "local_service_id": 1,
            "local_tsid": 1,
            "local_onid": 1,
            "has_mix_limiter": True,
        }
        context.update(overrides)
        return context

    def _graph(self, **overrides):
        args = self._engine()._playback_args(self._context(**overrides))
        return args[args.index("-filter_complex") + 1]

    def test_dub_is_not_amplified_past_full_scale(self):
        for is_oe in (True, False):
            graph = self._graph(is_oe_alliance=is_oe)
            self.assertIn("volume=1.00[dub]", graph)
            self.assertNotIn("volume=1.35", graph)

    def test_chosen_original_level_reaches_the_graph(self):
        for volume, expected in ((0, "volume=0.00"), (50, "volume=0.50"),
                                 (90, "volume=0.90"), (100, "volume=1.00")):
            graph = self._graph(original_volume=volume)
            self.assertIn("%s[original]" % expected, graph)

    def test_original_can_reach_the_dub_level_at_full_setting(self):
        """At 100% neither side is favoured, so the setting spans the range."""
        graph = self._graph(original_volume=100)
        self.assertIn("volume=1.00[original]", graph)
        self.assertIn("volume=1.00[dub]", graph)

    def test_limiter_protects_the_sum_when_ffmpeg_has_it(self):
        graph = self._graph(has_mix_limiter=True)
        self.assertIn("alimiter=limit=0.95", graph)
        # The limiter is a safety net after the mix, never before it.
        self.assertGreater(graph.index("alimiter"), graph.index("amix"))

    def test_old_ffmpeg_without_alimiter_still_builds_a_valid_graph(self):
        graph = self._graph(has_mix_limiter=False)
        self.assertNotIn("alimiter", graph)
        self.assertIn("[mixed]", graph)
        self.assertIn("volume=1.00[dub]", graph)

    def test_missing_capability_key_defaults_to_no_limiter(self):
        context = self._context()
        del context["has_mix_limiter"]
        args = self._engine()._playback_args(context)
        graph = args[args.index("-filter_complex") + 1]
        self.assertNotIn("alimiter", graph)
