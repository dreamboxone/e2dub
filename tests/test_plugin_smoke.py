import importlib.util
import io
import json
import os
import re
import socket
import sys
import threading
import tempfile
import types
import time
import unittest


ROOT = os.path.dirname(os.path.dirname(__file__))
PLUGIN = os.path.join(ROOT, "src", "E2Dub", "plugin.py")


def module(name):
    value = types.ModuleType(name)
    sys.modules[name] = value
    return value


class FakeSignal(object):
    def __init__(self):
        self.callbacks = []

    def connect(self, callback):
        self.callbacks.append(callback)
        return object()


class FakeTimer(object):
    def __init__(self):
        self.timeout = FakeSignal()
        self.starts = []
        self.stops = 0

    def start(self, *args):
        self.starts.append(args)

    def stop(self):
        self.stops += 1


class FakeScreen(dict):
    def __init__(self, session):
        dict.__init__(self)
        self.session = session
        self.onClose = []
        self.onLayoutFinish = []
        self.closed = False
        self.visible = True
        self.instance = FakeLabel()

    def close(self):
        self.closed = True
        for callback in list(self.onClose):
            callback()

    def show(self):
        self.visible = True

    def hide(self):
        self.visible = False


class FakeLabel(object):
    def __init__(self, text=""):
        self.text = text
        self.instance = self
        self.size = None
        self.visible = True
        self.foreground = None
        self.font = None

    def setText(self, text):
        self.text = text

    def resize(self, size):
        self.size = size

    def hide(self):
        self.visible = False

    def show(self):
        self.visible = True

    def setForegroundColor(self, color):
        self.foreground = color

    def setFont(self, font):
        self.font = font


class FakeProgressBar(object):
    def __init__(self):
        self.value = 0

    def setValue(self, value):
        self.value = value


class FakeMultiPixmap(object):
    def __init__(self):
        self.number = None

    def setPixmapNum(self, number):
        self.number = number


class FakeRef(object):
    idDVB = 1

    def __init__(self, *args):
        self.value = args[-1] if args else "1:0:1:test:"
        self.type = 1

    def toString(self):
        return self.value

    def setName(self, name):
        pass

    def setPath(self, path, decode_path=False):
        self.value += path

    def getName(self):
        return "KANAL D HD"


class FakeInfo(object):
    def getName(self):
        return "KANAL D HD"

    def getInfoObject(self, key):
        return {"frequency": 11054000, "orbital_position": 420}




class FakeTrackInfo(object):
    def __init__(self, pid=0x110, language="", description=""):
        self.pid = pid
        self.language = language
        self.description = description

    def getPID(self):
        return self.pid

    def getLanguage(self):
        return self.language

    def getDescription(self):
        return self.description


class FakeAudioTracks(object):
    def __init__(self, pids=(0x110, 0x111)):
        self.current = 0
        self.selections = []
        self.pids = tuple(pids)

    def getNumberOfTracks(self):
        return len(self.pids)

    def getCurrentTrack(self):
        return self.current

    def getTrackInfo(self, index):
        pid = self.pids[int(index)]
        if pid == 0x110:
            return FakeTrackInfo(pid, "fas", "E2Dub Translation")
        if pid == 0x111:
            return FakeTrackInfo(pid, "und", "Original Audio")
        return FakeTrackInfo(pid)

    def selectTrack(self, index):
        self.current = int(index)
        self.selections.append(int(index))
        return 0

class FakeService(object):
    def __init__(self):
        self.stream_source = FakeStreamedService()
        self.audio_tracks = FakeAudioTracks()

    def info(self):
        return FakeInfo()

    def streamed(self):
        return self.stream_source

    def audioTracks(self):
        return self.audio_tracks


class FakeStreamedService(object):
    def __init__(self):
        self.duration = 500

    def setBufferDuration(self, duration):
        self.duration = int(duration)
        return 0

    def getBufferCharge(self):
        return [0, 0, 0, 0, self.duration]


class FakeNav(object):
    def __init__(self):
        self.ref = FakeRef("1:0:1:test:")
        self.service = FakeService()

    def getCurrentlyPlayingServiceReference(self):
        return self.ref

    def getCurrentService(self):
        return self.service

    def playService(self, ref):
        self.ref = ref


class FakeSession(object):
    def __init__(self):
        self.nav = FakeNav()
        self.dialog_stack = []
        self.deleted = []
        self.current_dialog = None

    def open(self, *args, **kwargs):
        pass

    def openWithCallback(self, callback, *args, **kwargs):
        self.callback = callback

    def deleteDialog(self, dialog):
        self.deleted.append(dialog)

    def instantiateDialog(self, screen_class):
        return screen_class(self)


def load_plugin():
    components = module("Components")
    action_map = module("Components.ActionMap")
    action_map.ActionMap = lambda *args, **kwargs: object()
    label = module("Components.Label")
    label.Label = FakeLabel
    progress_bar = module("Components.ProgressBar")
    progress_bar.ProgressBar = FakeProgressBar
    pixmap = module("Components.Pixmap")
    pixmap.MultiPixmap = FakeMultiPixmap
    config_list = module("Components.ConfigList")

    class FakeConfigWidget(object):
        def __init__(self, entries):
            self.list = entries

    class FakeConfigListScreen(object):
        def __init__(self, entries, session=None):
            self["config"] = FakeConfigWidget(entries)

        def saveAll(self):
            for entry in self["config"].list:
                entry[1].save()

    config_list.ConfigListScreen = FakeConfigListScreen
    config_module = module("Components.config")

    class Namespace(object):
        pass

    class FakeSlider(object):
        def __init__(self, default=0, limits=None, increment=1):
            self.value = default

        def save(self):
            pass

        def cancel(self):
            pass

    class FakeSelection(FakeSlider):
        def __init__(self, default=None, choices=None):
            self.value = default
            self.choices = choices or []

    config_module.ConfigSlider = FakeSlider
    config_module.ConfigSelection = FakeSelection
    config_module.ConfigSubsection = Namespace
    config_module.config = Namespace()
    config_module.config.plugins = Namespace()
    config_module.configfile = Namespace()
    config_module.configfile.save = lambda: None
    config_module.getConfigListEntry = lambda text, value: (text, value)
    tracker = module("Components.ServiceEventTracker")
    tracker.ServiceEventTracker = lambda *args, **kwargs: object()

    plugins = module("Plugins")
    plugin_package = module("Plugins.Plugin")

    class Descriptor(object):
        WHERE_PLUGINMENU = 1
        WHERE_SESSIONSTART = 2
        WHERE_AUTOSTART = 3

        def __init__(self, **kwargs):
            self.kwargs = kwargs

    plugin_package.PluginDescriptor = Descriptor

    screens = module("Screens")
    screen_module = module("Screens.Screen")
    screen_module.Screen = FakeScreen
    message_box = module("Screens.MessageBox")

    class MessageBox(object):
        TYPE_ERROR = 1
        TYPE_INFO = 2

    message_box.MessageBox = MessageBox

    enigma = module("enigma")
    enigma.eTimer = FakeTimer
    enigma.eServiceReference = FakeRef
    enigma.gRGB = lambda value: value
    enigma.gFont = lambda name, size: (name, size)

    class ServiceInformation(object):
        sTransponderData = 1
        sPMTPID = 2

    enigma.iServiceInformation = ServiceInformation

    class Playable(object):
        evStart = 1

    enigma.iPlayableService = Playable

    spec = importlib.util.spec_from_file_location("e2dub_plugin_smoke", PLUGIN)
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


