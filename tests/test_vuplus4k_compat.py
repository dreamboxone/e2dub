import io
import os
import tarfile
import unittest
from unittest import mock

from test_plugin_smoke import FakeRef, FakeSession, load_plugin


ROOT = os.path.dirname(os.path.dirname(__file__))


class VuPlus4KCompatibilityTests(unittest.TestCase):
    def load_vu_plugin(self):
        plugin = load_plugin()
        plugin.PLATFORM_PROFILE = plugin.UNIVERSAL_OE_ALLIANCE_PROFILE
        return plugin

    def test_supported_vuplus_4k_models_and_non_4k_rejection(self):
        plugin = self.load_vu_plugin()

        class BoxInfo(object):
            model = "vuduo4kse"

            @classmethod
            def getItem(cls, key):
                return cls.model if key == "machinebuild" else "vuplus"

        plugin.BoxInfo = BoxInfo
        for model in plugin.VUPLUS_4K_MACHINES:
            BoxInfo.model = model
            self.assertTrue(plugin.is_supported_receiver(), model)
        BoxInfo.model = "vuduo2"
        self.assertFalse(plugin.is_supported_receiver())

    def test_model_aliases_cover_older_oe_alliance_boxinfo(self):
        plugin = self.load_vu_plugin()

        class BoxInfo(object):
            @staticmethod
            def getItem(key):
                return "uno4kse" if key == "model" else None

        plugin.BoxInfo = BoxInfo
        self.assertTrue(plugin.is_supported_receiver())

    def test_oe_alliance_selects_python3_worker(self):
        plugin = self.load_vu_plugin()
        self.assertEqual(plugin.api_key_file(), "/home/root/apikey.txt")
        exists = lambda path: path in ("/usr/bin/python3", "/usr/bin/python")
        with mock.patch.object(plugin.os.path, "exists", side_effect=exists), \
                mock.patch.object(plugin.os, "access", return_value=True):
            self.assertEqual(plugin.python_worker_executable(), "/usr/bin/python3")

    def test_oe_alliance_never_calls_stub_stream_buffer_methods(self):
        plugin = self.load_vu_plugin()
        plugin.config.plugins.e2dub.outputMode.value = "audio"
        session = FakeSession()
        session.nav.ref = FakeRef(
            "1:0:1:1:1:1:0:0:0:0:http://127.0.0.1:19876/e2dub.ts"
        )

        class StubStreamedService(object):
            def setBufferSize(self, size):
                raise AssertionError("OE-Alliance stub must not be called")

            def getBufferCharge(self):
                raise AssertionError("OE-Alliance stub must not be called")

        session.nav.service.stream_source = StubStreamedService()
        controller = plugin.E2DubController(session)
        controller.active = True
        controller._log = lambda message: None

        self.assertTrue(controller._configure_stream_buffer())
        self.assertTrue(controller._stream_buffer_configured)
        self.assertEqual(
            controller._stream_buffer_charge, "oe-alliance-direct-http"
        )

    def test_timeshift_state_does_not_create_dreamos_attribute(self):
        plugin = self.load_vu_plugin()
        controller = plugin.E2DubController(FakeSession())

        class InfoBar(object):
            pass

        class Timeshift(object):
            def isTimeshiftEnabled(self):
                return True

        infobar = InfoBar()
        self.assertTrue(controller._timeshift_is_enabled(infobar, Timeshift()))
        controller._set_legacy_timeshift_flag(infobar, True)
        self.assertFalse(hasattr(infobar, "timeshift_enabled"))

    def test_vu_maintainer_scripts_have_no_dreamboxctl_dependency(self):
        for name in ("postinst", "prerm", "postrm"):
            path = os.path.join(ROOT, "oealliance", name)
            with open(path, "r", encoding="utf-8") as handle:
                source = handle.read()
            self.assertNotIn("dreamboxctl", source)
        with open(os.path.join(ROOT, "oealliance", "postinst"),
                  "r", encoding="utf-8") as handle:
            postinst = handle.read()
        self.assertIn("systemctl restart enigma2.service", postinst)
        self.assertIn("/etc/init.d/enigma2 restart", postinst)
        self.assertIn("init 4", postinst)

    def test_common_built_ipk_has_valid_members_and_python3_workers(self):
        path = os.path.join(
            ROOT, "dist",
            "enigma2-plugin-extensions-e2dub_5.9.17-r1_all.ipk",
        )
        with open(path, "rb") as handle:
            archive = handle.read()
        self.assertTrue(archive.startswith(b"!<arch>\n"))
        offset = 8
        members = {}
        while offset < len(archive):
            header = archive[offset:offset + 60]
            self.assertEqual(header[58:60], b"`\n")
            name = header[:16].decode("ascii").strip().rstrip("/")
            size = int(header[48:58].decode("ascii").strip())
            offset += 60
            members[name] = archive[offset:offset + size]
            offset += size + (size & 1)
        self.assertEqual(
            tuple(members),
            ("debian-binary", "control.tar.gz", "data.tar.gz"),
        )
        self.assertEqual(members["debian-binary"], b"2.0\n")

        with tarfile.open(fileobj=io.BytesIO(members["control.tar.gz"]),
                          mode="r:gz") as control_tar:
            control = control_tar.extractfile("./control").read()
            self.assertIn(b"Version: 5.9.17-r1", control)
            self.assertIn(b"Architecture: all", control)
            self.assertNotIn(b"arm64", control.lower())
            for script in ("./postinst", "./prerm", "./postrm"):
                self.assertEqual(control_tar.getmember(script).mode, 0o755)

        prefix = "./usr/lib/enigma2/python/Plugins/Extensions/E2Dub/"
        with tarfile.open(fileobj=io.BytesIO(members["data.tar.gz"]),
                          mode="r:gz") as data_tar:
            names = data_tar.getnames()
            profile = data_tar.extractfile(
                prefix + "platform_profile.py"
            ).read()
            self.assertIn(b'PLATFORM_PROFILE = "oealliance-universal"', profile)
            for name in ("e2dub_audio_helper.py", "e2dub_subtitle_helper.py", "e2dub_relay.py", "e2dub_http.py"):
                member = data_tar.getmember(prefix + name)
                source = data_tar.extractfile(member).read()
                self.assertEqual(member.mode, 0o755)
                self.assertTrue(source.startswith(b"#!/usr/bin/python3\n"))
            self.assertIn(
                "./usr/share/doc/enigma2-plugin-extensions-e2dub/README.me",
                names,
            )

    def test_vu_key_lifecycle_uses_home_root_and_migrates_old_build(self):
        with open(os.path.join(ROOT, "oealliance", "postinst"),
                  "r", encoding="utf-8") as handle:
            postinst = handle.read()
        with open(os.path.join(ROOT, "oealliance", "postrm"),
                  "r", encoding="utf-8") as handle:
            postrm = handle.read()
        self.assertIn("KEY_FILE=/home/root/apikey.txt", postinst)
        self.assertIn("PREVIOUS_KEY_FILE=/root/apikey.txt", postinst)
        self.assertIn('mv "$PREVIOUS_KEY_FILE" "$KEY_FILE"', postinst)
        self.assertIn('if [ ! -e "$KEY_FILE" ]', postinst)
        self.assertIn('chmod 600 "$KEY_FILE"', postinst)
        self.assertNotIn("rm -f /home/root/apikey.txt", postrm)

    def test_vu_pipeline_uses_enabled_matroska_instead_of_missing_s16le_muxer(self):
        plugin = self.load_vu_plugin()
        with open(plugin.__file__, "r", encoding="utf-8") as handle:
            source = handle.read()
        plugin_dir = os.path.dirname(plugin.__file__)
        with open(os.path.join(plugin_dir, "e2dub_engine_common.py"), "r", encoding="utf-8") as handle:
            capture_source = handle.read()
        with open(os.path.join(plugin_dir, "e2dub_audio_engine.py"), "r", encoding="utf-8") as handle:
            audio_engine = handle.read()
        self.assertIn('"-f", "matroska", "pipe:1"', capture_source)
        self.assertIn('helper_args.append("--matroska-pcm")', audio_engine)
        self.assertIn("if is_oe_alliance_profile():", source)
        self.assertIn("MAX_BACKGROUND_RETRIES = 3", source)
        self.assertIn("Automatic recovery limit reached", source)
        self.assertIn('reference_data.encode("utf-8")', source)
        self.assertIn("close_fds=False", source)

    def test_openatv_without_pcm_selects_aac_gstreamer_fallback(self):
        plugin = self.load_vu_plugin()
        plugin.AUDIO_CAPTURE_BACKEND_CACHE[0] = None

        def listing(option):
            if option == "-encoders":
                return 0, {"aac", "ac3"}, ""
            return 0, {"adts", "matroska", "mpegts"}, ""

        def executable(candidates):
            return ("/usr/bin/gst-launch-1.0"
                    if "gst-launch-1.0" in candidates[-1]
                    else "/usr/bin/gst-inspect-1.0")

        with mock.patch.object(plugin, "_ffmpeg_listing", side_effect=listing), \
                mock.patch.object(plugin, "_find_executable", side_effect=executable), \
                mock.patch.object(plugin, "_gst_element_available", return_value=True):
            backend = plugin.oe_audio_capture_backend(force_refresh=True)

        self.assertEqual(backend["mode"], "ffmpeg-aac-gstreamer-pcm")
        self.assertEqual(backend["gst_decoder"], "avdec_aac")
        self.assertIn("AAC/ADTS", backend["detail"])

    def test_missing_audio_capability_is_rejected_before_retry_loop(self):
        plugin = self.load_vu_plugin()
        controller = plugin.E2DubController(FakeSession())
        errors = []
        controller._error = errors.append
        controller._request_pipeline_start = lambda ref: (_ for _ in ()).throw(
            AssertionError("pipeline must not start when capabilities are missing")
        )

        with mock.patch.object(plugin, "installation_integrity",
                               return_value=(True, "ok", "test")), \
                mock.patch.object(plugin, "is_supported_receiver", return_value=True), \
                mock.patch.object(plugin, "python_worker_executable",
                                  return_value="/usr/bin/python3"), \
                mock.patch.object(plugin.os.path, "exists", return_value=True), \
                mock.patch.object(plugin.os, "access", return_value=True), \
                mock.patch.object(plugin, "oe_audio_capture_backend", return_value={
                    "mode": "unsupported",
                    "detail": "pcm_s16le encoder missing; no AAC bridge",
                }):
            self.assertFalse(controller.start())

        self.assertFalse(controller.enabled)
        self.assertEqual(controller._startup_retry_count, 0)
        self.assertTrue(errors)
        self.assertIn("cannot capture channel audio", errors[0])

    def test_openatv_fallback_keeps_active_pid_and_feeds_raw_pcm_to_helper(self):
        plugin = self.load_vu_plugin()
        session = FakeSession()
        controller = plugin.E2DubController(session)
        controller._audio_capture_backend = {
            "mode": "ffmpeg-aac-gstreamer-pcm",
            "detail": "OpenATV fallback test",
            "gst_launch": "/usr/bin/gst-launch-1.0",
            "gst_decoder": "avdec_aac",
        }
        spawned = []

        class Process(object):
            def __init__(self, with_stdout=False):
                self.pid = 9500 + len(spawned)
                self.stdout = io.BytesIO() if with_stdout else None

            def poll(self):
                return None

        def spawn(args, stdin=None, stdout=None, latency_sensitive=False):
            process = Process(stdout == plugin.subprocess.PIPE)
            spawned.append((args, process, stdin))
            return process

        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            plugin.STATE_FILE = os.path.join(directory, "state")
            plugin.RELAY_STATE_FILE = os.path.join(directory, "relay")
            plugin.HTTP_STATE_FILE = os.path.join(directory, "http")
            plugin.ORIGINAL_REF_FILE = os.path.join(directory, "original")
            controller._cleanup_processes = lambda: None
            controller._open_log = lambda: None
            controller._log = lambda message: None
            controller._error = lambda message: None
            controller._current_audio_pid = lambda: 0x12F
            controller._spawn = spawn
            self.assertTrue(controller._start_pipeline(FakeRef()))

        capture = spawned[0][0]
        bridge = spawned[1][0]
        helper = spawned[2][0]
        self.assertEqual(capture[capture.index("-map") + 1], "0:i:0x12F")
        self.assertEqual(capture[capture.index("-c:a") + 1], "aac")
        self.assertEqual(capture[capture.index("-f") + 1], "mpegts")
        self.assertIn("adts", capture)
        self.assertNotIn("pcm_s16le", capture)
        self.assertEqual(bridge[0], "/usr/bin/gst-launch-1.0")
        self.assertIn("aacparse", bridge)
        self.assertIn("avdec_aac", bridge)
        self.assertIn(
            "audio/x-raw,format=S16LE,rate=16000,channels=1,layout=interleaved",
            bridge,
        )
        self.assertNotIn("--matroska-pcm", helper)
        self.assertIs(controller.capture_decode_process, spawned[1][1])

    def test_vu_timestamp_path_allows_mpegts_discontinuity_correction(self):
        plugin = self.load_vu_plugin()
        plugin.config.plugins.e2dub.outputMode.value = "audio"
        session = FakeSession()
        controller = plugin.E2DubController(session)
        spawned = []

        class Process(object):
            def __init__(self, with_stdout=False):
                self.pid = 9000 + len(spawned)
                self.stdout = io.BytesIO() if with_stdout else None

            def poll(self):
                return None

        def spawn(args, stdin=None, stdout=None, latency_sensitive=False):
            process = Process(stdout == plugin.subprocess.PIPE)
            spawned.append((args, process))
            return process

        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            plugin.STATE_FILE = os.path.join(directory, "state")
            plugin.RELAY_STATE_FILE = os.path.join(directory, "relay")
            plugin.HTTP_STATE_FILE = os.path.join(directory, "http")
            plugin.ORIGINAL_REF_FILE = os.path.join(directory, "original")
            controller._cleanup_processes = lambda: None
            controller._open_log = lambda: None
            controller._log = lambda message: None
            controller._error = lambda message: None
            controller._current_audio_pid = lambda: 0x2FA
            controller._spawn = spawn
            self.assertTrue(controller._start_pipeline(FakeRef()))

        playback = spawned[3][0]
        self.assertIn("+genpts+discardcorrupt", playback)
        self.assertIn("-dts_delta_threshold", playback)
        self.assertEqual(
            playback[playback.index("-mpegts_copyts") + 1], "0"
        )
        self.assertEqual(
            playback[playback.index("-avoid_negative_ts") + 1], "make_zero"
        )
        self.assertIn("-fps_mode", playback)
        self.assertNotIn("-copyts", playback)
        self.assertNotIn("-vsync", playback)


if __name__ == "__main__":
    unittest.main()