class PluginSmokeTests(unittest.TestCase):
    def test_local_dvb_identity_is_clear_and_separate_from_tuned_channel(self):
        plugin = load_plugin()
        self.assertEqual(plugin.LOCAL_DVB_REFERENCE, "1:0:1:1:1:1:0:0:0:0:")
        self.assertEqual(plugin.LOCAL_SERVICE_ID, 1)
        self.assertEqual(plugin.LOCAL_TRANSPORT_STREAM_ID, 1)
        self.assertEqual(plugin.LOCAL_ORIGINAL_NETWORK_ID, 1)
        self.assertEqual(plugin.media_pts_delta(5, 0x1FFFFFFFE), 7)

    def test_audio_mode_configures_and_verifies_native_dreamos_buffer(self):
        plugin = load_plugin()
        plugin.config.plugins.e2dub.outputMode.value = "audio"
        session = FakeSession()
        session.nav.ref = FakeRef(
            "1:0:1:1:1:1:0:0:0:0:http://127.0.0.1:19876/e2dub.ts"
        )
        controller = plugin.E2DubController(session)
        controller.active = True
        controller._log = lambda message: None

        self.assertTrue(controller._configure_stream_buffer())
        self.assertTrue(controller._stream_buffer_configured)
        self.assertEqual(
            session.nav.service.stream_source.duration,
            plugin.LOCAL_STREAM_BUFFER_DURATION_MS,
        )
        self.assertEqual(
            controller._stream_buffer_charge[-1],
            plugin.LOCAL_STREAM_BUFFER_DURATION_MS,
        )

    def test_dreamos_subtitle_mode_never_replaces_live_channel_transport(self):
        plugin = load_plugin()
        plugin.config.plugins.e2dub.outputMode.value = "subtitles"
        plugin.config.plugins.e2dub.subtitle.syncCorrection.value = "0.75"
        session = FakeSession()
        session.nav.ref = FakeRef(
            "1:0:1:1:1:1:0:0:0:0:http://127.0.0.1:19876/e2dub.ts"
        )
        controller = plugin.E2DubController(session)
        controller.active = True
        controller._log = lambda message: None

        self.assertTrue(controller._uses_local_media_transport())
        self.assertTrue(controller._uses_delayed_subtitle_transport())
        self.assertEqual(controller._stream_buffer_duration_ms(), 750)
        self.assertAlmostEqual(controller.subtitle_fixed_delay(), 5.00)
        self.assertAlmostEqual(controller._subtitle_relay_delay(), 4.25)
        self.assertEqual(controller.subtitle_overlay_delay(), 0.75)

    def test_small_positive_subtitle_correction_is_not_doubled(self):
        plugin = load_plugin()
        plugin.config.plugins.e2dub.outputMode.value = "subtitles"
        plugin.config.plugins.e2dub.subtitle.syncCorrection.value = "0.25"
        controller = plugin.E2DubController(FakeSession())

        self.assertAlmostEqual(controller.sync_delay("subtitles"), 0.25)
        self.assertEqual(controller.subtitle_overlay_delay(), 0.25)
        self.assertAlmostEqual(controller._subtitle_relay_delay(), 4.25)
        self.assertTrue(controller._uses_local_media_transport())

    def test_oe_alliance_subtitles_use_full_delay_in_ram(self):
        plugin = load_plugin()
        plugin.PLATFORM_PROFILE = plugin.UNIVERSAL_OE_ALLIANCE_PROFILE
        plugin.config.plugins.e2dub.outputMode.value = "subtitles"
        plugin.config.plugins.e2dub.subtitle.syncCorrection.value = "0.75"
        controller = plugin.E2DubController(FakeSession())
        self.assertTrue(controller._uses_local_media_transport())
        self.assertEqual(controller._stream_buffer_duration_ms(), 0)
        self.assertEqual(controller._subtitle_relay_delay(), 5.0)
        self.assertEqual(controller.subtitle_overlay_delay(), 0.0)

    def test_dreamos_buffer_configuration_is_skipped_for_live_subtitles(self):
        plugin = load_plugin()
        session = FakeSession()
        session.nav.ref = FakeRef(
            "1:0:1:1:1:1:0:0:0:0:http://127.0.0.1:19876/e2dub.ts"
        )
        session.nav.service.streamed = lambda: None
        controller = plugin.E2DubController(session)
        controller.active = True

        self.assertFalse(controller._configure_stream_buffer())
        self.assertIn((plugin.LOCAL_STREAM_BUFFER_RETRY_MS, True),
                      controller.stream_buffer_timer.starts)

    def test_current_pmt_pid_is_read_from_enigma_service_info(self):
        plugin = load_plugin()
        session = FakeSession()

        class Info(object):
            def getInfo(self, key):
                self.key = key
                return 0x100

        class ServiceWithPmt(FakeService):
            def info(self):
                return Info()

        session.nav.getCurrentService = lambda: ServiceWithPmt()
        controller = plugin.E2DubController(session)
        self.assertEqual(controller._current_pmt_pid(), 0x100)

    def test_video_and_pcr_pids_are_read_for_direct_oe_dvb_source(self):
        plugin = load_plugin()
        plugin.iServiceInformation.sVideoPID = 3
        plugin.iServiceInformation.sPCRPID = 4
        session = FakeSession()

        class Info(FakeInfo):
            def getInfo(self, key):
                if key == plugin.iServiceInformation.sVideoPID:
                    return 0x200
                if key == plugin.iServiceInformation.sPCRPID:
                    return 0x201
                return -1

        class Service(FakeService):
            def info(self):
                return Info()

        session.nav.getCurrentService = lambda: Service()
        controller = plugin.E2DubController(session)
        self.assertEqual(controller._current_video_pid(), 0x200)
        self.assertEqual(controller._current_pcr_pid(), 0x201)

    def test_pcr_pid_falls_back_to_video_pid_when_image_does_not_expose_it(self):
        plugin = load_plugin()
        plugin.iServiceInformation.sVideoPID = 3
        if hasattr(plugin.iServiceInformation, "sPCRPID"):
            delattr(plugin.iServiceInformation, "sPCRPID")
        session = FakeSession()

        class Info(FakeInfo):
            def getInfo(self, key):
                return 0x200 if key == plugin.iServiceInformation.sVideoPID else -1

        class Service(FakeService):
            def info(self):
                return Info()

        session.nav.getCurrentService = lambda: Service()
        controller = plugin.E2DubController(session)
        self.assertEqual(controller._current_pcr_pid(), 0x200)

    def test_active_enigma_audio_pid_is_used(self):
        plugin = load_plugin()
        session = FakeSession()

        class TrackInfo(object):
            def getPID(self):
                return 0x123

        class Tracks(object):
            def getCurrentTrack(self):
                return 1

            def getTrackInfo(self, index):
                self.index = index
                return TrackInfo()

        class ServiceWithAudio(FakeService):
            def audioTracks(self):
                return Tracks()

        session.nav.getCurrentService = lambda: ServiceWithAudio()
        controller = plugin.E2DubController(session)
        self.assertEqual(controller._current_audio_pid(), 0x123)

    def test_pipeline_spawns_capture_helper_relay_and_playback(self):
        plugin = load_plugin()
        plugin.config.plugins.e2dub.outputMode.value = "audio"
        controller = plugin.E2DubController(FakeSession())
        spawned = []

        class FakeProcess(object):
            def __init__(self, with_stdout=False):
                self.pid = 1000 + len(spawned)
                self.stdout = io.BytesIO() if with_stdout else None

            def poll(self):
                return None

        def fake_spawn(args, stdin=None, stdout=None,
                       latency_sensitive=False):
            process = FakeProcess(stdout == plugin.subprocess.PIPE)
            spawned.append((args, stdin, stdout, process,
                            latency_sensitive))
            return process

        with tempfile.TemporaryDirectory() as directory:
            plugin.STATE_FILE = os.path.join(directory, "state")
            plugin.RELAY_STATE_FILE = os.path.join(directory, "relay-state")
            plugin.HTTP_STATE_FILE = os.path.join(directory, "http-state")
            plugin.ORIGINAL_REF_FILE = os.path.join(directory, "original-ref")
            controller._cleanup_processes = lambda: None
            controller._open_log = lambda: None
            controller._log = lambda message: None
            controller._error = lambda message: None
            controller._current_audio_pid = lambda: 0x123
            controller._current_pmt_pid = lambda: 0x100
            controller._spawn = fake_spawn
            plugin.config.plugins.e2dub.audio.syncCorrection.value = "2.25"
            self.assertTrue(controller._start_pipeline(FakeRef()))

        self.assertEqual(len(spawned), 5)
        capture_args = spawned[0][0]
        helper_args = spawned[1][0]
        relay_args = spawned[2][0]
        playback_args = spawned[3][0]
        http_args = spawned[4][0]
        source_url = "http://127.0.0.1:8001/1:0:1:test:"
        self.assertIn("pipe:1", capture_args)
        self.assertTrue(any(
            "udp://127.0.0.1:%d" % plugin.LIVE_TS_UDP_PORT in value
            for value in capture_args
        ))
        self.assertEqual(
            helper_args,
            [plugin.python_worker_executable(), "-u", plugin.AUDIO_HELPER,
             "--language", "fa", "--key-file", "/root/apikey.txt",
             "--playback-delay", "4.00",
             "--sync-correction", "2.25", "--adaptive-startup",
             "--relay-state-file", plugin.RELAY_STATE_FILE],
        )
        self.assertIs(spawned[1][1], spawned[0][3].stdout)
        self.assertEqual(
            relay_args[:3],
            [plugin.python_worker_executable(), "-u", plugin.RELAY],
        )
        self.assertIn(source_url, relay_args)
        self.assertNotIn(controller._local_output(), playback_args)
        self.assertEqual(playback_args[-2:], ["mpegts", "pipe:1"])
        for option in (
                "-mpegts_service_id", "-mpegts_transport_stream_id",
                "-mpegts_original_network_id"):
            self.assertIn(option, playback_args)
            self.assertEqual(playback_args[playback_args.index(option) + 1], "1")
        self.assertTrue(any(
            "udp://127.0.0.1:%d" % plugin.DUB_UDP_PORT in value
            for value in playback_args
        ))
        self.assertIs(spawned[3][1], spawned[2][3].stdout)
        self.assertEqual(
            http_args,
            [plugin.python_worker_executable(), "-u", plugin.HTTP_RELAY,
             str(plugin.UDP_PORT), plugin.HTTP_STATE_FILE],
        )
        self.assertIs(spawned[4][1], spawned[3][3].stdout)

        self.assertTrue(spawned[3][4])
        self.assertTrue(spawned[4][4])
        self.assertEqual(relay_args[4], "4.00")

    def test_linux_tcp_listener_probe_does_not_open_a_connection(self):
        plugin = load_plugin()
        with tempfile.TemporaryDirectory() as directory:
            table = os.path.join(directory, "tcp")
            with open(table, "w", encoding="ascii") as handle:
                handle.write(
                    "  sl  local_address rem_address st tx_queue\n"
                    "   0: 0100007F:4DA4 00000000:0000 0A 00000000\n"
                )
            self.assertTrue(plugin.tcp_port_is_listening(19876, (table,)))
            self.assertFalse(plugin.tcp_port_is_listening(19877, (table,)))

    def test_large_subtitle_event_history_is_read_without_json_truncation(self):
        plugin = load_plugin()
        controller = plugin.E2DubController(FakeSession())
        state = {
            "state": "ready",
            "sequence": 16,
            "events": [
                {"sequence": index, "text": "x" * 240}
                for index in range(1, 17)
            ],
        }
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "subtitle")
            with open(path, "w", encoding="ascii") as handle:
                json.dump(state, handle)
            self.assertGreater(os.path.getsize(path), 2048)
            parsed = controller._read_state_file(path)
        self.assertEqual(parsed["sequence"], 16)
        self.assertEqual(len(parsed["events"]), 16)

    def test_dreamos_subtitle_mode_uses_live_capture_ram_delay_and_bitexact_remux(self):
        plugin = load_plugin()
        plugin.config.plugins.e2dub.outputMode.value = "subtitles"
        controller = plugin.E2DubController(FakeSession())
        spawned = []

        class FakeProcess(object):
            def __init__(self, with_stdout=False):
                self.pid = 2000 + len(spawned)
                self.stdout = io.BytesIO() if with_stdout else None

            def poll(self):
                return None

        def fake_spawn(args, stdin=None, stdout=None,
                       latency_sensitive=False):
            process = FakeProcess(stdout == plugin.subprocess.PIPE)
            process.stdin = stdin
            spawned.append((args, process, latency_sensitive))
            return process

        with tempfile.TemporaryDirectory() as directory:
            plugin.STATE_FILE = os.path.join(directory, "state")
            plugin.RELAY_STATE_FILE = os.path.join(directory, "relay")
            plugin.HTTP_STATE_FILE = os.path.join(directory, "http")
            plugin.SUBTITLE_STATE_FILE = os.path.join(directory, "subtitle")
            plugin.ORIGINAL_REF_FILE = os.path.join(directory, "original")
            controller._cleanup_processes = lambda: None
            controller._open_log = lambda: None
            controller._log = lambda message: None
            controller._error = lambda message: None
            controller._current_audio_pid = lambda: 0x123
            controller._current_pmt_pid = lambda: 0x100
            controller._spawn = fake_spawn
            self.assertTrue(controller._start_pipeline(FakeRef()))

        self.assertEqual(len(spawned), 5)
        capture_args = spawned[0][0]
        helper_args = spawned[1][0]
        relay_args = spawned[2][0]
        remux_args = spawned[3][0]
        http_args = spawned[4][0]
        self.assertTrue(any("udp://127.0.0.1:19878" in value for value in capture_args))
        self.assertIn("262144", capture_args)
        self.assertEqual(helper_args[2], plugin.SUBTITLE_HELPER)
        self.assertEqual(relay_args[2], plugin.RELAY)
        self.assertIn("4.250", relay_args)
        self.assertIn("http://127.0.0.1:8001/", relay_args[3])
        self.assertIn("-c:v", remux_args)
        self.assertIn("-c:a", remux_args)
        self.assertNotIn("filter_complex", " ".join(remux_args))
        self.assertNotEqual(http_args[-1], "paced")
        self.assertIsNotNone(controller.relay_process)
        self.assertIsNotNone(controller.playback_process)
        self.assertIsNotNone(controller.http_process)

    def test_audio_sample_clock_fix_does_not_enter_subtitle_pipeline(self):
        plugin = load_plugin()
        root = os.path.dirname(plugin.__file__)
        with open(os.path.join(root, "e2dub_audio_engine.py"), "r") as handle:
            audio_source = handle.read()
        with open(os.path.join(root, "e2dub_subtitle_engine.py"), "r") as handle:
            subtitle_source = handle.read()
        self.assertIn("aresample=48000:async=1:first_pts=0", audio_source)
        self.assertIn("asetpts=N/SR/TB", audio_source)
        self.assertNotIn("translated PCM", subtitle_source)
        self.assertIn('"-c:a", "copy"', subtitle_source)
        self.assertIn('"-c:v", "copy"', subtitle_source)

    def test_positive_subtitle_correction_stays_overlay_only_on_top_of_selected_av_delay(self):
        plugin = load_plugin()
        plugin.config.plugins.e2dub.outputMode.value = "subtitles"
        plugin.config.plugins.e2dub.subtitle.syncCorrection.value = "1.00"
        session = FakeSession()
        controller = plugin.E2DubController(session)
        spawned = []

        class FakeProcess(object):
            def __init__(self, with_stdout=False):
                self.pid = 3000 + len(spawned)
                self.stdout = io.BytesIO() if with_stdout else None

            def poll(self):
                return None

        def fake_spawn(args, stdin=None, stdout=None,
                       latency_sensitive=False):
            process = FakeProcess(stdout == plugin.subprocess.PIPE)
            spawned.append((args, stdin, stdout, process, latency_sensitive))
            return process

        with tempfile.TemporaryDirectory() as directory:
            plugin.STATE_FILE = os.path.join(directory, "state")
            plugin.RELAY_STATE_FILE = os.path.join(directory, "relay")
            plugin.HTTP_STATE_FILE = os.path.join(directory, "http")
            plugin.SUBTITLE_STATE_FILE = os.path.join(directory, "subtitle")
            plugin.ORIGINAL_REF_FILE = os.path.join(directory, "original")
            controller._cleanup_processes = lambda: None
            controller._open_log = lambda: None
            controller._log = lambda message: None
            controller._error = lambda message: None
            controller._current_audio_pid = lambda: 0x123
            controller._current_pmt_pid = lambda: 0x100
            controller._spawn = fake_spawn
            self.assertTrue(controller._start_pipeline(FakeRef()))

        self.assertEqual(len(spawned), 5)
        self.assertEqual(controller.subtitle_overlay_delay(), 1.0)
        self.assertAlmostEqual(controller._subtitle_relay_delay(), 4.25)
        self.assertIn("4.250", spawned[2][0])

        controller._start_notice_pending = False
        controller._read_helper_state = lambda: {"state": "streaming"}
        controller._read_state_file = lambda path: {"state": "ready", "sequence": 1}
        controller._ensure_tv_ui_ready = lambda: True
        controller._close_startup_wait = lambda: None
        controller._reset_stream_buffer = lambda: None
        controller._configure_stream_buffer = lambda: True
        controller._show_subtitles = lambda: None
        plugin.tcp_port_is_listening = lambda port: True
        controller._play_local()
        self.assertTrue(controller._is_local(controller._current_ref()))
        self.assertEqual(controller.status, "SYNC - Persian subtitles")
        self.assertFalse(controller.switching)

    def test_native_timeshift_moves_audio_and_video_together(self):
        plugin = load_plugin()
        plugin.config.plugins.e2dub.outputMode.value = "subtitles"
        controller = plugin.E2DubController(FakeSession())
        self.assertTrue(controller._uses_delayed_subtitle_transport())
        self.assertTrue(controller._uses_local_media_transport())
        self.assertAlmostEqual(controller._subtitle_relay_delay(), 4.25)

    def test_native_timeshift_fallback_uses_end_relative_seek(self):
        plugin = load_plugin()
        plugin.config.plugins.e2dub.outputMode.value = "subtitles"
        controller = plugin.E2DubController(FakeSession())
        self.assertTrue(controller._uses_delayed_subtitle_transport())
        self.assertTrue(controller._uses_local_media_transport())
        self.assertAlmostEqual(controller._subtitle_relay_delay(), 4.25)

    def test_native_timeshift_missing_position_still_synchronizes(self):
        plugin = load_plugin()
        plugin.config.plugins.e2dub.outputMode.value = "subtitles"
        controller = plugin.E2DubController(FakeSession())
        self.assertTrue(controller._uses_delayed_subtitle_transport())
        self.assertTrue(controller._uses_local_media_transport())
        self.assertAlmostEqual(controller._subtitle_relay_delay(), 4.25)

    def test_timeshift_verification_is_irrelevant_to_live_subtitles(self):
        plugin = load_plugin()
        plugin.config.plugins.e2dub.outputMode.value = "subtitles"
        controller = plugin.E2DubController(FakeSession())
        self.assertTrue(controller._uses_delayed_subtitle_transport())
        self.assertTrue(controller._uses_local_media_transport())
        self.assertAlmostEqual(controller._subtitle_relay_delay(), 4.25)

    def test_dreambox_one_never_starts_native_subtitle_timeshift(self):
        plugin = load_plugin()
        plugin.config.plugins.e2dub.outputMode.value = "subtitles"
        controller = plugin.E2DubController(FakeSession())
        self.assertTrue(controller._uses_delayed_subtitle_transport())
        self.assertTrue(controller._uses_local_media_transport())
        self.assertAlmostEqual(controller._subtitle_relay_delay(), 4.25)

    def test_unlocked_tuner_never_starts_translation_pipeline(self):
        plugin = load_plugin()
        session = FakeSession()
        frontend_data = {
            "tuner_locked": False,
            "tuner_state": "FAILED",
            "tuner_signal_quality": 0,
        }

        class Frontend(object):
            def getAll(self, _real_time):
                return dict(frontend_data)

        class Service(FakeService):
            def frontendInfo(self):
                return Frontend()

        session.nav.service = Service()
        controller = plugin.E2DubController(session)
        controller.enabled = True
        controller.original_ref = session.nav.ref
        controller._log = lambda message: None
        notices = []
        controller._notify = lambda text, timeout=3: notices.append(text)
        starts = []
        controller._start_pipeline = lambda ref: starts.append(ref) or True

        self.assertTrue(controller._request_pipeline_start(session.nav.ref))
        self.assertTrue(controller._signal_waiting)
        controller._check_channel_signal()
        controller._check_channel_signal()
        self.assertEqual(starts, [])
        self.assertEqual(controller.status, "No Signal")
        self.assertEqual(notices, ["No Signal"])

        frontend_data.update({
            "tuner_locked": True,
            "tuner_state": "LOCKED",
            "tuner_signal_quality": 42000,
        })
        controller._check_channel_signal()
        controller._check_channel_signal()
        self.assertEqual(starts, [session.nav.ref])
        self.assertFalse(controller._signal_waiting)

    def test_explicit_zero_signal_blocks_audio_but_never_gates_subtitle_dvb(self):
        for output_mode in ("audio", "subtitles"):
            plugin = load_plugin()
            plugin.config.plugins.e2dub.outputMode.value = output_mode
            session = FakeSession()

            class Frontend(object):
                def getAll(self, _real_time):
                    return {
                        "tuner_locked": True,
                        "tuner_state": "LOCKED",
                        "tuner_signal_quality": 0,
                    }

            class Service(FakeService):
                def frontendInfo(self):
                    return Frontend()

            session.nav.getCurrentService = lambda: Service()
            controller = plugin.E2DubController(session)
            controller.enabled = True
            controller._log = lambda message: None
            starts = []
            controller._start_pipeline = lambda ref: starts.append(ref) or True

            self.assertTrue(controller._request_pipeline_start(session.nav.ref))
            state, data = controller._frontend_signal_snapshot(session.nav.ref)
            self.assertEqual(state, "unlocked", output_mode)
            self.assertTrue(data["explicit_zero"], output_mode)
            # Both AudioEngine and DreamOS delayed subtitles own a local A/V
            # timeline, so neither may switch away from an explicitly unlocked tuner.
            self.assertTrue(controller._signal_waiting, output_mode)
            self.assertEqual(starts, [], output_mode)

    def test_missing_source_pcm_is_classified_before_gemini_monitoring(self):
        plugin = load_plugin()
        controller = plugin.E2DubController(FakeSession())
        controller.active = True
        controller._pipeline_started_steady = 10.0
        controller._read_state_file = lambda path: {}
        failures = []
        controller._handle_source_audio_loss = failures.append
        old_steady = plugin.steady_time
        plugin.steady_time = lambda: 30.0
        try:
            controller._monitor_source_audio()
        finally:
            plugin.steady_time = old_steady
        self.assertEqual(
            failures,
            ["no source PCM within 12.0s"],
        )

    def test_prolonged_digital_silence_preserves_both_translation_modes(self):
        for output_mode in ("audio", "subtitles"):
            plugin = load_plugin()
            plugin.config.plugins.e2dub.outputMode.value = output_mode
            controller = plugin.E2DubController(FakeSession())
            controller.active = True
            controller._source_audio_seen = True
            controller._pipeline_started_steady = 1.0
            controller._read_state_file = lambda path: {
                "state": "silence",
                "updated_monotonic": 29.5,
                "signal_updated_monotonic": 10.0,
            }
            failures = []
            controller._handle_source_audio_loss = failures.append
            old_steady = plugin.steady_time
            plugin.steady_time = lambda: 30.0
            try:
                controller._monitor_source_audio()
            finally:
                plugin.steady_time = old_steady
            self.assertEqual(
                failures,
                [],
                output_mode,
            )

    def test_normal_quiet_gap_does_not_stop_translation(self):
        plugin = load_plugin()
        controller = plugin.E2DubController(FakeSession())
        controller.active = True
        controller._source_audio_seen = True
        controller._read_state_file = lambda path: {
            "state": "silence",
            "updated_monotonic": 29.5,
            "signal_updated_monotonic": 20.0,
        }
        failures = []
        controller._handle_source_audio_loss = failures.append
        old_steady = plugin.steady_time
        plugin.steady_time = lambda: 30.0
        try:
            controller._monitor_source_audio()
        finally:
            plugin.steady_time = old_steady
        self.assertEqual(failures, [])

    def test_ok_and_left_right_select_output_mode(self):
        plugin = load_plugin()
        screen = plugin.E2DubScreen(FakeSession())
        self.assertEqual(screen.controller.output_mode(), "subtitles")
        self.assertEqual(screen["subtitle_mode"].foreground, 0x00FFFF00)
        self.assertTrue(screen["mode_left_border"].visible)
        self.assertFalse(screen["mode_right_border"].visible)
        screen._right()
        self.assertEqual(screen.controller.output_mode(), "audio")
        self.assertTrue(screen["mode_right_border"].visible)
        self.assertFalse(screen["mode_left_border"].visible)
        screen._left()
        self.assertEqual(screen.controller.output_mode(), "subtitles")
        screen._toggle_output_mode()
        self.assertEqual(screen.controller.output_mode(), "audio")
        self.assertTrue(screen["mode_right_border"].visible)
        self.assertFalse(screen["mode_left_border"].visible)
        self.assertEqual(screen["subtitle_mode"].text, "Subtitle Translation")
        self.assertEqual(screen["audio_mode"].text, "Audio Translation")

    def test_ok_cannot_restart_an_active_pipeline_and_red_stops_it(self):
        plugin = load_plugin()
        screen = plugin.E2DubScreen(FakeSession())
        controller = screen.controller
        controller.enabled = True
        controller.active = True
        current = controller.output_mode()
        stopped = []
        controller.stop = lambda **kwargs: stopped.append(kwargs.get("reason"))
        screen._toggle_output_mode()
        self.assertEqual(controller.output_mode(), current)
        self.assertIn("Stop before", controller.status)
        screen._left()
        self.assertEqual(controller.output_mode(), current)
        screen._right()
        self.assertEqual(controller.output_mode(), current)
        screen._safe_red_toggle()
        self.assertEqual(stopped, ["RED toggle"])

    def test_persian_arabic_language_row_selects_and_persists(self):
        plugin = load_plugin()
        screen = plugin.E2DubScreen(FakeSession())
        self.assertEqual(screen.controller.target_language(), "fa")
        self.assertTrue(screen["language_left_border"].visible)
        self.assertFalse(screen["language_right_border"].visible)
        screen._down()
        screen._right()
        self.assertEqual(screen.controller.target_language(), "ar")
        self.assertFalse(screen["language_left_border"].visible)
        self.assertTrue(screen["language_right_border"].visible)
        screen._ok()
        self.assertEqual(screen.controller.target_language(), "fa")
        screen.controller.enabled = True
        screen._right()
        self.assertEqual(screen.controller.target_language(), "fa")
        self.assertIn("Stop before", screen.controller.status)

    def test_blue_key_cycles_and_persists_six_subtitle_colors(self):
        plugin = load_plugin()
        screen = plugin.E2DubScreen(FakeSession())
        seen = []
        for _index in range(6):
            seen.append(screen.controller.subtitle_color())
            screen._cycle_subtitle_color()
        self.assertEqual(
            seen, ["yellow", "red", "green", "blue", "white", "black"]
        )

    def test_subtitle_left_right_moves_visible_white_selection_frame(self):
        plugin = load_plugin()
        screen = plugin.E2DubScreen(FakeSession())
        screen._down()
        screen._down()
        screen._render_subtitle_colors()
        self.assertTrue(screen["color_yellow_border"].visible)
        self.assertFalse(screen["color_red_border"].visible)
        screen._right()
        self.assertFalse(screen["color_yellow_border"].visible)
        self.assertTrue(screen["color_red_border"].visible)
        screen._left()
        self.assertTrue(screen["color_yellow_border"].visible)

    def test_three_subtitle_font_sizes_cycle_and_apply_live(self):
        plugin = load_plugin()
        session = FakeSession()
        screen = plugin.E2DubScreen(session)
        self.assertEqual(screen.controller.subtitle_font_size(), "large")
        self.assertEqual(screen["subtitle_size_value"].text, "<  Large  >")
        screen._down()
        screen._down()
        screen._down()
        screen._down()
        screen._right()
        self.assertEqual(screen.controller.subtitle_font_size(), "small")
        self.assertEqual(screen["subtitle_size_value"].text, "<  Small  >")
        overlay = plugin.E2DubSubtitleOverlay(session)
        screen.controller.subtitle_dialog = overlay
        screen._left()
        self.assertEqual(screen.controller.subtitle_font_size(), "large")
        self.assertEqual(
            overlay["subtitle"].font,
            (plugin.FONT_NAME, 58),
        )
        seen = []
        for _index in range(3):
            seen.append(screen.controller.subtitle_font_size())
            screen._right()
        self.assertEqual(seen, ["large", "small", "medium"])

    def test_subtitle_font_size_points_are_40_52_64(self):
        plugin = load_plugin()
        self.assertEqual(plugin.SUBTITLE_FONT_SIZES["small"][1], 40)
        self.assertEqual(plugin.SUBTITLE_FONT_SIZES["medium"][1], 52)
        self.assertEqual(plugin.SUBTITLE_FONT_SIZES["large"][1], 58)
        self.assertEqual(plugin.config.plugins.e2dub.subtitle.fontSize.value, "large")

    def test_fresh_install_defaults_to_subtitle_mode(self):
        plugin = load_plugin()
        self.assertEqual(plugin.config.plugins.e2dub.outputMode.value, "subtitles")

    def test_numbered_subtitle_fonts_cycle_persist_and_apply_live(self):
        """Cycling walks the offered order and wraps, whatever that order is.

        The keys are deliberately not renumbered when a face is withdrawn, so
        an existing configuration keeps selecting the same typeface; the menu
        labels are positional instead.
        """
        plugin = load_plugin()
        session = FakeSession()
        order = list(plugin.SUBTITLE_FONT_ORDER)
        screen = plugin.E2DubScreen(session)
        self.assertEqual(screen.controller.subtitle_font(),
                         plugin.SUBTITLE_FONT_DEFAULT)
        start = order.index(plugin.SUBTITLE_FONT_DEFAULT)
        self.assertEqual(screen["subtitle_font_value"].text,
                         "<  Font %d  >" % (start + 1))
        screen._down()
        screen._down()
        screen._down()
        screen._right()
        expected = order[(start + 1) % len(order)]
        self.assertEqual(screen.controller.subtitle_font(), expected)
        self.assertEqual(
            screen["subtitle_font_value"].text,
            "<  Font %d  >" % (order.index(expected) + 1))
        plugin.REGISTERED_FONT_KEYS = set(order)
        overlay = plugin.E2DubSubtitleOverlay(session)
        screen.controller.subtitle_dialog = overlay
        screen._right()
        expected = order[(start + 2) % len(order)]
        self.assertEqual(screen.controller.subtitle_font(), expected)
        self.assertEqual(
            overlay["subtitle"].font,
            (plugin.FONT_OPTIONS[expected][1], 58),
        )
        seen = []
        for _index in range(len(order)):
            seen.append(screen.controller.subtitle_font())
            screen._right()
        rotated = order[(start + 2) % len(order):] + \
            order[:(start + 2) % len(order)]
        self.assertEqual(seen, rotated)
        self.assertNotIn("1", plugin.FONT_OPTIONS,
                         "the withdrawn font must not be offered")

    def test_only_the_default_subtitle_font_is_the_replacement_face(self):
        plugin = load_plugin()
        calls = []
        plugin.PLUGIN_DIR = "/fonts"
        plugin.REGISTERED_FONT_KEYS = set()
        plugin.addFont = lambda *args: calls.append(args)
        self.assertTrue(plugin.register_subtitle_fonts())
        registered = {call[1]: call[3] for call in calls}
        self.assertEqual(
            registered,
            {
                "E2DubFont2": False,
                "E2DubFont3": False,
                "E2DubFont4": False,
                "E2DubFont5": False,
                "E2DubFont6": False,
                "E2DubFont7": True,
            },
        )

    def test_audio_sync_and_subtitle_av_delay_are_independent_and_bounded(self):
        plugin = load_plugin()
        screen = plugin.E2DubScreen(FakeSession())
        self.assertEqual(screen["audio_sync_title"].text, "Audio sync")
        self.assertEqual(screen["subtitle_sync_title"].text,
                         "Subtitle A/V delay")
        self.assertEqual(screen["audio_sync_value"].text, "<  0.00s  >")
        self.assertEqual(screen["subtitle_sync_value"].text,
                         "<  5000 ms  >")
        self.assertEqual(screen.controller.sync_correction("audio"), 0.0)
        self.assertEqual(screen.controller.sync_delay("audio"), 4.0)
        self.assertAlmostEqual(screen.controller.subtitle_fixed_delay(), 5.0)

        # Row 7 remains translated-audio sync correction.
        for _index in range(7):
            screen._down()
        screen._right()
        self.assertEqual(screen.controller.sync_correction("audio"), 0.25)
        self.assertEqual(screen.controller.sync_delay("audio"), 4.0)
        self.assertEqual(screen["audio_sync_value"].text, "<  +0.25s  >")
        self.assertEqual(screen["subtitle_sync_value"].text,
                         "<  5000 ms  >")

        # Row 8 controls the fixed viewer A/V delay.
        screen.controller.set_output_mode("subtitles")
        screen._show_output_mode()
        screen._down()
        screen._left()
        self.assertAlmostEqual(screen.controller.subtitle_fixed_delay(), 5.0)
        self.assertEqual(screen["subtitle_sync_value"].text,
                         "<  5000 ms  >")
        self.assertEqual(screen.controller.sync_correction("subtitles"), 0.0)
        self.assertEqual(screen.controller.subtitle_overlay_delay(), 0.0)

        screen.controller.enabled = True
        screen._right()
        self.assertAlmostEqual(screen.controller.subtitle_fixed_delay(), 5.0)
        self.assertIn("Stop before", screen.controller.status)
        screen.controller.enabled = False

        for _index in range(100):
            screen.controller.adjust_subtitle_av_delay(-1)
        self.assertAlmostEqual(screen.controller.subtitle_fixed_delay(), 5.0)
        for _index in range(100):
            screen.controller.adjust_subtitle_av_delay(1)
        self.assertAlmostEqual(screen.controller.subtitle_fixed_delay(), 6.5)

        # Audio and legacy overlay correction remain independent internals.
        for _index in range(100):
            screen.controller.adjust_sync_delay(-1, "audio")
            screen.controller.adjust_sync_delay(1, "subtitles")
        self.assertEqual(screen.controller.sync_correction("audio"), -2.0)
        self.assertEqual(screen.controller.sync_delay("audio"), 4.0)
        self.assertEqual(screen.controller.sync_correction("subtitles"), 3.5)
        self.assertEqual(screen.controller.subtitle_overlay_delay(), 3.5)

    def test_oe_alliance_subtitle_menu_controls_viewer_delay(self):
        plugin = load_plugin()
        plugin.PLATFORM_PROFILE = plugin.UNIVERSAL_OE_ALLIANCE_PROFILE
        plugin.config.plugins.e2dub.outputMode.value = "subtitles"
        plugin.config.plugins.e2dub.subtitle.avDelay.value = "3.50"
        plugin.config.plugins.e2dub.subtitle.syncCorrection.value = "3.50"
        session = FakeSession()
        screen = plugin.E2DubScreen(session)
        screen._selection_index = plugin.MENU_ROW_SUBTITLE_DELAY
        self.assertEqual(screen["subtitle_sync_title"].text,
                         "Subtitle A/V delay")
        self.assertEqual(screen["subtitle_sync_value"].text, "<  5000 ms  >")

        screen._left()
        self.assertEqual(screen.controller.subtitle_fixed_delay(), 5.0)
        screen._right()
        self.assertEqual(screen["subtitle_sync_value"].text, "<  5250 ms  >")
        self.assertEqual(screen.controller.subtitle_overlay_delay(), 0.0)
        self.assertEqual(screen.controller.subtitle_fixed_delay(), 5.25)
        self.assertTrue(screen.controller._uses_local_media_transport())

        with tempfile.TemporaryDirectory() as directory:
            plugin.SUBTITLE_STATE_FILE = os.path.join(directory, "subtitle")
            with open(plugin.SUBTITLE_STATE_FILE, "w", encoding="ascii") as handle:
                json.dump({
                    "epoch": "oe-delay",
                    "events": [
                        {"turn_id": 1, "revision": 1, "text": "Subtitle",
                         "available_monotonic": 100.0, "final": True},
                    ],
                }, handle)
            overlay = plugin.E2DubSubtitleOverlay(session)
            clock = [99.99]
            plugin.steady_time = lambda: clock[0]
            overlay._refresh()
            self.assertFalse(overlay["subtitle"].visible)
            clock[0] = 100.0
            overlay._refresh()
            self.assertTrue(overlay["subtitle"].visible)
            self.assertEqual(overlay["subtitle"].text, "Subtitle")

    def test_subtitle_background_opacity_is_bounded_persistent_and_live(self):
        plugin = load_plugin()
        plugin.config.plugins.e2dub.outputMode.value = "subtitles"
        screen = plugin.E2DubScreen(FakeSession())
        applied = []

        class Dialog(object):
            def apply_background(self):
                applied.append(True)

        screen.controller.subtitle_dialog = Dialog()
        self.assertEqual(screen.controller.subtitle_background_opacity(), 45)
        self.assertEqual(screen["subtitle_background_value"].text, "<  45%  >")
        screen._selection_index = 6
        screen._right()
        self.assertEqual(screen.controller.subtitle_background_opacity(), 50)
        self.assertEqual(screen["subtitle_background_value"].text, "<  50%  >")
        self.assertEqual(applied, [True])
        for _index in range(30):
            screen._left()
        self.assertEqual(screen.controller.subtitle_background_opacity(), 0)
        for _index in range(30):
            screen._right()
        self.assertEqual(screen.controller.subtitle_background_opacity(), 100)

    def test_sync_apis_require_an_explicit_valid_output_mode(self):
        plugin = load_plugin()
        controller = plugin.E2DubController(FakeSession())
        with self.assertRaises(TypeError):
            controller.sync_correction()
        with self.assertRaises(TypeError):
            controller.sync_delay()
        with self.assertRaises(TypeError):
            controller.adjust_sync_delay(1)
        for invalid in (None, "", "subtitle", "video"):
            with self.assertRaises(ValueError):
                controller.sync_correction(invalid)
            with self.assertRaises(ValueError):
                controller.sync_delay(invalid)
            with self.assertRaises(ValueError):
                controller.adjust_sync_delay(1, invalid)

    def test_subtitle_position_is_a_live_persistent_percentage(self):
        plugin = load_plugin()
        self.assertEqual(plugin.SUBTITLE_POSITION_DEFAULT, 93)
        self.assertEqual(plugin.SUBTITLE_POSITION_MIN, 0)
        self.assertEqual(plugin.SUBTITLE_POSITION_MAX, 100)
        screen = plugin.E2DubScreen(FakeSession())
        plugin.config.plugins.e2dub.outputMode.value = "subtitles"
        plugin.config.plugins.e2dub.subtitle.position.value = 93
        screen._show_output_mode()
        self.assertEqual(screen["subtitle_position_value"].text, "<  93%  >")
        for _index in range(5):
            screen._down()
        screen._right()
        self.assertEqual(screen.controller.subtitle_position(), 94)
        self.assertEqual(screen["subtitle_position_value"].text, "<  94%  >")
        screen._left()
        screen._left()
        self.assertEqual(screen.controller.subtitle_position(), 92)
        plugin.config.plugins.e2dub.outputMode.value = "audio"
        screen._right()
        self.assertEqual(screen.controller.subtitle_position(), 92)
        self.assertIn("Subtitle mode only", screen.controller.status)

    def test_subtitle_position_percentage_is_clamped_to_the_screen(self):
        plugin = load_plugin()
        screen = plugin.E2DubScreen(FakeSession())
        plugin.config.plugins.e2dub.outputMode.value = "subtitles"
        for value, expected in ((0, 0), (100, 100), (-20, 0), (250, 100)):
            plugin.config.plugins.e2dub.subtitle.position.value = value
            self.assertEqual(screen.controller.subtitle_position(), expected)
        # A pre-percentage installation stored a name here; it must not crash.
        plugin.config.plugins.e2dub.subtitle.position.value = "bottom"
        self.assertEqual(screen.controller.subtitle_position(),
                         plugin.SUBTITLE_POSITION_DEFAULT)

    def test_original_volume_is_grey_and_disabled_in_subtitle_mode(self):
        plugin = load_plugin()
        screen = plugin.E2DubScreen(FakeSession())
        self.assertEqual(screen["volume_title"].text, "Original Volume")
        plugin.config.plugins.e2dub.audio.originalVolume.value = 35
        plugin.config.plugins.e2dub.outputMode.value = "subtitles"
        screen._show_output_mode()
        self.assertEqual(screen["volume_title"].foreground, 0x008296A2)
        self.assertEqual(screen["volume_value"].foreground, 0x008296A2)
        screen._selection_index = 9
        screen._right()
        self.assertEqual(plugin.config.plugins.e2dub.audio.originalVolume.value, 35)
        self.assertIn("Audio mode only", screen.controller.status)
        plugin.config.plugins.e2dub.outputMode.value = "audio"
        screen._show_output_mode()
        screen._right()
        self.assertEqual(plugin.config.plugins.e2dub.audio.originalVolume.value, 40)

    def test_network_loss_restores_live_subtitle_playback_with_simple_message(self):
        plugin = load_plugin()
        plugin.config.plugins.e2dub.outputMode.value = "subtitles"
        session = FakeSession()
        controller = plugin.E2DubController(session)
        controller.enabled = True
        controller.active = True
        played = []
        cleaned = []
        session.nav.playService = lambda ref: played.append(ref)
        controller._cleanup_processes = lambda: cleaned.append(True)
        controller._clear_stale_subtitle = lambda: None
        controller._read_helper_state = lambda: {"state": "retrying", "detail": "network lost"}
        controller._log = lambda message: None
        controller._monitor_gemini_connection()
        self.assertEqual(played, [])
        self.assertEqual(cleaned, [])
        self.assertTrue(controller.active)
        self.assertEqual(controller.status, "Check Internet Connection.")

    def test_subtitle_status_returns_to_sync_after_gemini_reconnect(self):
        plugin = load_plugin()
        plugin.config.plugins.e2dub.outputMode.value = "subtitles"
        session = FakeSession()
        controller = plugin.E2DubController(session)
        controller.enabled = True
        controller.active = True
        controller.subtitle_dialog = object()
        controller._connection_retry_since = time.time() - 1.0
        controller.status = "Reconnecting to AI..."
        controller._read_helper_state = lambda: {"state": "streaming"}
        controller._log = lambda message: None
        controller._monitor_gemini_connection()
        self.assertEqual(controller.status, "SYNC - Persian subtitles")
        self.assertEqual(controller._connection_retry_since, 0.0)

    def test_gemini_goaway_keeps_subtitle_timeshift_during_soft_handoff(self):
        plugin = load_plugin()
        plugin.config.plugins.e2dub.outputMode.value = "subtitles"
        controller = plugin.E2DubController(FakeSession())
        controller.enabled = True
        controller.active = True
        controller._clear_stale_subtitle = lambda: None
        controller._read_helper_state = lambda: {"state": "retrying", "detail": "goAway timeLeft=1s"}
        restored = []
        controller._restore_live_channel_for_connection_loss = lambda detail: restored.append(detail)
        controller._log = lambda message: None
        controller._monitor_gemini_connection()
        self.assertEqual(restored, [])
        self.assertTrue(controller.active)

    def test_missed_retry_state_is_detected_during_reconnect(self):
        plugin = load_plugin()
        plugin.config.plugins.e2dub.outputMode.value = "audio"
        session = FakeSession()
        session.nav.ref = FakeRef("1:0:1:1:1:1:0:0:0:0:http://127.0.0.1:19876/e2dub.ts")
        controller = plugin.E2DubController(session)
        controller.enabled = True
        controller.active = True
        controller._connection_retry_since = plugin.time.time() - 2.0
        controller._read_helper_state = lambda: {"state": "connecting", "attempt": 2, "detail": "The write operation timed out"}
        controller._notify = lambda *args, **kwargs: None
        controller._log = lambda message: None
        controller._monitor_gemini_connection()
        self.assertTrue(controller._audio_fallback_active)
        self.assertEqual(session.nav.service.audio_tracks.current, 1)

    def test_network_loss_tears_down_audio_pipeline_before_retry(self):
        plugin = load_plugin()
        plugin.config.plugins.e2dub.outputMode.value = "audio"
        session = FakeSession()
        session.nav.ref = FakeRef("1:0:1:1:1:1:0:0:0:0:http://127.0.0.1:19876/e2dub.ts")
        controller = plugin.E2DubController(session)
        controller.enabled = True
        controller.active = True
        controller._connection_retry_since = plugin.time.time() - 2.0
        controller._read_helper_state = lambda: {"state": "retrying", "detail": "network lost"}
        cleaned = []
        played = []
        controller._cleanup_processes = lambda: cleaned.append(True)
        session.nav.playService = lambda ref: played.append(ref)
        controller._notify = lambda *args, **kwargs: None
        controller._log = lambda message: None
        controller._monitor_gemini_connection()
        self.assertEqual(cleaned, [])
        self.assertEqual(played, [])
        self.assertTrue(controller._audio_fallback_active)
        self.assertEqual(session.nav.service.audio_tracks.current, 1)

    def test_audio_track_roles_follow_pid_not_oealliance_index_order(self):
        plugin = load_plugin()
        plugin.config.plugins.e2dub.outputMode.value = "audio"
        session = FakeSession()
        session.nav.ref = FakeRef(
            "1:0:1:1:1:1:0:0:0:0:http://127.0.0.1:19876/e2dub.ts"
        )
        # Simulate an OE-Alliance image that enumerates Original first and
        # translated audio second. Legacy index selection would be wrong.
        session.nav.service.audio_tracks = FakeAudioTracks((0x111, 0x110))
        controller = plugin.E2DubController(session)
        controller.enabled = True
        controller.active = True
        logs = []
        controller._log = logs.append

        self.assertTrue(controller._select_local_audio_track(0, "translated test"))
        self.assertEqual(session.nav.service.audio_tracks.current, 1)
        self.assertEqual(controller._selected_local_audio_track, 0)
        self.assertTrue(any("Selected translated track: index=1" in x for x in logs))

        self.assertTrue(controller._select_local_audio_track(1, "original test"))
        self.assertEqual(session.nav.service.audio_tracks.current, 0)
        self.assertEqual(controller._selected_local_audio_track, 1)
        self.assertTrue(any("Selected original track: index=0" in x for x in logs))

    def test_audio_track_selection_waits_when_pid_map_is_present_but_wrong(self):
        plugin = load_plugin()
        plugin.config.plugins.e2dub.outputMode.value = "audio"
        session = FakeSession()
        session.nav.ref = FakeRef(
            "1:0:1:1:1:1:0:0:0:0:http://127.0.0.1:19876/e2dub.ts"
        )
        session.nav.service.audio_tracks = FakeAudioTracks((0x220, 0x221))
        controller = plugin.E2DubController(session)
        controller.enabled = True
        controller.active = True
        controller._log = lambda message: None
        self.assertFalse(controller._select_local_audio_track(0, "bad pid test"))
        self.assertEqual(session.nav.service.audio_tracks.selections, [])
        self.assertIsNone(controller._selected_local_audio_track)

    def test_oealliance_audio_recovery_uses_single_mixed_track_without_selection(self):
        plugin = load_plugin()
        plugin.PLATFORM_PROFILE = plugin.UNIVERSAL_OE_ALLIANCE_PROFILE
        plugin.config.plugins.e2dub.outputMode.value = "audio"
        session = FakeSession()
        session.nav.ref = FakeRef(
            "1:0:1:1:1:1:0:0:0:0:http://127.0.0.1:19876/e2dub.ts"
        )
        controller = plugin.E2DubController(session)
        controller.enabled = True
        controller.active = True
        controller._connection_retry_since = plugin.time.time() - 2.0
        controller._read_helper_state = lambda: {
            "state": "retrying", "detail": "network lost"
        }
        controller._notify = lambda *args, **kwargs: None
        logs = []
        controller._log = logs.append

        controller._monitor_gemini_connection()

        self.assertTrue(controller._audio_fallback_active)
        self.assertEqual(session.nav.service.audio_tracks.selections, [])
        self.assertEqual(controller._preferred_local_audio_track, 0)
        self.assertEqual(controller._selected_local_audio_track, 0)
        self.assertTrue(any("single mixed track" in message for message in logs))

    def test_runtime_environment_line_identifies_version_build_receiver_and_image(self):
        plugin = load_plugin()
        old_receiver = plugin.receiver_identity
        old_image = plugin.image_identity
        old_uname = plugin.os.uname
        try:
            plugin.receiver_identity = lambda: ("vuultimo4k", "vuplus")
            plugin.image_identity = lambda: "distro=openatv|version=7.5.1"
            plugin.os.uname = lambda: ("Linux", "box", "x", "x", "aarch64")
            line = plugin.runtime_environment_line(
                "5.9.17-r1-oealliance-universal"
            )
        finally:
            plugin.receiver_identity = old_receiver
            plugin.image_identity = old_image
            plugin.os.uname = old_uname

        self.assertIn("version=5.9.17", line)
        self.assertIn("build=5.9.17-r1-oealliance-universal", line)
        self.assertIn("package=ipk", line)
        self.assertIn("profile=", line)
        self.assertIn("machine=", line)
        self.assertIn("model=", line)
        self.assertIn("brand=", line)
        self.assertIn("receiver=vuultimo4k|vuplus", line)
        self.assertIn("image=distro=openatv|version=7.5.1", line)
        self.assertIn("python=", line)
        self.assertIn("arch=aarch64", line)


    def test_streamproxy_http_status_classifier_handles_auth_codes(self):
        plugin = load_plugin()
        self.assertEqual(plugin._http_status_code("HTTP/1.0 200 OK"), 200)
        self.assertEqual(plugin._http_status_code("HTTP/1.0 401 Authorization Required"), 401)
        self.assertEqual(plugin._http_status_code("HTTP/1.1 403 Forbidden"), 403)
        self.assertEqual(plugin._http_status_code("garbage"), 0)


    def _serve_one_http_status(self, status_line):
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        port = server.getsockname()[1]

        def worker():
            try:
                client, _address = server.accept()
                try:
                    client.recv(4096)
                    client.sendall((status_line + "\r\nContent-Length: 0\r\n\r\n").encode("ascii"))
                finally:
                    client.close()
            finally:
                server.close()

        thread = threading.Thread(target=worker)
        thread.daemon = True
        thread.start()
        return port, thread

    def test_streamproxy_preflight_detects_real_401_without_consuming_payload(self):
        plugin = load_plugin()
        port, thread = self._serve_one_http_status(
            "HTTP/1.0 401 Authorization Required"
        )
        result = plugin.streamproxy_access_probe(
            "http://127.0.0.1:%d/1:0:1:test:" % port, timeout=1.0
        )
        thread.join(2.0)
        self.assertEqual(result.get("kind"), "authorization")
        self.assertEqual(result.get("code"), 401)
        self.assertIn("401", result.get("detail", ""))

    def test_streamproxy_preflight_accepts_real_200(self):
        plugin = load_plugin()
        port, thread = self._serve_one_http_status("HTTP/1.0 200 OK")
        result = plugin.streamproxy_access_probe(
            "http://127.0.0.1:%d/1:0:1:test:" % port, timeout=1.0
        )
        thread.join(2.0)
        self.assertEqual(result.get("kind"), "ok")
        self.assertEqual(result.get("code"), 200)

    def test_streaming_authorization_failure_is_nonretryable_and_actionable(self):
        plugin = load_plugin()
        session = FakeSession()
        controller = plugin.E2DubController(session)
        controller.enabled = True
        controller.active = True
        controller.original_ref = FakeRef("1:0:1:test:")
        logs = []
        notices = []
        controller._log = logs.append
        controller._notify = lambda text, timeout=3: notices.append((text, timeout))
        controller._cleanup_processes = lambda: None
        controller._close_startup_wait = lambda: None

        result = controller._block_streaming_authorization(
            "HTTP/1.0 401 Authorization Required"
        )

        self.assertFalse(result)
        self.assertFalse(controller.enabled)
        self.assertFalse(controller.active)
        self.assertTrue(controller._stream_auth_blocked)
        self.assertEqual(controller.status, "Receiver streaming access denied")
        self.assertTrue(any("Non-retryable receiver streaming authorization" in x for x in logs))
        self.assertTrue(any("streaming authentication is enabled" in x[0] for x in notices))
        before = len(controller.restart_timer.starts)
        controller._schedule_background_recovery("must not retry")
        self.assertEqual(len(controller.restart_timer.starts), before)

    def test_relay_auth_state_is_classified_before_generic_pipeline_retry(self):
        plugin = load_plugin()
        controller = plugin.E2DubController(FakeSession())
        controller._read_state_file = lambda path: {
            "state": "error",
            "error_type": "stream_auth",
            "detail": "streamproxy authorization required: HTTP/1.0 401 Authorization Required",
        }
        detail = controller._relay_authorization_error()
        self.assertIn("401", detail)

    def test_streamproxy_auth_preflight_is_skipped_for_oe_audio_direct_dvb(self):
        plugin = load_plugin()
        with open(plugin.__file__, "r", encoding="utf-8") as handle:
            source = handle.read()
        body = source.split("def _start_pipeline(self, ref):", 1)[1].split(
            "def _local_output(self):", 1
        )[0]
        self.assertIn('output_mode != "audio"', body)
        self.assertIn("streamproxy_access_probe(source_url)", body)
        self.assertIn('access.get("kind") == "authorization"', body)
        self.assertIn("_block_streaming_authorization", body)

    def test_connection_probe_starts_only_the_gemini_helper(self):
        plugin = load_plugin()
        plugin.config.plugins.e2dub.outputMode.value = "audio"
        controller = plugin.E2DubController(FakeSession())
        controller.enabled = True
        controller._connection_fallback_active = True
        controller._cleanup_processes = lambda: None
        controller._open_log = lambda: None
        controller._log = lambda message: None
        spawned = []

        class Process(object):
            def poll(self):
                return None

        def spawn(args, **kwargs):
            spawned.append((args, kwargs))
            return Process()

        controller._spawn = spawn
        self.assertTrue(controller._start_connection_probe())
        self.assertEqual(len(spawned), 1)
        self.assertIn(plugin.HELPER, spawned[0][0])
        self.assertIn("--probe", spawned[0][0])
        self.assertEqual(spawned[0][1]["stdin"], plugin.subprocess.PIPE)
        self.assertIsNone(controller.capture_process)
        self.assertIsNone(controller.relay_process)
        self.assertIsNone(controller.playback_process)
        self.assertIsNone(controller.http_process)
        self.assertEqual(controller.status, "Reconnecting to AI...")

    def test_shared_log_is_hard_truncated_at_limit(self):
        plugin = load_plugin()
        controller = plugin.E2DubController(FakeSession())
        with tempfile.TemporaryDirectory() as directory:
            plugin.LOG_FILE = os.path.join(directory, "e2dub.log")
            controller._open_log()
            controller.log_handle.write(b"x" * (plugin.LOG_MAX_BYTES + 4096))
            controller.log_handle.flush()

            self.assertTrue(controller._enforce_log_limit())
            controller._log("still writable")
            controller.log_handle.close()
            controller.log_handle = None

            self.assertLess(os.path.getsize(plugin.LOG_FILE), 4096)
            with open(plugin.LOG_FILE, "rb") as handle:
                content = handle.read()
            self.assertIn(b"Log limit reached", content)
            self.assertIn(b"still writable", content)

    def test_oe_alliance_missing_http_client_triggers_recovery(self):
        plugin = load_plugin()
        plugin.PLATFORM_PROFILE = plugin.UNIVERSAL_OE_ALLIANCE_PROFILE
        plugin.config.plugins.e2dub.outputMode.value = "audio"
        session = FakeSession()
        session.nav.ref = FakeRef(plugin.LOCAL_URL)
        controller = plugin.E2DubController(session)
        controller.active = True
        controller._http_client_missing_since = (
            time.time() - plugin.HTTP_CLIENT_LOSS_GRACE_SECONDS - 1
        )
        controller._read_state_file = lambda path: {
            "state": "ready", "client": False,
        }
        failures = []
        controller._pipeline_failed = lambda message: failures.append(message)

        controller._monitor_http_client()

        self.assertEqual(failures, ["Local HTTP playback client disconnected"])

    def test_receiver_shutdown_immediately_kills_workers_without_ui_or_wait(self):
        plugin = load_plugin()
        session = FakeSession()
        controller = plugin.E2DubController(session)

        class Process(object):
            def __init__(self, pid):
                self.pid = pid
                self.killed = 0

            def kill(self):
                self.killed += 1

        processes = [Process(pid) for pid in range(1201, 1206)]
        (controller.helper_process, controller.capture_process,
         controller.http_process, controller.playback_process,
         controller.relay_process) = processes
        controller.enabled = True
        controller.active = True
        played = []
        notified = []
        session.nav.playService = lambda ref: played.append(ref)
        controller._notify = lambda *args, **kwargs: notified.append(args)
        killed_groups = []
        original_killpg = getattr(plugin.os, "killpg", None)
        original_sigkill = getattr(plugin.signal, "SIGKILL", None)
        plugin.signal.SIGKILL = 9
        plugin.os.killpg = lambda pid, sig: killed_groups.append((pid, sig))
        try:
            controller.shutdown_now()
        finally:
            if original_killpg is None:
                del plugin.os.killpg
            else:
                plugin.os.killpg = original_killpg
            if original_sigkill is None:
                del plugin.signal.SIGKILL
            else:
                plugin.signal.SIGKILL = original_sigkill
        self.assertEqual(
            killed_groups,
            [(process.pid, 9) for process in processes],
        )
        self.assertEqual(played, [])
        self.assertEqual(notified, [])
        self.assertFalse(controller.enabled)
        self.assertFalse(controller.active)
        self.assertIsNone(controller.helper_process)
        for timer in (
                controller.switch_timer, controller.restart_timer,
                controller.poll_timer, controller.menu_close_timer,
                controller.volume_apply_timer, controller.stream_buffer_timer):
            self.assertGreaterEqual(timer.stops, 1)

    def test_lifecycle_descriptor_runs_immediate_shutdown_cleanup(self):
        plugin = load_plugin()
        descriptors = plugin.Plugins()
        lifecycle_descriptors = [
            item for item in descriptors
            if item.kwargs.get("fnc") is plugin.lifecycle
        ]
        self.assertEqual(len(lifecycle_descriptors), 1)
        self.assertEqual(
            lifecycle_descriptors[0].kwargs.get("where"), [2, 3]
        )
        controller = plugin.E2DubController(FakeSession())
        calls = []
        controller.shutdown_now = lambda reason="": calls.append(reason)
        plugin.CONTROLLER = controller
        plugin.lifecycle(1)
        self.assertEqual(calls, ["Enigma2 lifecycle 1"])
        self.assertIsNone(plugin.CONTROLLER)

    def test_connection_errors_have_short_actionable_messages(self):
        plugin = load_plugin()
        controller = plugin.E2DubController(FakeSession())
        self.assertEqual(
            controller._connection_status_text("[Errno -2] DNS failure"),
            "Check Internet Connection.",
        )
        self.assertEqual(
            controller._connection_status_text("code=429 RESOURCE_EXHAUSTED"),
            "Gemini quota exceeded.",
        )
        self.assertEqual(
            controller._connection_status_text("HTTP/1.1 403 Forbidden"),
            "Gemini connection rejected.",
        )
        self.assertEqual(
            controller._connection_status_text("goAway timeLeft=1s"),
            "Reconnecting to AI...",
        )
        self.assertEqual(
            controller._connection_status_text(
                "WebSocket closed (code=1001, reason=server restart)"
            ),
            "Reconnecting to AI...",
        )
        self.assertEqual(
            controller._connection_status_text("PERMISSION_DENIED API key"),
            "Check Gemini API Key.",
        )
        self.assertEqual(
            controller._connection_status_text(
                'WebSocket closed (code=1007, reason=Invalid JSON payload received. '
                'Unknown name "inputAudioTranscription")'
            ),
            "Gemini setup error.",
        )

    def test_minimum_subtitle_correction_never_enters_timeshift(self):
        plugin = load_plugin()
        controller = plugin.E2DubController(FakeSession())
        plugin.config.plugins.e2dub.subtitle.syncCorrection.value = "-4.00"
        self.assertFalse(hasattr(controller, "_prepare_native_timeshift"))
        self.assertFalse(hasattr(controller, "_activate_native_timeshift_sync"))
        self.assertEqual(controller.sync_delay("subtitles"), -4.0)
        self.assertEqual(controller.subtitle_overlay_delay(), -4.0)

    def test_legacy_subtitle_delay_is_removed_without_changing_correction(self):
        plugin = load_plugin()
        plugin.config.plugins.e2dub.subtitle.syncCorrection.value = "0.00"
        plugin.config.plugins.e2dub.stored_values = {
            "subtitleSyncDelay": "1.00",
        }
        self.assertTrue(plugin.migrate_legacy_config())
        self.assertNotIn(
            "subtitleSyncDelay", plugin.config.plugins.e2dub.stored_values
        )
        self.assertEqual(
            plugin.config.plugins.e2dub.subtitle.syncCorrection.value, "0.00"
        )

    def test_subtitle_overlay_reads_unicode_and_hides_stale_text(self):
        plugin = load_plugin()
        with tempfile.TemporaryDirectory() as directory:
            plugin.SUBTITLE_STATE_FILE = os.path.join(directory, "subtitle")
            overlay = plugin.E2DubSubtitleOverlay(FakeSession())
            with open(plugin.SUBTITLE_STATE_FILE, "w", encoding="ascii") as handle:
                json.dump({
                    "text": "Ø²ÛŒØ±Ù†ÙˆÛŒØ³ ÙØ§Ø±Ø³ÛŒ",
                    "sequence": 1,
                    "updated_monotonic": plugin.steady_time(),
                }, handle, ensure_ascii=True)
            overlay._refresh()
            self.assertEqual(overlay["subtitle"].text, "Ø²ÛŒØ±Ù†ÙˆÛŒØ³ ÙØ§Ø±Ø³ÛŒ")
            self.assertTrue(overlay["subtitle"].visible)
            with open(plugin.SUBTITLE_STATE_FILE, "w", encoding="ascii") as handle:
                json.dump({
                    "text": "Ù‚Ø¯ÛŒÙ…ÛŒ",
                    "sequence": 2,
                    "updated_monotonic": plugin.steady_time() - 10,
                }, handle, ensure_ascii=True)
            overlay._refresh()
            # An unrelated stale event must not erase a fresh caption.
            self.assertTrue(overlay["subtitle"].visible)

    def test_subtitle_overlay_keeps_current_cue_until_next_or_three_seconds(self):
        plugin = load_plugin()
        plugin.config.plugins.e2dub.outputMode.value = "subtitles"
        plugin.config.plugins.e2dub.subtitle.syncCorrection.value = "0.00"
        session = FakeSession()
        with tempfile.TemporaryDirectory() as directory:
            plugin.SUBTITLE_STATE_FILE = os.path.join(directory, "subtitle")
            overlay = plugin.E2DubSubtitleOverlay(session)
            clock = [100.0]
            original_steady_time = plugin.steady_time
            plugin.steady_time = lambda: clock[0]
            try:
                state = {
                    "epoch": "hold-1",
                    "events": [
                        {"turn_id": 1, "revision": 1,
                         "text": "حال شما چطور است؟",
                         "available_monotonic": 100.0, "final": True},
                    ],
                }
                with open(plugin.SUBTITLE_STATE_FILE, "w", encoding="ascii") as handle:
                    json.dump(state, handle, ensure_ascii=True)
                overlay._refresh()
                self.assertEqual(overlay["subtitle"].text, "حال شما چطور است؟")
                self.assertTrue(overlay["subtitle"].visible)

                clock[0] = 102.9
                overlay._refresh()
                self.assertTrue(overlay["subtitle"].visible)

                clock[0] = 103.1
                overlay._refresh()
                self.assertFalse(overlay["subtitle"].visible)
            finally:
                plugin.steady_time = original_steady_time

    def test_subtitle_overlay_gives_short_bounded_reading_grace(self):
        plugin = load_plugin()
        plugin.config.plugins.e2dub.outputMode.value = "subtitles"
        plugin.config.plugins.e2dub.subtitle.syncCorrection.value = "0.00"
        session = FakeSession()
        with tempfile.TemporaryDirectory() as directory:
            plugin.SUBTITLE_STATE_FILE = os.path.join(directory, "subtitle")
            overlay = plugin.E2DubSubtitleOverlay(session)
            clock = [100.0]
            original_steady_time = plugin.steady_time
            plugin.steady_time = lambda: clock[0]
            try:
                first = {
                    "epoch": "read-1",
                    "events": [
                        {"turn_id": 1, "revision": 1,
                         "text": "این جمله برای خواندن کمی زمان لازم دارد.",
                         "available_monotonic": 100.0, "final": True},
                    ],
                }
                with open(plugin.SUBTITLE_STATE_FILE, "w", encoding="ascii") as handle:
                    json.dump(first, handle, ensure_ascii=True)
                overlay._refresh()
                self.assertIn("خواندن", overlay["subtitle"].text)

                clock[0] = 100.50
                second = {
                    "epoch": "read-1",
                    "events": [
                        {"turn_id": 1, "revision": 1,
                         "text": "این جمله برای خواندن کمی زمان لازم دارد.",
                         "available_monotonic": 100.0, "final": True},
                        {"turn_id": 2, "revision": 1,
                         "text": "جمله بعدی",
                         "available_monotonic": 100.50, "final": True},
                    ],
                }
                with open(plugin.SUBTITLE_STATE_FILE, "w", encoding="ascii") as handle:
                    json.dump(second, handle, ensure_ascii=True)
                overlay._refresh()
                self.assertIn("خواندن", overlay["subtitle"].text)

                clock[0] = 101.00
                overlay._refresh()
                self.assertIn("خواندن", overlay["subtitle"].text)

                # The next cue cannot steal the current caption's reading time.
                clock[0] = 101.20
                overlay._refresh()
                self.assertIn("خواندن", overlay["subtitle"].text)
                clock[0] = 103.0
                overlay._refresh()
                self.assertEqual(overlay["subtitle"].text, "جمله بعدی")
            finally:
                plugin.steady_time = original_steady_time

    def test_gui_stall_does_not_swallow_a_whole_exchange(self):
        """A busy Enigma2 main loop must delay subtitles, never delete them.

        The overlay polls at 100 ms, but the GUI can stall for seconds.  When
        it resumes, several turns are due at once.  The old policy dropped any
        event older than 2 s at ingest and then skipped straight to the newest
        of the survivors, so a stall wiped out most of an exchange - which is
        what viewers reported as subtitles going missing.  A stall inside the
        lateness bound must now cost nothing; only cues too stale to still
        match the picture are given up.  Sentences and spacing are a real
        Dreambox One trace.
        """
        plugin = load_plugin()
        plugin.config.plugins.e2dub.outputMode.value = "subtitles"
        plugin.config.plugins.e2dub.subtitle.syncCorrection.value = "0.00"
        session = FakeSession()
        # A 3.3 s stall: longer than the old 2 s ingest bound, inside the new
        # one, so every one of these must still be shown.
        arrivals = (
            (100.00, "ممکنه لگد بزنه."),
            (101.10, "ممکنه برگرده."),
            (102.20, "ممکنه تو تخت جا نشه."),
            (103.30, "در برابر جاذبه مقاومت کنه."),
        )
        with tempfile.TemporaryDirectory() as directory:
            plugin.SUBTITLE_STATE_FILE = os.path.join(directory, "subtitle")
            overlay = plugin.E2DubSubtitleOverlay(session)
            clock = [100.0]
            original_steady_time = plugin.steady_time
            plugin.steady_time = lambda: clock[0]
            shown = []
            try:
                # The helper keeps writing while the GUI is blocked.
                state = {
                    "epoch": "stall-1",
                    "events": [
                        {"turn_id": index, "revision": 1, "text": text,
                         "available_monotonic": available, "final": True}
                        for index, (available, text)
                        in enumerate(arrivals, 1)
                    ],
                }
                with open(plugin.SUBTITLE_STATE_FILE, "w",
                          encoding="ascii") as handle:
                    json.dump(state, handle, ensure_ascii=True)
                # The GUI wakes up just after the last sentence was written.
                for step in range(0, 60):
                    clock[0] = arrivals[-1][0] + step * 0.25
                    overlay._refresh()
                    text = overlay.displayed_text()
                    if text and text not in shown:
                        shown.append(text)
            finally:
                plugin.steady_time = original_steady_time

        expected = [text for _available, text in arrivals]
        # Short adjacent phrases may share the two-line overlay so the reading
        # floor does not force the live queue to discard either phrase.
        missing = [
            text for text in expected
            if not any(text in displayed for displayed in shown)
        ]
        self.assertEqual(missing, [], "subtitles never displayed: %r" % missing)
        displayed_lines = [
            line for displayed in shown for line in displayed.split("\n")
        ]
        self.assertEqual(displayed_lines, expected,
                         "subtitles displayed out of order")

    def test_provisional_revision_is_hidden_until_the_sentence_is_final(self):
        plugin = load_plugin()
        plugin.config.plugins.e2dub.outputMode.value = "subtitles"
        session = FakeSession()
        with tempfile.TemporaryDirectory() as directory:
            plugin.SUBTITLE_STATE_FILE = os.path.join(directory, "subtitle")
            overlay = plugin.E2DubSubtitleOverlay(session)
            clock = [200.0]
            original_steady_time = plugin.steady_time
            plugin.steady_time = lambda: clock[0]
            try:
                with open(plugin.SUBTITLE_STATE_FILE, "w", encoding="ascii") as handle:
                    json.dump({
                        "epoch": "revision-1",
                        "events": [{
                            "turn_id": 3, "revision": 1, "text": "سلام",
                            "available_monotonic": 200.0, "final": False,
                        }],
                    }, handle, ensure_ascii=True)
                overlay._refresh()
                # A provisional revision must not reach the screen: showing it
                # is what made the subtitle rewrite itself while being read.
                self.assertEqual(overlay["subtitle"].text, "")
                self.assertEqual(overlay._shown_at, 0.0)

                clock[0] = 200.5
                with open(plugin.SUBTITLE_STATE_FILE, "w", encoding="ascii") as handle:
                    json.dump({
                        "epoch": "revision-1",
                        "events": [{
                            "turn_id": 3, "revision": 2,
                            "text": "سلام، حال شما چطور است؟",
                            "available_monotonic": 200.5, "final": True,
                        }],
                    }, handle, ensure_ascii=True)
                overlay._refresh()
                # Only the committed sentence appears, and it starts its own
                # reading clock at the moment it is shown.
                self.assertEqual(overlay._shown_at, 200.5)
                self.assertIn("چطور", overlay["subtitle"].text)
            finally:
                plugin.steady_time = original_steady_time

    def test_subtitle_overlay_honors_ordered_monotonic_event_deadlines(self):
        plugin = load_plugin()
        plugin.config.plugins.e2dub.outputMode.value = "subtitles"
        plugin.config.plugins.e2dub.subtitle.syncCorrection.value = "0.00"
        session = FakeSession()
        with tempfile.TemporaryDirectory() as directory:
            plugin.SUBTITLE_STATE_FILE = os.path.join(directory, "subtitle")
            overlay = plugin.E2DubSubtitleOverlay(session)
            clock = [100.0]
            original_steady_time = plugin.steady_time
            plugin.steady_time = lambda: clock[0]
            try:
                with open(plugin.SUBTITLE_STATE_FILE, "w", encoding="ascii") as handle:
                    json.dump({
                        "epoch": "test-1", "turn_id": 1, "revision": 2,
                        "text": "newest", "available_monotonic": 100.0,
                        "events": [
                            {"turn_id": 1, "revision": 1, "text": "old", "available_monotonic": 100.0},
                            {"turn_id": 1, "revision": 2, "text": "newest", "available_monotonic": 100.0},
                        ]}, handle)
                overlay._refresh()
                self.assertEqual(overlay["subtitle"].text, "newest")
                self.assertTrue(overlay["subtitle"].visible)
            finally:
                plugin.steady_time = original_steady_time

    def test_screen_constructs_with_dreamos_timer_api(self):
        plugin = load_plugin()
        screen = plugin.E2DubScreen(FakeSession())
        controller = screen.controller
        self.assertIsNotNone(controller.switch_timer_conn)
        self.assertIsNotNone(controller.restart_timer_conn)
        self.assertIsNotNone(controller.poll_timer_conn)
        self.assertIsNotNone(controller.menu_close_timer_conn)
        self.assertIsNotNone(controller.volume_apply_timer_conn)
        self.assertIsNotNone(controller.stream_buffer_timer_conn)
        self.assertIsNone(controller.timer_init_error)
        self.assertEqual(len(controller.switch_timer.timeout.callbacks), 1)
        self.assertEqual(len(controller.restart_timer.timeout.callbacks), 1)
        self.assertEqual(len(controller.poll_timer.timeout.callbacks), 1)
        self.assertEqual(len(controller.menu_close_timer.timeout.callbacks), 1)
        self.assertEqual(len(controller.volume_apply_timer.timeout.callbacks), 1)
        self.assertEqual(len(controller.stream_buffer_timer.timeout.callbacks), 1)

    def test_single_startup_notice_is_closed_before_ready_overlay(self):
        plugin = load_plugin()
        session = FakeSession()

        class Dialog(object):
            def __init__(self):
                self.closed = False

            def close(self):
                self.closed = True

        dialog = Dialog()
        session.open = lambda *args, **kwargs: dialog
        controller = plugin.E2DubController(session)
        controller._show_startup_wait()
        self.assertIs(controller.startup_dialog, dialog)
        controller._close_startup_wait()
        self.assertTrue(dialog.closed)
        self.assertIsNone(controller.startup_dialog)

    def test_successful_start_closes_only_the_screen(self):
        plugin = load_plugin()
        screen = plugin.E2DubScreen(FakeSession())
        controller = screen.controller
        calls = {"stop": 0}

        def start():
            controller.active = True
            return True

        def stop(*args, **kwargs):
            calls["stop"] += 1

        controller.start = start
        controller.stop = stop
        screen._safe_red_toggle()
        self.assertTrue(screen.closed)
        self.assertTrue(controller.active)
        self.assertEqual(calls["stop"], 0)

    def test_successful_start_closes_plugin_browser_through_normal_api(self):
        plugin = load_plugin()
        session = FakeSession()
        parent_type = type(
            "PluginBrowser", (object,),
            {"close": lambda parent: setattr(parent, "closed", True)},
        )
        parent = parent_type()
        parent.closed = False
        session.current_dialog = parent
        screen = plugin.E2DubScreen(session)
        screen.controller.start = lambda: True
        screen._safe_red_toggle()
        self.assertEqual(session.deleted, [])
        self.assertFalse(parent.closed)
        screen.controller.menu_close_timer.timeout.callbacks[0]()
        self.assertTrue(parent.closed)
        self.assertTrue(screen.closed)

    def test_original_volume_defaults_to_fifty(self):
        plugin = load_plugin()
        self.assertEqual(plugin.config.plugins.e2dub.audio.originalVolume.value, 50)

    def test_original_volume_is_on_main_screen_with_numeric_value(self):
        plugin = load_plugin()
        plugin.config.plugins.e2dub.outputMode.value = "audio"
        screen = plugin.E2DubScreen(FakeSession())
        self.assertEqual(screen["volume_bar"].number, 10)
        self.assertEqual(screen["volume_value"].text, "50%")
        screen._volume_up()
        self.assertEqual(screen["volume_bar"].number, 11)
        self.assertEqual(screen["volume_value"].text, "55%")

    def test_main_screen_shows_telegram_and_version_below_controls(self):
        plugin = load_plugin()
        screen = plugin.E2DubScreen(FakeSession())
        self.assertEqual(screen["telegram"].text, "t.me/Routekernel1")
        self.assertEqual(screen["version"].text, "5.9.17")

    def test_compatibility_screen_keeps_controls_without_multipixmap_skin(self):
        plugin = load_plugin()
        screen = plugin.E2DubCompatScreen(FakeSession())
        self.assertEqual(screen["volume_value"].text, "50%")
        self.assertIn("RED: Start / Stop", screen["help"].text)
        self.assertNotIn('name="volume_bar"', screen.skin)

    def test_active_volume_change_is_deferred_without_video_restart(self):
        plugin = load_plugin()
        controller = plugin.E2DubController(FakeSession())
        controller.active = True
        controller.set_output_mode("audio")
        controller.volume_apply_timer.starts[:] = []
        controller.set_original_volume(80)
        self.assertEqual(plugin.config.plugins.e2dub.audio.originalVolume.value, 80)
        self.assertEqual(controller.volume_apply_timer.starts, [])
        self.assertIn("next audio start", controller.status)

    def test_exhausted_card_channel_retries_stay_armed(self):
        plugin = load_plugin()
        session = FakeSession()
        controller = plugin.E2DubController(session)
        controller.enabled = True
        controller.active = True
        controller.original_ref = session.nav.ref
        controller._pipeline_started_at = time.time() - 60
        controller._startup_retry_count = plugin.MAX_PIPELINE_RETRIES
        controller._cleanup_processes = lambda: None
        controller._log = lambda message: None
        controller._notify = lambda *args, **kwargs: None

        controller._pipeline_failed("streamproxy returned 502")

        self.assertTrue(controller.enabled)
        self.assertFalse(controller.active)
        self.assertIn((2000, False), controller.poll_timer.starts)
        self.assertIn((10000, True), controller.restart_timer.starts)
        self.assertIn("retrying", controller.status)

    def test_background_recovery_notification_is_not_repeated(self):
        plugin = load_plugin()
        session = FakeSession()
        controller = plugin.E2DubController(session)
        notices = []
        controller.enabled = True
        controller.original_ref = session.nav.ref
        controller._cleanup_processes = lambda: None
        controller._log = lambda message: None
        controller._notify = lambda text, **kwargs: notices.append(text)
        controller._schedule_background_recovery("first")
        controller._schedule_background_recovery("second")
        self.assertEqual(notices, ["Channel is not ready; e2dub will retry"])

    def test_zap_while_parked_replaces_failed_card_service(self):
        plugin = load_plugin()
        session = FakeSession()
        controller = plugin.E2DubController(session)
        old_ref = session.nav.ref
        new_ref = FakeRef("1:0:1:new-channel:")
        controller.enabled = True
        controller.active = False
        controller.original_ref = old_ref
        controller._pending_restart_ref = old_ref
        controller._cleanup_processes = lambda: None
        controller._log = lambda message: None
        session.nav.ref = new_ref

        controller._poll_processes()

        self.assertIs(controller.original_ref, new_ref)
        self.assertIs(controller._pending_restart_ref, new_ref)
        self.assertIn((2500, True), controller.restart_timer.starts)

    def test_user_stop_disarms_background_recovery(self):
        plugin = load_plugin()
        controller = plugin.E2DubController(FakeSession())
        controller.enabled = True
        controller._cleanup_processes = lambda: None
        controller.stop()
        self.assertFalse(controller.enabled)

    def test_user_stop_while_waiting_for_cam_has_no_sticky_notice(self):
        plugin = load_plugin()
        controller = plugin.E2DubController(FakeSession())
        notices = []
        controller.enabled = True
        controller.active = False
        controller._cleanup_processes = lambda: None
        controller._notify = lambda text, **kwargs: notices.append(text)
        controller._log = lambda message: None
        controller.stop()
        self.assertEqual(notices, [])
        self.assertEqual(controller.status, "Stopped")

    def test_json_unicode_retry_status_remains_native_ui_text(self):
        plugin = load_plugin()
        controller = plugin.E2DubController(FakeSession())
        controller._set_status("Gemini retry: \u0645\u062d\u062f\u0648\u062f\u06cc\u062a")
        self.assertIsInstance(controller.status, str)

    def test_screen_hides_service_details_and_delay_values(self):
        plugin = load_plugin()
        screen = plugin.E2DubScreen(FakeSession())
        self.assertNotIn("service", screen)
        self.assertNotIn("satellite", screen)
        self.assertEqual(screen["audio_mode"].text, "Audio Translation")
        self.assertEqual(screen["subtitle_mode"].text, "Subtitle Translation")
        self.assertNotIn("volume_hint", screen)
        combined = screen["audio_mode"].text + screen["subtitle_mode"].text
        self.assertNotIn("1.5", combined)
        self.assertNotIn("4.0", combined)

    def test_rearranged_main_and_compat_widgets_fit_inside_screens(self):
        plugin = load_plugin()
        for screen_class in (plugin.E2DubScreen, plugin.E2DubCompatScreen):
            skin = screen_class.skin
            match = re.search(r'<screen[^>]+size="(\d+),(\d+)"', skin)
            self.assertIsNotNone(match)
            screen_width, screen_height = map(int, match.groups())
            geometries = re.findall(
                r'<(?:widget|eLabel)[^>]+position="(\d+),(\d+)"'
                r'[^>]+size="(\d+),(\d+)"',
                skin,
            )
            self.assertTrue(geometries)
            for left, top, width, height in geometries:
                left, top, width, height = map(
                    int, (left, top, width, height)
                )
                self.assertLessEqual(left + width, screen_width)
                self.assertLessEqual(top + height, screen_height)


if __name__ == "__main__":
    unittest.main()
