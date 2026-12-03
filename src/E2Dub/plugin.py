#!/usr/bin/python
# -*- coding: utf-8 -*-
# E2Dub - live AI dubbing and subtitle translation for Enigma2.
# Copyright (c) 2026 Routekernel. All rights reserved.
# Proprietary software. Redistribution, modification or republication
# under another name is prohibited. See LICENSE. https://t.me/Routekernel1
from __future__ import print_function

import json
import os
import signal
import socket
import struct
import subprocess
import sys
import time
import traceback

try:
    from urlparse import urlsplit
except ImportError:
    from urllib.parse import urlsplit

from Components.ActionMap import ActionMap
from Components.Label import Label
from Components.Pixmap import MultiPixmap
try:
    from Components.Pixmap import Pixmap as SubtitlePixmap
    from Tools.LoadPixmap import LoadPixmap
except ImportError:
    SubtitlePixmap = None
    LoadPixmap = None
from Components.config import (
    ConfigSelection, ConfigSlider, ConfigSubsection, config, configfile,
)
from Plugins.Plugin import PluginDescriptor
from Screens.MessageBox import MessageBox
from Screens.Screen import Screen
from enigma import eServiceReference, eTimer, iServiceInformation

try:
    from enigma import addFont, ePoint, eSize, getDesktop
except ImportError:
    addFont = None
    ePoint = None
    eSize = None
    getDesktop = None

try:
    from enigma import gRGB
except ImportError:
    gRGB = None

try:
    from enigma import gFont
except ImportError:
    gFont = None

try:
    from Components.NimManager import nimmanager
except ImportError:
    nimmanager = None

try:
    from Components.SystemInfo import BoxInfo
except ImportError:
    BoxInfo = None

try:
    from .platform_profile import PLATFORM_PROFILE
except (ImportError, ValueError):
    try:
        from platform_profile import PLATFORM_PROFILE
    except ImportError:
        PLATFORM_PROFILE = "dreamos"

try:
    from .integrity import verify_installation as _verify_installation
except (ImportError, ValueError):
    try:
        from integrity import verify_installation as _verify_installation
    except ImportError:
        _verify_installation = None

# Audio and subtitle orchestration are intentionally separate modules.  The
# fallback path keeps direct file-based unit tests and older Enigma loaders
# working without requiring package-relative imports.
try:
    from .e2dub_audio_engine import AudioEngine
    from .e2dub_subtitle_engine import SubtitleEngine
except (ImportError, ValueError):
    _source_dir = os.path.dirname(__file__)
    if _source_dir not in sys.path:
        sys.path.insert(0, _source_dir)
    from e2dub_audio_engine import AudioEngine
    from e2dub_subtitle_engine import SubtitleEngine


def steady_time():
    """Cross-process monotonic clock available on Python 2 and Python 3."""
    callback = getattr(time, "monotonic", None)
    if callback is not None:
        return float(callback())
    return float(os.times()[4])


PLUGIN_DIR = "/usr/lib/enigma2/python/Plugins/Extensions/E2Dub"
AUDIO_HELPER = os.path.join(PLUGIN_DIR, "e2dub_audio_helper.py")
SUBTITLE_HELPER = os.path.join(PLUGIN_DIR, "e2dub_subtitle_helper.py")
DVB_AUDIO_TAP = os.path.join(PLUGIN_DIR, "e2dub_dvb_audio_tap.py")
# Compatibility alias for external scripts/tests from pre-split builds.
HELPER = AUDIO_HELPER
RELAY = os.path.join(PLUGIN_DIR, "e2dub_relay.py")
HTTP_RELAY = os.path.join(PLUGIN_DIR, "e2dub_http.py")
FFMPEG_PATH = "/usr/bin/ffmpeg"
GSTREAMER_LAUNCH_NAMES = ("/usr/bin/gst-launch-1.0", "gst-launch-1.0")
GSTREAMER_INSPECT_NAMES = ("/usr/bin/gst-inspect-1.0", "gst-inspect-1.0")
AUDIO_CAPTURE_BACKEND_CACHE = [None]
DREAMOS_KEY_FILE = "/root/apikey.txt"
OE_ALLIANCE_KEY_FILE = "/home/root/apikey.txt"
# Compatibility name retained for DreamOS callers and older tests. Runtime
# code resolves the platform-specific location through api_key_file().
KEY_FILE = DREAMOS_KEY_FILE
LOG_FILE = "/tmp/e2dub.log"
AUDIO_STATE_FILE = "/tmp/e2dub-audio-helper-state"
SUBTITLE_HELPER_STATE_FILE = "/tmp/e2dub-subtitle-helper-state"
RELAY_STATE_FILE = "/tmp/e2dub-audio-relay-state"
HTTP_STATE_FILE = "/tmp/e2dub-audio-http-state"
SUBTITLE_STATE_FILE = "/tmp/e2dub-subtitle-events"
AUDIO_INPUT_STATE_FILE = "/tmp/e2dub-audio-input-state"
SUBTITLE_INPUT_STATE_FILE = "/tmp/e2dub-subtitle-input-state"
# Compatibility aliases point to the audio engine; runtime reads are mode-aware.
STATE_FILE = AUDIO_STATE_FILE
INPUT_STATE_FILE = AUDIO_INPUT_STATE_FILE
ORIGINAL_REF_FILE = "/tmp/e2dub-original-ref"
UDP_PORT = 19876
DUB_UDP_PORT = 19877
LIVE_TS_UDP_PORT = 19878
# Audio uses a multi-second fixed transport delay for dubbing. DreamOS
# subtitles use the same hardened local-TS machinery for a selectable viewer
# delay; their Gemini capture remains on the pre-delay live tap.
AUDIO_SYNC_DELAY_SECONDS = 4.0
# The fixed RAM relay is the only synchronization authority. DreamOS' native
# HTTP/TS buffer is kept small and acts only as a jitter reservoir; it must not
# become a second multi-second delay controller.
LOCAL_STREAM_BUFFER_DURATION_MS = 1500
# Subtitle A/V synchronization uses a separate, small native jitter
# reservoir. Its duration is part of (not additional to) the user's selected
# correction. This prevents the four-second translated-audio reservoir from
# making DreamOS alternately slow and accelerate subtitle-mode video.
LOCAL_STREAM_BUFFER_RETRY_MS = 100
LOCAL_STREAM_BUFFER_MAX_ATTEMPTS = 50
UNIVERSAL_OE_ALLIANCE_PROFILE = "oealliance-universal"
OE_ALLIANCE_PROFILES = (UNIVERSAL_OE_ALLIANCE_PROFILE,)
VUPLUS_4K_MACHINES = (
    "vusolo4k", "vuuno4k", "vuultimo4k", "vuuno4kse",
    "vuzero4k", "vuduo4k", "vuduo4kse",
)
VUPLUS_4K_MODEL_ALIASES = (
    "solo4k", "uno4k", "ultimo4k", "uno4kse", "zero4k",
    "duo4k", "duo4kse",
)
DREAMBOX_4K_MACHINES = ("dm900", "dm920")
# DreamOS subtitle synchronization uses a user-selectable fixed viewer A/V
# delay. Gemini is fed from the relay's zero-delay live tap; only the viewer's
# original DVB picture+audio are delayed. The selected target is split between
# a bounded RAM relay and a 100 ms native HTTP/TS jitter reservoir so the two
# buffering layers do not accidentally add together. Playback remains 1.000x
# with no seek, Timeshift, catch-up, video encode, or audio encode.
# Gemini needs roughly 2.7-4 s from live speech to finished text, so a viewer
# delay capped at 1.5 s could never bring subtitles into sync no matter what
# the user picked.  Reach 6.5 s, but keep 0.1 s steps only where lip-sync
# tuning is delicate; coarser steps above 2 s keep the option usable with
# left/right instead of demanding fifty key presses.
SUBTITLE_AV_DELAY_CHOICES = tuple(
    ["%.2f" % (tenths / 10.0) for tenths in range(6, 21)] +
    ["%.2f" % (quarters / 4.0) for quarters in range(9, 27)]
)
SUBTITLE_AV_DELAY_DEFAULT = "5.00"
# FFmpeg remuxes with a 200 ms interleave window, so a 100 ms native
# reservoir is smaller than the burst it must absorb: the picture then
# alternately starves and floods.  Keep the reservoir above that window.
# FFmpeg remuxes with a 200 ms interleave window, so the reservoir must stay
# well above it or the picture alternately starves and floods.  Measured on a
# Dreambox One: with 400 ms the native video clock wandered between 98.2% and
# 101.8% of the PCR (a +/-0.58 s swing every few minutes, seen as the picture
# slowing then catching up), while audio mode on the same box held 100.0% with
# its 750 ms reservoir.  Matching that value costs no extra latency because
# _subtitle_relay_delay() subtracts it from the RAM ring, leaving the selected
# total A/V delay unchanged.
SUBTITLE_STREAM_BUFFER_DURATION_MS = 750
AUDIO_SYNC_CORRECTION_CHOICES = tuple(
    "%.2f" % (quarter / 4.0) for quarter in range(-8, 17)
)
SUBTITLE_SYNC_CORRECTION_CHOICES = tuple(
    "%.2f" % (quarter / 4.0) for quarter in range(-16, 15)
)
SUBTITLE_OVERLAY_POLL_MS = 100
# Height of the subtitle window, in text lines.  e2dub_subtitle_helper wraps
# each cue to exactly this many lines; the two values must never diverge.
SUBTITLE_OVERLAY_MAX_LINES = 2
# Characters that fit one overlay line, measured on a Dreambox One at the 64 px
# "large" face in a window 90% of a 1920-wide desktop.  Smaller faces fit
# proportionally more; see E2DubController.subtitle_line_budget().
SUBTITLE_LINE_BUDGET_AT_REFERENCE = 46
SUBTITLE_LINE_BUDGET_REFERENCE_POINTS = 64
SUBTITLE_DISPLAY_SECONDS = 3.0
# Protect each cue's reading time even when the next cue arrives immediately.
# The bounded pending queue limits backlog during sustained fast speech.
SUBTITLE_READING_MIN_SECONDS = 2.0
SUBTITLE_READING_MAX_SECONDS = 6.0
SUBTITLE_READING_CHARS_PER_SECOND = 17.0
SUBTITLE_NEXT_CUE_GRACE_SECONDS = 0.65
# A late cue is shown late; a dropped cue is gone for good.  Gemini emits short
# sentences 1.0-1.5 s apart, so a busy GUI easily pushes one past a two-second
# bound and viewers reported subtitles going missing.  Prefer the late cue.
SUBTITLE_MAX_EVENT_LATENESS_SECONDS = 4.0
# Ordered window of undisplayed cues. Preserve arrival order within this
# window; overflow drops the oldest pending cue, never the cue being read.
SUBTITLE_PENDING_TURNS_MAX = 6
# Revision bookkeeping only guards against replaying an already-shown cue.
SUBTITLE_SEEN_REVISIONS_MAX = 32
SUBTITLE_SEEN_REVISIONS_KEEP = 16
SIGNAL_POLL_MS = 500
SIGNAL_LOCK_CONFIRMATIONS = 2
SIGNAL_LOSS_CONFIRMATIONS = 3
SIGNAL_UNKNOWN_CONFIRMATIONS = 4
SOURCE_AUDIO_START_TIMEOUT_SECONDS = 12.0
SOURCE_AUDIO_STALL_SECONDS = 5.0
LOCAL_URL = "http://127.0.0.1:%d/e2dub.ts" % UDP_PORT
# Never reuse the tuned service identity for the clear local remux.  On
# DreamOS 4.5 a matching scrambled SID/TSID/ONID makes eDVBCAService attach
# both tuner demux 0 and local PVR demux 16 to one CA slot, then abort Enigma2
# at pmt.cpp's ``num_demux == 1`` assertion.  This synthetic DVB identity is
# deliberately outside the tuned channel and matches the clear FFmpeg PAT/PMT.
LOCAL_DVB_REFERENCE = "1:0:1:1:1:1:0:0:0:0:"
LOCAL_SERVICE_ID = 1
LOCAL_TRANSPORT_STREAM_ID = 1
LOCAL_ORIGINAL_NETWORK_ID = 1
# Stable PIDs inside e2dub's private local MPEG-TS.  Enigma2 images may
# enumerate audio tracks in a different order; roles are resolved by PID.
LOCAL_TRANSLATED_AUDIO_PID = 0x110
LOCAL_ORIGINAL_AUDIO_PID = 0x111
# Font 1 was 76KacstFarsi and has been withdrawn.  It carried no GPOS table,
# which prevents correct mark placement in shaping engines that honor GPOS.
# It declared U+06F9 with an empty glyph, so Persian nines vanished from
# numbers, and it drew the zero-width non-joiner as a visible bar. The remaining
# keys keep their original files so a saved choice still selects the same
# typeface; a configuration still
# pointing at the withdrawn key falls back to the default below. DreamOS's
# Enigma2 renderer does not apply GPOS mark anchors, so switching bundled fonts
# cannot by itself correct tanwin placement on that image.
FONT_OPTIONS = {
    "2": ("Sahel-VF.otf", "E2DubFont2"),
    "3": ("Adobe-arabic-shin.ttf", "E2DubFont3"),
    "4": ("VIP-Rawy-Bold.ttf", "E2DubFont4"),
    "5": ("Arabic-UIDisplay-Bold.otf", "E2DubFont5"),
    "6": ("ae_AlMateen.ttf", "E2DubFont6"),
    "7": ("Vazirmatn-SemiBold.ttf", "E2DubFont7"),
}
SUBTITLE_RENDER_FAMILIES = {
    "2": "Sahel VF Regular",
    "3": "Adobe Arabic SHIN",
    "4": "VIP Rawy Bold",
    "5": "Arabic UI Display Bold",
    "6": "Gandom",
    "7": "Vazirmatn SemiBold",
}
FONT_REGISTRATION = {
    # Enigma2 addFont(path, name, scale, is_replacement). Only the default
    # face is the global fallback for code points missing in a selected face.
    # Registering every face as a replacement makes the last one registered
    # the fallback, regardless of the user's selected subtitle typeface.
    "2": (100, False),
    "3": (100, False),
    "4": (100, False),
    "5": (100, False),
    "6": (100, False),
    "7": (100, True),
}
SUBTITLE_FONT_ORDER = ("2", "3", "4", "5", "6", "7")
# Font 7 has the most complete mark attachment tables (MarkToBase,
# MarkToLigature and MarkToMark), full digit coverage, and no empty or visible
# control glyphs, so new installations start there. These GPOS tables help
# shaping engines that honor them; DreamOS's Enigma2 renderer lays combining
# marks out as independent glyphs and does not apply those anchors. Tanwin
# placement there therefore needs a renderer change, not another font.
# The existing keys keep their files, so nobody's saved choice moves.
SUBTITLE_FONT_DEFAULT = "7"
FONT_NAME = FONT_OPTIONS[SUBTITLE_FONT_DEFAULT][1]
REGISTERED_FONT_KEYS = set()
CONTROLLER = None
INTEGRITY_CACHE = [None]
VERSION = "5.9.12"
MAX_PIPELINE_RETRIES = 3
MAX_BACKGROUND_RETRIES = 3
HEALTH_LOG_INTERVAL = 30
CHILD_NICE_LEVEL = 5
SUBTITLE_COLORS = {
    "yellow": ("Yellow", 0x00FFFF00),
    "red": ("Red", 0x00FF4040),
    "green": ("Green", 0x0040FF40),
    "blue": ("Blue", 0x003399FF),
    "white": ("White", 0x00FFFFFF),
    "black": ("Black", 0x00000000),
}
SUBTITLE_COLOR_ORDER = (
    "yellow", "red", "green", "blue", "white", "black",
)
SUBTITLE_FONT_SIZES = {
    "small": ("Small", 40),
    "medium": ("Medium", 52),
    "large": ("Large", 58),
}
SUBTITLE_FONT_SIZE_ORDER = ("small", "medium", "large")
# Subtitle placement is a free percentage of the usable vertical travel:
# 0 pins the overlay to the top edge, 100 to the bottom edge.  The former
# two-way Bottom/Upper choice could not express anything in between.
SUBTITLE_POSITION_DEFAULT = 93
SUBTITLE_POSITION_MIN = 0
SUBTITLE_POSITION_MAX = 100
# Settings-screen rows, in on-screen order.  Focus rendering and the left/right
# handlers both key off these, so adding a row means adding one constant and
# one _row_actions() entry rather than editing three parallel if-chains.
MENU_ROW_OUTPUT_MODE = 0
MENU_ROW_TARGET_LANGUAGE = 1
MENU_ROW_SUBTITLE_COLOR = 2
MENU_ROW_SUBTITLE_FONT = 3
MENU_ROW_SUBTITLE_FONT_SIZE = 4
MENU_ROW_SUBTITLE_POSITION = 5
MENU_ROW_SUBTITLE_BACKGROUND = 6
MENU_ROW_AUDIO_SYNC = 7
MENU_ROW_SUBTITLE_DELAY = 8
MENU_ROW_ORIGINAL_VOLUME = 9
MENU_ROW_COUNT = 10
MENU_FOCUS_COLOR = 0x00FFFF00
MENU_IDLE_COLOR = 0x00D7E1E7
MENU_VALUE_COLOR = 0x0042E6A4
MENU_DIM_COLOR = 0x008296A2
CONNECTION_LOSS_GRACE_SECONDS = 4.0
AUDIO_FALLBACK_GRACE_SECONDS = 0.80
CONNECTION_RETRY_SECONDS = 30
HTTP_CLIENT_LOSS_GRACE_SECONDS = 5.0
LOG_MAX_BYTES = 1024 * 1024

try:
    TEXT_TYPE = unicode
except NameError:
    TEXT_TYPE = str


def native_ui_text(value):
    """Return the native string type expected by old DreamOS eLabel."""
    if value is None:
        return ""
    if sys.version_info[0] < 3:
        if isinstance(value, TEXT_TYPE):
            return value.encode("utf-8")
        if isinstance(value, str):
            return value
        return str(value)
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


def installation_integrity():
    """Verify installed release files once; permit an unpackaged dev tree."""
    if INTEGRITY_CACHE[0] is not None:
        return INTEGRITY_CACHE[0]
    if not os.path.isdir(PLUGIN_DIR):
        result = (True, "development tree", "development")
    elif _verify_installation is None:
        result = (False, "integrity verifier is missing", "unknown")
    else:
        result = _verify_installation(PLUGIN_DIR)
    INTEGRITY_CACHE[0] = result
    return result


def is_oe_alliance_profile():
    return PLATFORM_PROFILE in OE_ALLIANCE_PROFILES


def _native_text(value):
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value or "")


def _command_capture(args):
    """Run a short capability query without inheriting Enigma2 stdio."""
    try:
        process = subprocess.Popen(
            args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            close_fds=False,
        )
        output = process.communicate()[0]
        return process.returncode, _native_text(output)
    except Exception as error:
        return 127, str(error)


def _find_executable(candidates):
    """Find one executable on old Python 2 and modern OE-Alliance images."""
    path_dirs = os.environ.get("PATH", "/usr/bin:/bin").split(os.pathsep)
    for candidate in candidates:
        if os.path.isabs(candidate):
            paths = (candidate,)
        else:
            paths = tuple(os.path.join(directory, candidate)
                          for directory in path_dirs if directory)
        for path in paths:
            if os.path.isfile(path) and os.access(path, os.X_OK):
                return path
    return None


def _ffmpeg_listing(option):
    code, output = _command_capture([
        FFMPEG_PATH, "-nostdin", "-hide_banner", option,
    ])
    names = set()
    for raw in output.splitlines():
        fields = raw.strip().split()
        if len(fields) < 2:
            continue
        flags = fields[0]
        if not flags or flags[0] not in "A.VSED":
            continue
        for name in fields[1].split(","):
            if name:
                names.add(name)
    return code, names, output


def _gst_element_available(inspect_path, element):
    code, output = _command_capture([inspect_path, element])
    return code == 0 and element.lower() in output.lower()


def oe_audio_capture_backend(force_refresh=False):
    """Select a capture path from actual receiver multimedia capabilities.

    OE-Alliance images deliberately ship different FFmpeg feature sets.
    OpenBH commonly has pcm_s16le while OpenATV 7.5 can disable all PCM
    encoders.  Probe the installed components instead of assuming that all
    images sharing Enigma2/OE-Alliance also share one FFmpeg configuration.
    """
    if not force_refresh and AUDIO_CAPTURE_BACKEND_CACHE[0] is not None:
        return dict(AUDIO_CAPTURE_BACKEND_CACHE[0])

    enc_code, encoders, enc_output = _ffmpeg_listing("-encoders")
    mux_code, muxers, mux_output = _ffmpeg_listing("-muxers")
    if enc_code != 0 or mux_code != 0:
        result = {
            "mode": "unsupported",
            "detail": "FFmpeg capability query failed",
            "diagnostic": (enc_output + " " + mux_output)[-800:],
        }
        AUDIO_CAPTURE_BACKEND_CACHE[0] = dict(result)
        return result

    if "pcm_s16le" in encoders and "matroska" in muxers:
        result = {
            "mode": "ffmpeg-matroska-pcm",
            "detail": "FFmpeg pcm_s16le + Matroska",
        }
        AUDIO_CAPTURE_BACKEND_CACHE[0] = dict(result)
        return result

    if "pcm_s16le" in encoders and "s16le" in muxers:
        result = {
            "mode": "ffmpeg-raw-pcm",
            "detail": "FFmpeg pcm_s16le + raw s16le",
        }
        AUDIO_CAPTURE_BACKEND_CACHE[0] = dict(result)
        return result

    # OpenATV 7.5.1 on VU+ Ultimo 4K is intentionally built with
    # --disable-encoders/--disable-muxers and selectively re-enables AAC and
    # ADTS, but not pcm_s16le/s16le.  Keep FFmpeg for PID selection and use
    # the receiver's GStreamer stack only for AAC -> raw PCM conversion.
    if "aac" in encoders and "adts" in muxers:
        gst_launch = _find_executable(GSTREAMER_LAUNCH_NAMES)
        gst_inspect = _find_executable(GSTREAMER_INSPECT_NAMES)
        if gst_launch and gst_inspect:
            required = (
                "fdsrc", "aacparse", "audioconvert", "audioresample",
                "fdsink",
            )
            missing = [name for name in required
                       if not _gst_element_available(gst_inspect, name)]
            decoder = None
            for candidate in (
                    "avdec_aac", "avdec_aac_fixed", "faad", "fdkaacdec"):
                if _gst_element_available(gst_inspect, candidate):
                    decoder = candidate
                    break
            if not missing and decoder:
                result = {
                    "mode": "ffmpeg-aac-gstreamer-pcm",
                    "detail": "FFmpeg AAC/ADTS -> GStreamer %s -> PCM" % decoder,
                    "gst_launch": gst_launch,
                    "gst_decoder": decoder,
                }
                AUDIO_CAPTURE_BACKEND_CACHE[0] = dict(result)
                return result
            diagnostics = []
            if missing:
                diagnostics.append("missing GStreamer elements: %s" %
                                   ", ".join(missing))
            if not decoder:
                diagnostics.append("no AAC decoder")
            gst_detail = "; ".join(diagnostics)
        else:
            gst_detail = "gst-launch-1.0/gst-inspect-1.0 not found"
    else:
        gst_detail = "AAC encoder or ADTS muxer not available"

    missing_ffmpeg = []
    if "pcm_s16le" not in encoders:
        missing_ffmpeg.append("pcm_s16le encoder")
    if "matroska" not in muxers and "s16le" not in muxers:
        missing_ffmpeg.append("PCM-capable output muxer")
    result = {
        "mode": "unsupported",
        "detail": "Audio capture is unsupported: %s; %s" % (
            ", ".join(missing_ffmpeg) or "FFmpeg PCM path unavailable",
            gst_detail,
        ),
    }
    AUDIO_CAPTURE_BACKEND_CACHE[0] = dict(result)
    return result


def api_key_file():
    return (OE_ALLIANCE_KEY_FILE if is_oe_alliance_profile() else
            DREAMOS_KEY_FILE)


def _box_info_value(key):
    if BoxInfo is None:
        return ""
    try:
        return _clean_log_value(BoxInfo.getItem(key))
    except Exception:
        return ""


def receiver_runtime_details():
    """Return explicit machine/model/brand fields for support logs."""
    machine = _box_info_value("machinebuild")
    model = _box_info_value("model")
    brand = _box_info_value("brand")
    if not model:
        for path in ("/proc/stb/info/model", "/proc/stb/info/boxtype"):
            try:
                with open(path, "r") as handle:
                    value = _clean_log_value(handle.read(128))
            except (IOError, OSError):
                value = ""
            if value:
                model = value
                break
    if not machine:
        try:
            with open("/proc/stb/info/boxtype", "r") as handle:
                machine = _clean_log_value(handle.read(128))
        except (IOError, OSError):
            machine = ""
    return {
        "machine": machine or "unknown",
        "model": model or "unknown",
        "brand": brand or "unknown",
    }


def package_kind_from_build(build_id):
    value = str(build_id or "").lower()
    if "dreamos" in value:
        return "deb"
    if "oealliance" in value or "-r1-" in value:
        return "ipk"
    return "unknown"


def _http_status_code(status_line):
    try:
        parts = str(status_line or "").split()
        return int(parts[1]) if len(parts) > 1 else 0
    except Exception:
        return 0


def streamproxy_access_probe(url, timeout=1.5):
    """Probe only HTTP headers; never consume channel payload.

    A 401/403 is configuration, not a missing channel.  Other failures are
    deliberately reported as inconclusive so the existing transient retry
    policy can still handle CAM/streamproxy startup races such as HTTP 502.
    """
    parsed = urlsplit(url)
    if parsed.scheme != "http" or not parsed.hostname:
        return {"kind": "inconclusive", "detail": "unsupported stream URL"}
    port = parsed.port or 80
    path = parsed.path or "/"
    if parsed.query:
        path += "?" + parsed.query
    stream = None
    try:
        addresses = socket.getaddrinfo(
            parsed.hostname, port, socket.AF_INET, socket.SOCK_STREAM
        )
        if not addresses:
            return {"kind": "inconclusive", "detail": "no streamproxy address"}
        family, socktype, proto, _canonname, address = addresses[0]
        stream = socket.socket(family, socktype, proto)
        stream.settimeout(float(timeout))
        stream.connect(address)
        request = (
            "GET %s HTTP/1.0\r\nHost: %s\r\n"
            "Connection: close\r\nUser-Agent: e2dub-preflight/%s\r\n\r\n"
        ) % (path, parsed.hostname, VERSION)
        stream.sendall(request.encode("ascii"))
        header = bytearray()
        marker = b"\r\n\r\n"
        while header.find(marker) < 0 and len(header) <= 32768:
            chunk = stream.recv(1024)
            if not chunk:
                break
            header.extend(bytearray(chunk))
        raw = bytes(header) if sys.version_info[0] >= 3 else str(header)
        if not isinstance(raw, str):
            text = raw.decode("iso-8859-1", "replace")
        else:
            text = raw
        status_line = text.split("\r\n", 1)[0][:160]
        code = _http_status_code(status_line)
        if code in (401, 403):
            return {
                "kind": "authorization", "code": code,
                "detail": status_line or ("HTTP %d" % code),
            }
        if code == 200:
            return {"kind": "ok", "code": code, "detail": status_line}
        return {
            "kind": "inconclusive", "code": code,
            "detail": status_line or "streamproxy returned no HTTP status",
        }
    except Exception as error:
        return {"kind": "inconclusive", "detail": str(error)[:180]}
    finally:
        if stream is not None:
            try:
                stream.close()
            except Exception:
                pass


def receiver_identity():
    """Return normalized Enigma2 brand/model data without image assumptions."""
    values = []
    if BoxInfo is not None:
        for key in ("machinebuild", "model", "brand"):
            try:
                value = BoxInfo.getItem(key)
            except Exception:
                value = None
            if value:
                values.append(str(value).lower().replace("+", "plus"))
    # Older OE-Alliance images do not expose BoxInfo.  These kernel nodes are
    # the stable fallback used by image tooling and keep model validation from
    # depending on one Enigma2 Python API generation.
    # Vendors expose their real model under vendor-specific nodes.  VU+ in
    # particular reports a legacy "dm8000" in boxtype, so an image without
    # BoxInfo would otherwise identify a supported VU+ 4K box as a Dreambox
    # and reject it.
    for path in ("/proc/stb/info/model", "/proc/stb/info/vumodel",
                 "/proc/stb/info/boxmodel", "/proc/stb/info/gbmodel",
                 "/proc/stb/info/boxtype"):
        try:
            with open(path, "r") as handle:
                value = handle.read(128).strip()
        except (IOError, OSError):
            value = ""
        if value:
            values.append(value.lower().replace("+", "plus"))
    result = []
    for value in values:
        if value and value not in result:
            result.append(value)
    return tuple(result)


def _clean_log_value(value):
    try:
        value = str(value)
    except Exception:
        value = ""
    return " ".join(value.replace("\x00", " ").replace("\r", " ").replace("\n", " ").split())[:180]


def image_identity():
    """Return compact image/version data for support logs."""
    values = []
    if BoxInfo is not None:
        for key in ("distro", "imageversion", "imagebuild", "imagetype"):
            try:
                value = BoxInfo.getItem(key)
            except Exception:
                value = None
            value = _clean_log_value(value)
            if value:
                values.append("%s=%s" % (key, value))
    try:
        with open("/etc/image-version", "r") as handle:
            raw = handle.read(2048)
    except (IOError, OSError):
        raw = ""
    if raw:
        wanted = ("distro", "version", "build", "imageversion", "imagetype")
        parsed = {}
        for line in raw.splitlines():
            if "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip().lower()
            if key in wanted and key not in parsed:
                cleaned = _clean_log_value(value)
                if cleaned:
                    parsed[key] = cleaned
        for key in wanted:
            if key in parsed:
                token = "%s=%s" % (key, parsed[key])
                if token not in values:
                    values.append(token)
    if not values:
        try:
            with open("/etc/issue", "r") as handle:
                issue = _clean_log_value(handle.read(256))
        except (IOError, OSError):
            issue = ""
        if issue:
            values.append("issue=%s" % issue)
    return "|".join(values[:6]) or "unknown"


def runtime_environment_line(build_id):
    identities = receiver_identity()
    receiver = "|".join(identities) if identities else "unknown"
    details = receiver_runtime_details()
    try:
        arch = _clean_log_value(os.uname()[4])
    except Exception:
        arch = "unknown"
    try:
        python_version = _clean_log_value(sys.version.split()[0])
    except Exception:
        python_version = "unknown"
    return (
        "E2Dub runtime: version=%s build=%s package=%s profile=%s "
        "machine=%s model=%s brand=%s receiver=%s image=%s python=%s arch=%s" %
        (VERSION, build_id or "unknown", package_kind_from_build(build_id),
         PLATFORM_PROFILE, details["machine"], details["model"],
         details["brand"], receiver, image_identity(), python_version, arch)
    )


def is_supported_receiver():
    # Only the OE-Alliance package gates on model. DreamOS ships the DEB for
    # receivers this list does not enumerate, so it must never be gated here.
    if PLATFORM_PROFILE != UNIVERSAL_OE_ALLIANCE_PROFILE:
        return True
    identity = receiver_identity()
    models = (VUPLUS_4K_MACHINES + VUPLUS_4K_MODEL_ALIASES +
              DREAMBOX_4K_MACHINES)
    return any(model == value for value in identity for model in models)


def unsupported_receiver_message():
    # Always name what was actually detected.  Without it a rejected user
    # cannot tell an unsupported model from a receiver whose model simply was
    # not readable, and neither can the log.
    detected = ", ".join(receiver_identity()) or "no model information"
    if PLATFORM_PROFILE == UNIVERSAL_OE_ALLIANCE_PROFILE:
        text = ("This package supports VU+ 4K and Dreambox DM900/DM920 on "
                "OE-Alliance images")
    else:
        text = "This receiver is not supported by this e2dub package"
    return "%s (detected: %s)" % (text, _clean_log_value(detected))


def python_worker_executable():
    """Select the standalone interpreter; Enigma2 itself is not executable Python."""
    candidates = (
        ("/usr/bin/python3", "/usr/bin/python", "/usr/bin/python2")
        if is_oe_alliance_profile() else
        ("/usr/bin/python", "/usr/bin/python2", "/usr/bin/python3")
    )
    for candidate in candidates:
        if os.path.exists(candidate) and os.access(candidate, os.X_OK):
            return candidate
    # Preserve a deterministic error path for incomplete images and unit tests.
    return candidates[0]

if not hasattr(config.plugins, "e2dub"):
    config.plugins.e2dub = ConfigSubsection()
if not hasattr(config.plugins.e2dub, "originalVolume"):
    config.plugins.e2dub.originalVolume = ConfigSlider(
        default=50, limits=(0, 100), increment=5
    )
if not hasattr(config.plugins.e2dub, "outputMode"):
    config.plugins.e2dub.outputMode = ConfigSelection(
        default="subtitles",
        choices=[
            ("audio", "Audio translation"),
            ("subtitles", "Live subtitles"),
        ],
    )
if not hasattr(config.plugins.e2dub, "targetLanguage"):
    config.plugins.e2dub.targetLanguage = ConfigSelection(
        default="fa",
        choices=[("fa", "Persian"), ("ar", "Arabic")],
    )
if not hasattr(config.plugins.e2dub, "audioSyncCorrection"):
    config.plugins.e2dub.audioSyncCorrection = ConfigSelection(
        default="0.00",
        choices=[(value, "%+0.2fs" % float(value))
                 for value in AUDIO_SYNC_CORRECTION_CHOICES],
    )
if not hasattr(config.plugins.e2dub, "subtitleSyncCorrection"):
    config.plugins.e2dub.subtitleSyncCorrection = ConfigSelection(
        default="0.00",
        choices=[(value, "%+0.2fs" % float(value))
                 for value in SUBTITLE_SYNC_CORRECTION_CHOICES],
    )
if not hasattr(config.plugins.e2dub, "subtitleColor"):
    config.plugins.e2dub.subtitleColor = ConfigSelection(
        default="yellow",
        choices=[(key, SUBTITLE_COLORS[key][0])
                 for key in SUBTITLE_COLOR_ORDER],
    )
if not hasattr(config.plugins.e2dub, "subtitleFontSize"):
    config.plugins.e2dub.subtitleFontSize = ConfigSelection(
        default="large",
        choices=[(key, SUBTITLE_FONT_SIZES[key][0])
                 for key in SUBTITLE_FONT_SIZE_ORDER],
    )
if not hasattr(config.plugins.e2dub, "subtitleFont"):
    config.plugins.e2dub.subtitleFont = ConfigSelection(
        default=SUBTITLE_FONT_DEFAULT,
        choices=[(key, "Font %d" % (index + 1))
                 for index, key in enumerate(SUBTITLE_FONT_ORDER)],
    )
if not hasattr(config.plugins.e2dub, "subtitlePosition"):
    config.plugins.e2dub.subtitlePosition = ConfigSlider(
        default=SUBTITLE_POSITION_DEFAULT,
        limits=(SUBTITLE_POSITION_MIN, SUBTITLE_POSITION_MAX), increment=1
    )
if not hasattr(config.plugins.e2dub, "subtitleBackgroundOpacity"):
    config.plugins.e2dub.subtitleBackgroundOpacity = ConfigSlider(
        default=45, limits=(0, 100), increment=5
    )


# Engine-specific configuration. Legacy flat keys above remain readable only
# as migration sources for existing installations; runtime logic uses these
# independent subsections.
if not hasattr(config.plugins.e2dub, "audio"):
    config.plugins.e2dub.audio = ConfigSubsection()
if not hasattr(config.plugins.e2dub, "subtitle"):
    config.plugins.e2dub.subtitle = ConfigSubsection()

if not hasattr(config.plugins.e2dub.audio, "language"):
    config.plugins.e2dub.audio.language = ConfigSelection(
        default=str(config.plugins.e2dub.targetLanguage.value),
        choices=[("fa", "Persian"), ("ar", "Arabic")],
    )
if not hasattr(config.plugins.e2dub.subtitle, "language"):
    config.plugins.e2dub.subtitle.language = ConfigSelection(
        default=str(config.plugins.e2dub.targetLanguage.value),
        choices=[("fa", "Persian"), ("ar", "Arabic")],
    )
if not hasattr(config.plugins.e2dub.audio, "syncCorrection"):
    config.plugins.e2dub.audio.syncCorrection = ConfigSelection(
        default=str(config.plugins.e2dub.audioSyncCorrection.value),
        choices=[(value, "%+0.2fs" % float(value))
                 for value in AUDIO_SYNC_CORRECTION_CHOICES],
    )
if not hasattr(config.plugins.e2dub.subtitle, "syncCorrection"):
    config.plugins.e2dub.subtitle.syncCorrection = ConfigSelection(
        default=str(config.plugins.e2dub.subtitleSyncCorrection.value),
        choices=[(value, "%+0.2fs" % float(value))
                 for value in SUBTITLE_SYNC_CORRECTION_CHOICES],
    )
if not hasattr(config.plugins.e2dub.subtitle, "avDelay"):
    config.plugins.e2dub.subtitle.avDelay = ConfigSelection(
        default=SUBTITLE_AV_DELAY_DEFAULT,
        choices=[(value, "%d ms" % int(round(float(value) * 1000.0)))
                 for value in SUBTITLE_AV_DELAY_CHOICES],
    )
if not hasattr(config.plugins.e2dub.audio, "originalVolume"):
    config.plugins.e2dub.audio.originalVolume = ConfigSlider(
        default=int(config.plugins.e2dub.originalVolume.value),
        limits=(0, 100), increment=5,
    )
if not hasattr(config.plugins.e2dub.subtitle, "color"):
    config.plugins.e2dub.subtitle.color = ConfigSelection(
        default=str(config.plugins.e2dub.subtitleColor.value),
        choices=[(key, SUBTITLE_COLORS[key][0])
                 for key in SUBTITLE_COLOR_ORDER],
    )
if not hasattr(config.plugins.e2dub.subtitle, "fontSize"):
    config.plugins.e2dub.subtitle.fontSize = ConfigSelection(
        default=str(config.plugins.e2dub.subtitleFontSize.value),
        choices=[(key, SUBTITLE_FONT_SIZES[key][0])
                 for key in SUBTITLE_FONT_SIZE_ORDER],
    )
if not hasattr(config.plugins.e2dub.subtitle, "font"):
    config.plugins.e2dub.subtitle.font = ConfigSelection(
        default=str(config.plugins.e2dub.subtitleFont.value),
        choices=[(key, "Font %d" % (index + 1))
                 for index, key in enumerate(SUBTITLE_FONT_ORDER)],
    )
if not hasattr(config.plugins.e2dub.subtitle, "position"):
    # A pre-percentage installation stored "bottom"/"upper" here.  Translate
    # those to the equivalent percentage instead of discarding the choice.
    _legacy_position = config.plugins.e2dub.subtitlePosition.value
    try:
        _position_default = int(_legacy_position)
    except (TypeError, ValueError):
        _position_default = (
            SUBTITLE_POSITION_MIN if str(_legacy_position) == "upper"
            else SUBTITLE_POSITION_DEFAULT
        )
    config.plugins.e2dub.subtitle.position = ConfigSlider(
        default=max(SUBTITLE_POSITION_MIN,
                    min(SUBTITLE_POSITION_MAX, _position_default)),
        limits=(SUBTITLE_POSITION_MIN, SUBTITLE_POSITION_MAX), increment=1
    )
if not hasattr(config.plugins.e2dub.subtitle, "backgroundOpacity"):
    config.plugins.e2dub.subtitle.backgroundOpacity = ConfigSlider(
        default=int(config.plugins.e2dub.subtitleBackgroundOpacity.value),
        limits=(0, 100), increment=5,
    )


def migrate_legacy_config():
    """Discard the obsolete hidden subtitle-delay setting from old builds."""
    try:
        stored_values = getattr(config.plugins.e2dub, "stored_values", None)
        if isinstance(stored_values, dict) and "subtitleSyncDelay" in stored_values:
            del stored_values["subtitleSyncDelay"]
            configfile.save()
            return True
    except Exception:
        pass
    return False


migrate_legacy_config()


def register_subtitle_fonts():
    global REGISTERED_FONT_KEYS
    if addFont is None:
        return False
    for key in SUBTITLE_FONT_ORDER:
        if key in REGISTERED_FONT_KEYS:
            continue
        filename, font_name = FONT_OPTIONS[key]
        scale, is_replacement = FONT_REGISTRATION[key]
        try:
            addFont(os.path.join(PLUGIN_DIR, filename), font_name,
                    scale, is_replacement)
            REGISTERED_FONT_KEYS.add(key)
        except Exception as error:
            safe_log("Could not register Font %s: %s" % (key, error))
    return bool(REGISTERED_FONT_KEYS)


def format_orbital_position(position):
    try:
        value = int(position)
    except Exception:
        return "Unknown"
    if value > 1800:
        return "%.1f W" % ((3600 - value) / 10.0)
    return "%.1f E" % (value / 10.0)


def format_frequency(value):
    try:
        raw = float(value)
    except Exception:
        return "Unknown"
    if raw <= 0:
        return "Unknown"
    mhz = raw / 1000000.0 if raw >= 100000000 else raw / 1000.0
    if abs(mhz - round(mhz)) < 0.05:
        return "%d MHz" % int(round(mhz))
    return "%.1f MHz" % mhz


def safe_log(message):
    """Log UI/controller failures without ever raising into Enigma2."""
    try:
        if CONTROLLER is not None and CONTROLLER.log_handle is not None:
            CONTROLLER._enforce_log_limit()
        elif (os.path.exists(LOG_FILE) and
              os.path.getsize(LOG_FILE) > LOG_MAX_BYTES):
            os.unlink(LOG_FILE)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        line = "%s [plugin] %s\n" % (stamp, message)
        with open(LOG_FILE, "ab", 0) as handle:
            handle.write(line.encode("utf-8"))
    except Exception:
        pass


def child_setup():
    """Isolate and de-prioritize media workers so Enigma2 stays responsive."""
    os.setsid()
    try:
        os.nice(CHILD_NICE_LEVEL)
    except Exception:
        pass


def playback_setup():
    """Isolate latency-sensitive playback without lowering its CPU priority."""
    os.setsid()


def read_process_metrics(processes):
    """Return Linux /proc CPU ticks and RSS without spawning ps/top."""
    total_ticks = 0
    total_rss_kb = 0
    alive = 0
    for process in processes:
        if process is None or process.poll() is not None:
            continue
        pid = process.pid
        try:
            with open("/proc/%d/stat" % pid, "rb") as handle:
                raw = handle.read(4096)
            if not isinstance(raw, str):
                raw = raw.decode("ascii", "replace")
            end = raw.rfind(")")
            fields = raw[end + 2:].split()
            # fields starts at proc field 3 (state); utime/stime are 14/15.
            total_ticks += int(fields[11]) + int(fields[12])
            alive += 1
        except Exception:
            continue
        try:
            with open("/proc/%d/status" % pid, "rb") as handle:
                for line in handle:
                    if not isinstance(line, str):
                        line = line.decode("ascii", "replace")
                    if line.startswith("VmRSS:"):
                        total_rss_kb += int(line.split()[1])
                        break
        except Exception:
            pass
    return total_ticks, total_rss_kb, alive


def read_media_pts(path):
    """Read a DreamOS 90 kHz clock without raising into the GUI thread."""
    try:
        with open(path, "rb") as handle:
            raw = handle.read(64).strip()
        if not isinstance(raw, str):
            raw = raw.decode("ascii", "replace")
        value = int(raw, 0)
        if value < 0 or value == 0xFFFFFFFF:
            return None
        return value & 0x1FFFFFFFF
    except Exception:
        return None


def media_pts_delta(current, previous):
    """Return a forward 33-bit MPEG clock delta, including wraparound."""
    if current is None or previous is None:
        return None
    return (int(current) - int(previous)) & 0x1FFFFFFFF


def connect_timer(timer, callback):
    """Connect eTimer on DreamOS, with an OE-compatible fallback."""
    timeout = getattr(timer, "timeout", None)
    if timeout is not None and hasattr(timeout, "connect"):
        return timeout.connect(callback)
    callbacks = getattr(timer, "callback", None)
    if callbacks is not None:
        callbacks.append(callback)
        return None
    raise RuntimeError("Unsupported eTimer API")


def tcp_port_is_listening(port, proc_paths=None):
    """Read Linux TCP tables without consuming FFmpeg's one HTTP client."""
    target = "%04X" % int(port)
    paths = proc_paths or ("/proc/net/tcp", "/proc/net/tcp6")
    for path in paths:
        try:
            with open(path, "rb") as handle:
                lines = handle.readlines()
        except Exception:
            continue
        for raw in lines[1:]:
            if not isinstance(raw, str):
                raw = raw.decode("ascii", "replace")
            columns = raw.split()
            if len(columns) < 4:
                continue
            local_address = columns[1]
            state = columns[3]
            if (local_address.rsplit(":", 1)[-1].upper() == target and
                    state.upper() == "0A"):
                return True
    return False


class E2DubController(object):
    """Own the pipeline independently from the short-lived plugin screen."""

    def __init__(self, session):
        self.session = session
        # ``enabled`` records the user's intent independently from a single
        # ffmpeg/Gemini pipeline.  Scrambled services can make streamproxy
        # return 502 while the CAM is still opening the channel; that must not
        # silently disarm channel monitoring.
        self.enabled = False
        self.active = False
        self.switching = False
        self.status = "Ready"
        self.original_ref = None
        self.original_audio_pid = None
        self.capture_process = None
        self.capture_tap_process = None
        self.capture_decode_process = None
        self.helper_process = None
        self._audio_capture_backend = None
        self.relay_process = None
        self.playback_process = None
        self.http_process = None
        self._engine_runtime_api = {
            # Resolve through the controller at call time so tests and runtime
            # recovery can replace wrappers without stale bound references.
            "spawn": lambda *args, **kwargs: self._spawn(*args, **kwargs),
            "log": lambda message: self._log(message),
        }
        self.audio_engine = AudioEngine(self._engine_runtime_api)
        self.subtitle_engine = SubtitleEngine(self._engine_runtime_api)
        self._active_engine = None
        self.subtitle_dialog = None
        self.startup_dialog = None
        self.log_handle = None
        self.listeners = []
        self.timer_init_error = None
        self._pending_restart_ref = None
        self._pipeline_started_at = 0
        self._pipeline_started_steady = 0.0
        self._local_listener_wait_started_at = 0.0
        self._startup_retry_count = 0
        self._background_retry_count = 0
        self._retired_processes = []
        self.service_details = ("Unknown", "Unknown", "Unknown")
        self._start_notice_pending = False
        self._recovery_notice_shown = False
        self._last_health_log = 0.0
        self._health_ticks = None
        self._health_time = None
        self._clock_pcr = None
        self._clock_video = None
        self._connection_retry_since = 0.0
        self._connection_fallback_active = False
        self._connection_notice_shown = False
        self._connection_probe_active = False
        # Audio recovery never rebuilds the A/V timeline. OE-Alliance uses one
        # receiver-facing mixed AAC track; DreamOS retains dual-track fallback.
        self._preferred_local_audio_track = 0
        self._selected_local_audio_track = None
        self._local_audio_track_signature = None
        self._audio_fallback_active = False
        self._audio_fallback_reason = ""
        self._http_client_missing_since = 0.0
        self._source_audio_seen = False
        self._signal_waiting = False
        self._signal_wait_ref = None
        self._signal_locked_samples = 0
        self._signal_lost_samples = 0
        self._signal_unknown_samples = 0
        self._signal_notice_shown = False
        self._stream_buffer_configured = False
        self._stream_buffer_attempts = 0
        self._stream_buffer_charge = None
        self._stream_auth_blocked = False

        self.switch_timer = eTimer()
        self.restart_timer = eTimer()
        self.poll_timer = eTimer()
        self.menu_close_timer = eTimer()
        self.volume_apply_timer = eTimer()
        self.stream_buffer_timer = eTimer()
        self.signal_timer = eTimer()
        self.process_reap_timer = eTimer()
        self._menu_close_attempts = 0
        self._menu_close_requested = False
        try:
            self.switch_timer_conn = connect_timer(
                self.switch_timer, self._safe_play_local
            )
            self.restart_timer_conn = connect_timer(
                self.restart_timer, self._safe_restart_after_channel_change
            )
            self.poll_timer_conn = connect_timer(
                self.poll_timer, self._safe_poll_processes
            )
            self.menu_close_timer_conn = connect_timer(
                self.menu_close_timer, self._safe_close_parent_menu
            )
            self.volume_apply_timer_conn = connect_timer(
                self.volume_apply_timer, self._safe_apply_original_volume
            )
            self.stream_buffer_timer_conn = connect_timer(
                self.stream_buffer_timer, self._safe_configure_stream_buffer
            )
            self.signal_timer_conn = connect_timer(
                self.signal_timer, self._safe_check_channel_signal
            )
            self.process_reap_timer_conn = connect_timer(
                self.process_reap_timer, self._reap_retired_processes
            )
        except Exception as error:
            self.timer_init_error = str(error)
            self.status = "Timer initialization failed; e2dub is disabled"
            safe_log("Timer initialization failed: %s" % error)

    def add_listener(self, callback):
        if callback not in self.listeners:
            self.listeners.append(callback)
        try:
            callback(self.status)
        except Exception:
            pass

    def remove_listener(self, callback):
        try:
            self.listeners.remove(callback)
        except ValueError:
            pass

    def _set_status(self, text):
        text = native_ui_text(text)
        self.status = text
        for callback in list(self.listeners):
            try:
                callback(text)
            except Exception:
                pass

    def set_status(self, text):
        """Public entry point for screens that need to show a notice.

        Screens must not reach into the controller's private helpers; this is
        the supported way to publish a one-line message to every listener.
        """
        self._set_status(text)

    def _run_guarded(self, origin, callback):
        try:
            return callback()
        except Exception as error:
            safe_log("Unexpected error in %s: %s" % (origin, error))
            self._emergency_recover(origin)
        return None

    def _stop_timers(self, *timers):
        """Stop the given timers, tolerating a partly built controller.

        Call sites deliberately pass different subsets: a retry path keeps its
        restart timer running, and background recovery keeps the menu timer.
        Only the boilerplate is shared, never the choice of which to stop.
        """
        for timer in timers:
            try:
                timer.stop()
            except Exception:
                pass

    def _all_timers(self):
        return (
            self.switch_timer, self.restart_timer, self.poll_timer,
            self.menu_close_timer, self.volume_apply_timer,
            self.stream_buffer_timer, self.signal_timer,
            self.process_reap_timer,
        )

    def _stop_all_timers(self):
        """Stop every controller timer; for teardown paths only."""
        self._stop_timers(*self._all_timers())

    def _remove_state_files(self, include_original_ref=False):
        """Delete the helper state files this controller owns.

        ORIGINAL_REF_FILE is not a helper state file: it records the viewer's
        own service so stop() can restore it, so it is kept unless the caller
        is tearing the plugin down for good.
        """
        paths = [
            AUDIO_STATE_FILE, SUBTITLE_HELPER_STATE_FILE,
            RELAY_STATE_FILE, HTTP_STATE_FILE, SUBTITLE_STATE_FILE,
            AUDIO_INPUT_STATE_FILE, SUBTITLE_INPUT_STATE_FILE,
        ]
        if include_original_ref:
            paths.append(ORIGINAL_REF_FILE)
        for path in paths:
            try:
                if os.path.exists(path):
                    os.unlink(path)
            except Exception:
                pass

    def _safe_play_local(self):
        return self._run_guarded("switch timer", self._play_local)

    def _safe_restart_after_channel_change(self):
        return self._run_guarded(
            "channel restart timer", self._restart_after_channel_change
        )

    def _safe_poll_processes(self):
        return self._run_guarded("process poll timer", self._poll_processes)

    def _safe_configure_stream_buffer(self):
        return self._run_guarded(
            "native stream backend", self._configure_stream_buffer
        )

    def _safe_check_channel_signal(self):
        return self._run_guarded(
            "channel signal monitor", self._check_channel_signal
        )

    def _reset_stream_buffer(self):
        try:
            self.stream_buffer_timer.stop()
        except Exception:
            pass
        self._stream_buffer_configured = False
        self._stream_buffer_attempts = 0
        self._stream_buffer_charge = None

    def _configure_stream_buffer(self):
        """Wait for the native HTTP/TS service and configure its real backend."""
        if (not self.active or not self._uses_local_media_transport() or
                not self._is_local(self._current_ref())):
            return False
        self._stream_buffer_attempts += 1
        service = self.session.nav.getCurrentService()
        streamed_factory = getattr(service, "streamed", None)
        streamed = streamed_factory() if streamed_factory is not None else None
        if streamed is not None:
            if is_oe_alliance_profile():
                # OE-Alliance eDVBServicePlay fetches the HTTP transport stream
                # directly through eHttpStream.  Its published setBufferSize()
                # and getBufferCharge() methods are stubs, so treating their
                # return values as a configured time buffer would be false.
                # The bounded RAM relay already emits the delayed TS at source
                # rate; native readiness is the only condition needed here.
                self._stream_buffer_configured = True
                self._stream_buffer_charge = "oe-alliance-direct-http"
                self.stream_buffer_timer.stop()
                self._log(
                    "VU+ OE-Alliance direct eHttpStream playback is ready; "
                    "DreamOS time-buffer API intentionally skipped"
                )
                return True
            buffer_duration_ms = self._stream_buffer_duration_ms()
            result = streamed.setBufferDuration(buffer_duration_ms)
            charge_factory = getattr(streamed, "getBufferCharge", None)
            charge = list(charge_factory()) if charge_factory is not None else []
            self._stream_buffer_charge = charge
            # The exact DreamOS 4.5.1r11 implementation returns the configured
            # duration as the fifth item.  Do not reject compatible images
            # exposing fewer metrics after setBufferDuration() succeeded.
            verified = (not charge or len(charge) < 5 or
                        int(charge[4]) == buffer_duration_ms)
            if result in (None, 0) and verified:
                self._stream_buffer_configured = True
                self.stream_buffer_timer.stop()
                self._log(
                    "DreamOS eTsRemoteSource buffer configured: %dms "
                    "charge=%s" %
                    (buffer_duration_ms, charge or "unavailable")
                )
                return True
            self._log(
                "DreamOS stream buffer verification pending: result=%s "
                "charge=%s" % (result, charge)
            )
        if self._stream_buffer_attempts < LOCAL_STREAM_BUFFER_MAX_ATTEMPTS:
            self.stream_buffer_timer.start(
                LOCAL_STREAM_BUFFER_RETRY_MS, True
            )
        else:
            self._log(
                "DreamOS stream buffer API was not ready after %d attempts" %
                self._stream_buffer_attempts
            )
        return False

    def original_volume(self):
        try:
            return max(0, min(100, int(config.plugins.e2dub.audio.originalVolume.value)))
        except Exception:
            return 0

    def set_original_volume(self, value):
        """Persist the audio mix without disturbing an active video timeline.

        The FFmpeg mix graph is intentionally immutable for the lifetime of an
        AudioEngine session.  Rebuilding it just to change the original-audio
        level would restart local playback and violate the smooth-video
        invariant.  The new value is therefore used on the next engine start
        (including the next zap/recovery start) while the current session keeps
        its already-stable mix.
        """
        value = max(0, min(100, int(value)))
        setting = config.plugins.e2dub.audio.originalVolume
        setting.value = value
        try:
            config.plugins.e2dub.originalVolume.value = value
        except Exception:
            pass
        try:
            setting.save()
            configfile.save()
        except Exception as error:
            safe_log("Could not save original volume: %s" % error)
        if self.active and self.output_mode() == "audio":
            self._set_status(
                "Original volume %d%% - next audio start" % value
            )
            self._log(
                "Original volume saved at %d%%; keeping the current AudioEngine "
                "mix unchanged to avoid a video restart" % value
            )
        return value

    def _active_helper_state_file(self):
        return (SUBTITLE_HELPER_STATE_FILE
                if self.output_mode() == "subtitles" else AUDIO_STATE_FILE)

    def _active_input_state_file(self):
        return (SUBTITLE_INPUT_STATE_FILE
                if self.output_mode() == "subtitles" else AUDIO_INPUT_STATE_FILE)

    def _sync_engine_process_aliases(self):
        engine = self._active_engine
        if engine is None:
            self.capture_process = None
            self.capture_tap_process = None
            self.capture_decode_process = None
            self.helper_process = None
            self.relay_process = None
            self.playback_process = None
            self.http_process = None
            return
        self.capture_process = engine.capture_process
        self.capture_tap_process = engine.capture_tap_process
        self.capture_decode_process = engine.capture_decode_process
        self.helper_process = engine.helper_process
        self.relay_process = engine.relay_process
        self.playback_process = engine.playback_process
        self.http_process = engine.http_process

    def _clear_engine_process_refs(self):
        try:
            self.audio_engine.clear()
        except Exception:
            pass
        try:
            self.subtitle_engine.clear()
        except Exception:
            pass
        self._active_engine = None
        self._sync_engine_process_aliases()

    def _ffmpeg_supports_option(self, option, value=None):
        """Report whether this receiver's FFmpeg knows one command-line option.

        Old builds (FFmpeg 3.0 on some DreamOS images) reject an unknown switch
        during argument parsing with "Error splitting the argument list: Option
        not found" and exit before reading a single byte, which surfaces only
        as a worker that died at startup.  Probing needs no demuxer, encoder or
        input: FFmpeg parses the option first and then complains about the
        missing output, so the two failures are distinguishable by message.
        """
        cache = getattr(self, "_ffmpeg_option_cache", None)
        if cache is None:
            cache = {}
            self._ffmpeg_option_cache = cache
        if option in cache:
            return cache[option]
        supported = True
        try:
            args = [FFMPEG_PATH, "-hide_banner", option]
            if value is not None:
                args.append(str(value))
            probe = subprocess.Popen(
                args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            _out, err = probe.communicate()
            if not isinstance(err, str):
                err = err.decode("utf-8", "replace")
            lowered = err.lower()
            if ("option not found" in lowered or
                    "unrecognized option" in lowered or
                    "error splitting the argument list" in lowered):
                supported = False
        except Exception as error:
            safe_log("FFmpeg option probe failed for %s: %s" % (option, error))
        if not supported:
            safe_log("FFmpeg does not support %s; it will be omitted" % option)
        cache[option] = supported
        return supported

    def _ffmpeg_has_filter(self, name):
        """Report whether this receiver's FFmpeg ships one audio filter.

        The mix limiter is the only optional filter; a build without it must
        still start, just without the safety net, so this never raises.
        """
        cache = getattr(self, "_ffmpeg_filter_cache", None)
        if cache is None:
            cache = {}
            self._ffmpeg_filter_cache = cache
        if name in cache:
            return cache[name]
        present = False
        try:
            probe = subprocess.Popen(
                [FFMPEG_PATH, "-hide_banner", "-filters"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            out, _err = probe.communicate()
            if not isinstance(out, str):
                out = out.decode("utf-8", "replace")
            for line in out.splitlines():
                fields = line.split()
                # "  T.. alimiter  A->A  Audio lookahead limiter."
                if len(fields) > 1 and fields[1] == name:
                    present = True
                    break
        except Exception as error:
            safe_log("FFmpeg filter probe failed for %s: %s" % (name, error))
        if not present:
            safe_log("FFmpeg has no %s filter; mix limiting is unavailable"
                     % name)
        cache[name] = present
        return present

    def _engine_context(self, source_url, audio_stream, capture_backend,
                        target_language, original_volume, audio_fixed_delay,
                        audio_sync_correction):
        return {
            "ffmpeg_path": FFMPEG_PATH,
            "supports_max_muxing_queue": self._ffmpeg_supports_option(
                "-max_muxing_queue_size", 256
            ),
            "has_mix_limiter": self._ffmpeg_has_filter("alimiter"),
            "source_url": source_url,
            "audio_stream": audio_stream,
            "capture_backend": capture_backend,
            "target_language": target_language,
            "original_volume": original_volume,
            "fixed_delay": audio_fixed_delay,
            "audio_sync_correction": audio_sync_correction,
            "worker_python": python_worker_executable(),
            "key_file": api_key_file(),
            "audio_helper": AUDIO_HELPER,
            "subtitle_helper": SUBTITLE_HELPER,
            "dvb_audio_tap": DVB_AUDIO_TAP,
            "audio_pid": self.original_audio_pid,
            "pmt_pid": self._current_pmt_pid(),
            "video_pid": self._current_video_pid(),
            "pcr_pid": self._current_pcr_pid(),
            "relay": RELAY,
            "http_relay": HTTP_RELAY,
            "relay_state_file": RELAY_STATE_FILE,
            "http_state_file": HTTP_STATE_FILE,
            "dub_udp_port": DUB_UDP_PORT,
            "live_ts_udp_port": LIVE_TS_UDP_PORT,
            "http_port": UDP_PORT,
            "local_service_id": LOCAL_SERVICE_ID,
            "local_tsid": LOCAL_TRANSPORT_STREAM_ID,
            "local_onid": LOCAL_ORIGINAL_NETWORK_ID,
            "translated_audio_pid": LOCAL_TRANSLATED_AUDIO_PID,
            "original_audio_pid": LOCAL_ORIGINAL_AUDIO_PID,
            "is_oe_alliance": is_oe_alliance_profile(),
            "subtitle_fixed_delay": self.subtitle_fixed_delay(),
            "subtitle_relay_delay": self._subtitle_relay_delay(),
            "subtitle_native_buffer_ms": (
                self._stream_buffer_duration_ms()
                if self._uses_delayed_subtitle_transport() else 0
            ),
            "subtitle_line_chars": self.subtitle_line_budget(),
            "subtitle_av_delay": (self.subtitle_fixed_delay()
                                  if self._uses_delayed_subtitle_transport()
                                  else 0.0),
        }

    def subtitle_line_budget(self):
        """Characters that fit one overlay line at the selected font size.

        The overlay renders with wrapping disabled, so the helper must not
        produce a line wider than the window: enigma2 would otherwise have to
        break it after fribidi has already reordered it, and the fragment
        appears detached at the opposite edge.  The budget is measured for the
        64 px face and scaled, so every font size stays usable.
        """
        try:
            points = int(SUBTITLE_FONT_SIZES[self.subtitle_font_size()][1])
        except Exception:
            points = SUBTITLE_LINE_BUDGET_REFERENCE_POINTS
        if points <= 0:
            points = SUBTITLE_LINE_BUDGET_REFERENCE_POINTS
        budget = int(
            SUBTITLE_LINE_BUDGET_AT_REFERENCE *
            SUBTITLE_LINE_BUDGET_REFERENCE_POINTS / float(points)
        )
        return max(24, min(96, budget))

    def output_mode(self):
        try:
            value = str(config.plugins.e2dub.outputMode.value)
        except Exception:
            value = "audio"
        return value if value in ("audio", "subtitles") else "audio"

    def subtitle_fixed_delay(self):
        """Return the selected DreamOS viewer A/V delay for subtitles."""
        try:
            value = str(config.plugins.e2dub.subtitle.avDelay.value)
        except Exception:
            value = SUBTITLE_AV_DELAY_DEFAULT
        if value not in SUBTITLE_AV_DELAY_CHOICES:
            value = SUBTITLE_AV_DELAY_DEFAULT
        return float(value)

    def adjust_subtitle_av_delay(self, direction):
        """Adjust the fixed viewer delay in safe 100 ms steps."""
        setting = config.plugins.e2dub.subtitle.avDelay
        try:
            current = str(setting.value)
        except Exception:
            current = SUBTITLE_AV_DELAY_DEFAULT
        if current not in SUBTITLE_AV_DELAY_CHOICES:
            current = SUBTITLE_AV_DELAY_DEFAULT
        index = SUBTITLE_AV_DELAY_CHOICES.index(current)
        index = max(0, min(len(SUBTITLE_AV_DELAY_CHOICES) - 1,
                           index + int(direction)))
        setting.value = SUBTITLE_AV_DELAY_CHOICES[index]
        try:
            setting.save()
            configfile.save()
        except Exception as error:
            safe_log("Could not save subtitle A/V delay: %s" % error)
        return float(setting.value)

    def _uses_delayed_subtitle_transport(self):
        """DreamOS-only selected A/V delay; OE subtitles remain overlay-only."""
        return (self.output_mode() == "subtitles" and
                not is_oe_alliance_profile() and
                self.subtitle_fixed_delay() > 0.0)

    def _uses_local_media_transport(self):
        """Return whether Enigma2 is playing E2Dub's bounded local TS."""
        return (self.output_mode() == "audio" or
                self._uses_delayed_subtitle_transport())

    def _stream_buffer_duration_ms(self):
        """Return the mode-specific native HTTP/TS jitter reservoir."""
        if self._uses_delayed_subtitle_transport():
            return min(SUBTITLE_STREAM_BUFFER_DURATION_MS,
                       int(round(self.subtitle_fixed_delay() * 1000.0)))
        return LOCAL_STREAM_BUFFER_DURATION_MS

    def _subtitle_relay_delay(self):
        """Keep total subtitle A/V delay equal to the selected target."""
        if not self._uses_delayed_subtitle_transport():
            return 0.0
        native = min(
            self.subtitle_fixed_delay(),
            SUBTITLE_STREAM_BUFFER_DURATION_MS / 1000.0,
        )
        return max(0.0, self.subtitle_fixed_delay() - native)

    def set_output_mode(self, value):
        value = "subtitles" if value == "subtitles" else "audio"
        setting = config.plugins.e2dub.outputMode
        setting.value = value
        try:
            setting.save()
            configfile.save()
        except Exception as error:
            safe_log("Could not save output mode: %s" % error)
        if value == "audio":
            self._hide_subtitles()
        if self.active:
            self._set_status("Changing mode...")
            self.volume_apply_timer.stop()
            self.volume_apply_timer.start(200, True)
        return value

    def audio_language(self):
        try:
            value = str(config.plugins.e2dub.audio.language.value)
        except Exception:
            value = "fa"
        return value if value in ("fa", "ar") else "fa"

    def subtitle_language(self):
        try:
            value = str(config.plugins.e2dub.subtitle.language.value)
        except Exception:
            value = "fa"
        return value if value in ("fa", "ar") else "fa"

    def target_language(self):
        return (self.subtitle_language() if self.output_mode() == "subtitles"
                else self.audio_language())

    def target_language_name(self):
        return "Arabic" if self.target_language() == "ar" else "Persian"

    def set_target_language(self, value):
        value = "ar" if value == "ar" else "fa"
        setting = (config.plugins.e2dub.subtitle.language
                   if self.output_mode() == "subtitles"
                   else config.plugins.e2dub.audio.language)
        setting.value = value
        try:
            # Keep the old flat setting as a migration breadcrumb only.
            config.plugins.e2dub.targetLanguage.value = value
        except Exception:
            pass
        try:
            setting.save()
            configfile.save()
        except Exception as error:
            safe_log("Could not save target language: %s" % error)
        return value

    def _sync_correction_setting(self, mode):
        if mode not in ("audio", "subtitles"):
            raise ValueError("Unknown synchronization mode: %s" % mode)
        if mode == "subtitles":
            return (config.plugins.e2dub.subtitle.syncCorrection,
                    SUBTITLE_SYNC_CORRECTION_CHOICES)
        return (config.plugins.e2dub.audio.syncCorrection,
                AUDIO_SYNC_CORRECTION_CHOICES)

    def sync_correction(self, mode):
        setting, choices = self._sync_correction_setting(mode)
        try:
            value = str(setting.value)
        except Exception:
            value = "0.00"
        if value not in choices:
            value = "0.00"
        return float(value)

    def audio_fixed_delay(self):
        """Minimum startup A/V delay; the relay selects and freezes the final delay."""
        return float(AUDIO_SYNC_DELAY_SECONDS)

    def sync_delay(self, mode):
        self._sync_correction_setting(mode)
        if mode == "subtitles":
            # This accessor remains the *manual overlay correction*. The fixed
            # DreamOS viewer delay is independent and never changes when
            # the user nudges subtitle Sync. Negative correction is still
            # best-effort because text cannot appear before Gemini returns it.
            return self.sync_correction(mode)
        # Compatibility accessor: this is the transport delay only.  The Audio
        # Sync correction is applied inside the translated-PCM timeline.
        return self.audio_fixed_delay()

    def subtitle_overlay_delay(self):
        """Apply manual subtitle correction only to the text overlay clock."""
        # A negative value is best-effort: it advances an event only when its
        # monotonic deadline is still in the future, otherwise it displays as
        # soon as Gemini has supplied the complete phrase.
        return self.sync_correction("subtitles")

    def adjust_sync_delay(self, direction, mode):
        setting, choices = self._sync_correction_setting(mode)
        if mode == "subtitles" and is_oe_alliance_profile():
            # Live DVB playback cannot show text before it is available.
            choices = choices[choices.index("0.00"):]
        try:
            current = str(setting.value)
        except Exception:
            current = "0.00"
        if current not in choices:
            current = "0.00"
        index = choices.index(current)
        index = max(0, min(len(choices) - 1,
                           index + int(direction)))
        setting.value = choices[index]
        try:
            setting.save()
            configfile.save()
        except Exception as error:
            safe_log("Could not save sync delay: %s" % error)
        return float(setting.value)

    def subtitle_color(self):
        try:
            value = str(config.plugins.e2dub.subtitle.color.value)
        except Exception:
            value = "yellow"
        return value if value in SUBTITLE_COLORS else "yellow"

    def cycle_subtitle_color(self, direction=1):
        current = self.subtitle_color()
        index = SUBTITLE_COLOR_ORDER.index(current)
        value = SUBTITLE_COLOR_ORDER[
            (index + int(direction)) % len(SUBTITLE_COLOR_ORDER)
        ]
        setting = config.plugins.e2dub.subtitle.color
        setting.value = value
        try:
            setting.save()
            configfile.save()
        except Exception as error:
            safe_log("Could not save subtitle color: %s" % error)
        if self.subtitle_dialog is not None:
            try:
                self.subtitle_dialog.apply_color()
            except Exception as error:
                safe_log("Could not apply subtitle color: %s" % error)
        return value

    def subtitle_font_size(self):
        try:
            value = str(config.plugins.e2dub.subtitle.fontSize.value)
        except Exception:
            value = "large"
        if value not in SUBTITLE_FONT_SIZES:
            value = "large"
        return value

    def cycle_subtitle_font_size(self, direction=1):
        current = self.subtitle_font_size()
        index = SUBTITLE_FONT_SIZE_ORDER.index(current)
        value = SUBTITLE_FONT_SIZE_ORDER[
            (index + int(direction)) % len(SUBTITLE_FONT_SIZE_ORDER)
        ]
        setting = config.plugins.e2dub.subtitle.fontSize
        setting.value = value
        try:
            setting.save()
            configfile.save()
        except Exception as error:
            safe_log("Could not save subtitle font size: %s" % error)
        if self.subtitle_dialog is not None:
            try:
                self.subtitle_dialog.apply_font_size()
            except Exception as error:
                safe_log("Could not apply subtitle font size: %s" % error)
        return value

    def subtitle_font(self):
        try:
            value = str(config.plugins.e2dub.subtitle.font.value)
        except Exception:
            value = SUBTITLE_FONT_DEFAULT
        # A configuration saved before Font 1 was withdrawn still names it.
        return value if value in FONT_OPTIONS else SUBTITLE_FONT_DEFAULT

    def cycle_subtitle_font(self, direction=1):
        current = self.subtitle_font()
        index = SUBTITLE_FONT_ORDER.index(current)
        value = SUBTITLE_FONT_ORDER[
            (index + int(direction)) % len(SUBTITLE_FONT_ORDER)
        ]
        setting = config.plugins.e2dub.subtitle.font
        setting.value = value
        try:
            setting.save()
            configfile.save()
        except Exception as error:
            safe_log("Could not save subtitle font: %s" % error)
        if self.subtitle_dialog is not None:
            try:
                self.subtitle_dialog.apply_font()
            except Exception as error:
                safe_log("Could not apply subtitle font: %s" % error)
        return value

    def subtitle_position(self):
        """Return subtitle placement as a percentage of vertical travel."""
        try:
            value = int(config.plugins.e2dub.subtitle.position.value)
        except Exception:
            return SUBTITLE_POSITION_DEFAULT
        return max(SUBTITLE_POSITION_MIN, min(SUBTITLE_POSITION_MAX, value))

    def cycle_subtitle_position(self, direction=1):
        value = self.subtitle_position() + int(direction)
        value = max(SUBTITLE_POSITION_MIN, min(SUBTITLE_POSITION_MAX, value))
        setting = config.plugins.e2dub.subtitle.position
        setting.value = value
        try:
            setting.save()
            configfile.save()
        except Exception as error:
            safe_log("Could not save subtitle position: %s" % error)
        if self.subtitle_dialog is not None:
            try:
                self.subtitle_dialog.apply_position()
            except Exception as error:
                safe_log("Could not apply subtitle position: %s" % error)
        return value

    def subtitle_background_opacity(self):
        try:
            value = int(config.plugins.e2dub.subtitle.backgroundOpacity.value)
        except Exception:
            value = 45
        return max(0, min(100, value))

    def adjust_subtitle_background_opacity(self, change):
        value = self.subtitle_background_opacity() + int(change)
        value = max(0, min(100, value))
        setting = config.plugins.e2dub.subtitle.backgroundOpacity
        setting.value = value
        try:
            setting.save()
            configfile.save()
        except Exception as error:
            safe_log("Could not save subtitle background: %s" % error)
        if self.subtitle_dialog is not None:
            try:
                self.subtitle_dialog.apply_background()
            except Exception as error:
                safe_log("Could not apply subtitle background: %s" % error)
        return value

    def _show_subtitles(self):
        if self.output_mode() != "subtitles":
            return
        try:
            if self.subtitle_dialog is None:
                overlay_class = (
                    E2DubSubtitleOverlay if register_subtitle_fonts()
                    else E2DubSubtitleCompatOverlay
                )
                self.subtitle_dialog = self.session.instantiateDialog(
                    overlay_class
                )
            self.subtitle_dialog.show()
        except Exception as error:
            self._log("Could not show translated subtitle overlay: %s" % error)

    def _hide_subtitles(self):
        dialog = self.subtitle_dialog
        self.subtitle_dialog = None
        if dialog is None:
            return
        try:
            dialog.hide()
        except Exception:
            pass
        try:
            self.session.deleteDialog(dialog)
        except Exception:
            pass

    def _safe_apply_original_volume(self):
        return self._run_guarded(
            "original volume apply", self._apply_original_volume
        )

    def _apply_original_volume(self):
        if not self.active or self.original_ref is None:
            return
        ref = self.original_ref
        self._log(
            "Applying pipeline settings (original volume=%s mode=%s)" %
            (self.original_volume(), self.output_mode())
        )
        self.switching = True
        self.switch_timer.stop()
        self.poll_timer.stop()
        current = self._current_ref()
        if current is not None and self._is_local(current):
            self.session.nav.playService(ref)
        self.active = False
        self._cleanup_processes()
        self._startup_retry_count = 0
        if not self._request_pipeline_start(ref):
            raise RuntimeError("Could not restart pipeline for volume change")

    def request_close_parent_menus(self):
        """Close parent menus through Enigma2's normal Screen.close path."""
        self._menu_close_attempts = 0
        self._menu_close_requested = True
        try:
            self.menu_close_timer.stop()
            self.menu_close_timer.start(100, True)
        except Exception as error:
            safe_log("Could not schedule parent menu close: %s" % error)

    def _safe_close_parent_menu(self):
        """Best-effort UI cleanup; a UI error must never stop translation."""
        try:
            self._close_parent_menu()
        except Exception as error:
            safe_log("Could not close parent menu safely: %s" % error)

    def _close_parent_menu(self):
        self._menu_close_attempts += 1
        dialog = getattr(self.session, "current_dialog", None)
        if dialog is None:
            self._menu_close_requested = False
            return
        # UI readiness must not query Timeshift. This callback can run
        # frequently while parent menus are closing, before either engine owns
        # its eventual local media transport.
        if dialog.__class__.__name__ == "InfoBar":
            self._menu_close_requested = False
            return
        name = dialog.__class__.__name__
        if dialog is self.startup_dialog or name == "MessageBox":
            if self._menu_close_attempts < 80:
                self.menu_close_timer.start(200, True)
            return
        if name in ("E2DubScreen", "E2DubCompatScreen"):
            if self._menu_close_attempts < 80:
                self.menu_close_timer.start(100, True)
            return
        is_parent_menu = (
            name in ("PluginBrowser", "Menu", "MainMenu") or
            "PluginBrowser" in name or name.endswith("Menu")
        )
        if not is_parent_menu:
            if self._menu_close_attempts < 80:
                self.menu_close_timer.start(200, True)
            return
        dialog.close()
        if self._menu_close_attempts < 80:
            self.menu_close_timer.start(150, True)

    def _tv_ui_ready(self):
        """Return True only after modal/plugin menus have yielded to InfoBar.

        This is a pure UI check. It must never query Timeshift because subtitle
        mode leaves the live DVB service and all playback controls untouched.
        """
        dialog = getattr(self.session, "current_dialog", None)
        if dialog is None:
            return True
        return dialog.__class__.__name__ == "InfoBar"

    def _ensure_tv_ui_ready(self):
        if self._tv_ui_ready():
            self._menu_close_requested = False
            return True
        self._close_startup_wait()
        if not self._menu_close_requested:
            self.request_close_parent_menus()
        self._set_status("Closing menus...")
        return False

    def _emergency_recover(self, origin):
        self.enabled = False
        self.active = False
        self.switching = True
        self._stop_all_timers()
        try:
            self._cleanup_processes()
        except Exception as error:
            safe_log("Emergency process cleanup failed: %s" % error)
        self._hide_subtitles()
        self._close_startup_wait()
        try:
            current = self._current_ref()
            if self.original_ref is not None and (current is None or self._is_local(current)):
                self.session.nav.playService(self.original_ref)
        except Exception as error:
            safe_log("Emergency service restore failed: %s" % error)
        self.switching = False
        self._set_status("Stopped - error")
        try:
            self.session.open(
                MessageBox,
                "e2dub stopped safely. Check %s" % LOG_FILE,
                MessageBox.TYPE_ERROR,
            )
        except Exception:
            pass

    def _log(self, message):
        try:
            if self.log_handle is None:
                self._open_log()
            self._enforce_log_limit()
            stamp = time.strftime("%Y-%m-%d %H:%M:%S")
            line = "%s [plugin] %s\n" % (stamp, message)
            self.log_handle.write(line.encode("utf-8"))
            self.log_handle.flush()
        except Exception:
            pass

    def _open_log(self):
        try:
            if (os.path.exists(LOG_FILE) and
                    os.path.getsize(LOG_FILE) > LOG_MAX_BYTES):
                os.unlink(LOG_FILE)
        except Exception:
            pass
        self.log_handle = open(LOG_FILE, "ab", 0)

    def _enforce_log_limit(self):
        """Hard-cap the shared log inode used by all child processes.

        Children inherit this descriptor, so rotating by pathname would leave
        them writing to an unlinked multi-megabyte inode. Truncating and
        rewinding the shared descriptor keeps both visible and hidden storage
        bounded without restarting a healthy pipeline.
        """
        if self.log_handle is None:
            return False
        try:
            descriptor = self.log_handle.fileno()
            if os.fstat(descriptor).st_size <= LOG_MAX_BYTES:
                return False
            os.ftruncate(descriptor, 0)
            os.lseek(descriptor, 0, os.SEEK_SET)
            marker = (
                "%s [plugin] Log limit reached; older diagnostics cleared\n" %
                time.strftime("%Y-%m-%d %H:%M:%S")
            )
            self.log_handle.write(marker.encode("utf-8"))
            self.log_handle.flush()
            return True
        except Exception:
            return False

    def _current_ref(self):
        try:
            return self.session.nav.getCurrentlyPlayingServiceReference()
        except Exception:
            return None

    def _frontend_signal_snapshot(self, ref=None):
        """Return a conservative DVB signal state before starting Gemini.

        Missing RF metrics remain unknown because several drivers do not
        expose them.  An explicitly reported zero across every available
        quality metric is different: it is a hard no-signal result even when
        a stale driver lock flag still says ``locked``.
        """
        ref = ref or self._current_ref()
        try:
            path = ref.getPath() if ref is not None else ""
            if path:
                return "stream", {"path": True}
        except Exception:
            pass
        try:
            service = self.session.nav.getCurrentService()
            frontend_factory = getattr(service, "frontendInfo", None)
            frontend = (frontend_factory()
                        if frontend_factory is not None else None)
            if frontend is None:
                return "unknown", {}
            try:
                data = frontend.getAll(True)
            except TypeError:
                data = frontend.getAll(False)
            if not isinstance(data, dict):
                return "unknown", {}
        except Exception as error:
            self._log("Could not read tuner signal: %s" % error)
            return "unknown", {}

        state_text = str(data.get("tuner_state", "")).strip().lower()
        lock_value = data.get("tuner_locked")
        if isinstance(lock_value, str):
            lowered = lock_value.strip().lower()
            if lowered in ("true", "yes", "on", "locked", "1"):
                lock_value = True
            elif lowered in ("false", "no", "off", "unlocked", "0"):
                lock_value = False
            else:
                lock_value = None
        elif lock_value is not None:
            if lock_value == 1:
                lock_value = True
            elif lock_value == 0:
                lock_value = False
            else:
                lock_value = None

        quality_values = []
        for key in ("tuner_signal_quality", "tuner_signal_quality_db"):
            raw_quality = data.get(key)
            if raw_quality is None or raw_quality == "":
                continue
            try:
                quality_values.append(float(raw_quality))
            except (TypeError, ValueError):
                pass
        explicit_zero_signal = (
            bool(quality_values) and
            all(value <= 0.0 for value in quality_values)
        )

        if explicit_zero_signal:
            result = "unlocked"
        elif lock_value is True or state_text in ("locked", "lock"):
            result = "locked"
        elif lock_value is False or state_text in (
                "failed", "lostlock", "lost lock", "unlocked", "idle"):
            result = "unlocked"
        else:
            result = "unknown"
        return result, {
            "locked": lock_value,
            "state": state_text or "unknown",
            "quality": data.get("tuner_signal_quality"),
            "quality_db": data.get("tuner_signal_quality_db"),
            "ber": data.get("tuner_bit_error_rate"),
            "explicit_zero": explicit_zero_signal,
        }

    def _log_signal_snapshot(self, prefix, state, data):
        self._log(
            "%s: result=%s lock=%s state=%s quality=%s quality_db=%s "
            "ber=%s explicit_zero=%s" %
            (prefix, state, data.get("locked"), data.get("state"),
             data.get("quality"), data.get("quality_db"), data.get("ber"),
             data.get("explicit_zero"))
        )

    def _begin_signal_wait(self, ref, state=None, data=None):
        self.active = False
        self.switching = False
        self._signal_waiting = True
        self._signal_wait_ref = ref
        self._signal_locked_samples = 0
        self._signal_lost_samples = 1 if state == "unlocked" else 0
        self._signal_unknown_samples = 0
        self._source_audio_seen = False
        if state is not None:
            self._log_signal_snapshot("Translation held for tuner signal", state,
                                      data or {})
        self._set_status("Checking Signal...")
        self.signal_timer.stop()
        self.signal_timer.start(SIGNAL_POLL_MS, False)
        self.poll_timer.start(2000, False)
        return True

    def _request_pipeline_start(self, ref):
        # SubtitleEngine is observational only. It must never gate or repair
        # the live DVB service based on RF telemetry. If passive audio capture
        # cannot start, subtitles fail/retry while TV picture/audio continue.
        if (self.output_mode() == "subtitles" and
                not self._uses_delayed_subtitle_transport()):
            self._signal_waiting = False
            self._signal_wait_ref = None
            self.signal_timer.stop()
            return self._start_pipeline(ref)
        state, data = self._frontend_signal_snapshot(ref)
        self._log_signal_snapshot("Preflight tuner signal", state, data)
        if state == "unlocked":
            return self._begin_signal_wait(ref, state, data)
        # Unknown frontend telemetry and IPTV are allowed into the local media
        # preflight.  e2dub_helper will not contact Gemini until real PCM has
        # arrived, so a lying/missing driver still cannot waste translation.
        self._signal_waiting = False
        self._signal_wait_ref = None
        self.signal_timer.stop()
        return self._start_pipeline(ref)

    def _check_channel_signal(self):
        if not self.enabled or not self._signal_waiting:
            self.signal_timer.stop()
            return
        current = self._current_ref()
        if current is not None and not self._is_local(current):
            if (self._signal_wait_ref is None or
                    not self._same_ref(current, self._signal_wait_ref)):
                self._log("Signal wait follows new service: %s" %
                          current.toString())
                self.original_ref = current
                self._signal_wait_ref = current
                self.original_audio_pid = None
                self._signal_locked_samples = 0
                self._signal_lost_samples = 0
                self._signal_unknown_samples = 0
                self._signal_notice_shown = False
        ref = self._signal_wait_ref or self.original_ref
        if ref is None:
            return
        state, data = self._frontend_signal_snapshot(ref)
        if state == "locked":
            self._signal_lost_samples = 0
            self._signal_unknown_samples = 0
            self._signal_locked_samples += 1
            if self._signal_locked_samples < SIGNAL_LOCK_CONFIRMATIONS:
                return
            self._log_signal_snapshot("Stable tuner signal acquired", state,
                                      data)
            self.signal_timer.stop()
            self._signal_waiting = False
            self._signal_wait_ref = None
            self._signal_notice_shown = False
            self.original_audio_pid = self._current_audio_pid()
            self._capture_service_details(ref)
            if self._connection_fallback_active:
                self._start_connection_probe()
                self.poll_timer.start(2000, False)
            elif not self._start_pipeline(ref):
                self._schedule_background_recovery(
                    "Pipeline could not start after signal lock"
                )
            return
        if state in ("stream", "unknown"):
            if state == "unknown":
                self._signal_unknown_samples += 1
                if self._signal_unknown_samples < SIGNAL_UNKNOWN_CONFIRMATIONS:
                    return
            # The PCM gate is authoritative when no portable RF metric exists.
            self._log_signal_snapshot("Using guarded media preflight", state,
                                      data)
            self.signal_timer.stop()
            self._signal_waiting = False
            self._signal_wait_ref = None
            if not self._start_pipeline(ref):
                self._schedule_background_recovery(
                    "Guarded media preflight could not start"
                )
            return
        self._signal_locked_samples = 0
        self._signal_unknown_samples = 0
        self._signal_lost_samples += 1
        if self._signal_lost_samples < SIGNAL_LOSS_CONFIRMATIONS:
            return
        self._set_status("No Signal")
        if not self._signal_notice_shown:
            self._signal_notice_shown = True
            self._log_signal_snapshot("No channel signal confirmed", state,
                                      data)
            self._notify("No Signal", timeout=4)

    def _handle_source_audio_loss(self, detail):
        self._log("Live channel media unavailable: %s" % detail)

        if self.output_mode() == "subtitles":
            # Subtitle capture is disposable. Never stop/restart/seek/play the
            # television service to recover translation. Kill only E2Dub's
            # tap/decoder/helper and retry after refreshing the active PID.
            self._stop_timers(
                self.switch_timer, self.restart_timer,
                self.volume_apply_timer, self.stream_buffer_timer,
                self.signal_timer,
            )
            self.active = False
            self.switching = False
            self._cleanup_processes()
            self._clear_stale_subtitle()
            self.original_audio_pid = None
            self._pending_restart_ref = self.original_ref
            self._set_status("Waiting for Audio...")
            if self.enabled:
                self.poll_timer.start(2000, False)
                self.restart_timer.start(1500, True)
            return

        # AudioEngine owns a local delayed service, so its existing recovery
        # is allowed to restore the original DVB service before retrying.
        self._stop_timers(
            self.switch_timer, self.restart_timer,
            self.volume_apply_timer, self.stream_buffer_timer,
        )
        self._cleanup_processes()
        self._hide_subtitles()
        self._clear_stale_subtitle()
        self._close_startup_wait()
        self.original_audio_pid = None
        current = self._current_ref()
        if self.original_ref is not None and (
                current is None or self._is_local(current)):
            try:
                self.session.nav.playService(self.original_ref)
            except Exception as error:
                self._log("Could not restore service after media loss: %s" %
                          error)
        self._begin_signal_wait(self.original_ref)

    def _monitor_source_audio(self):
        if not self.active or self._connection_probe_active:
            return
        now = steady_time()
        state = self._read_state_file(self._active_input_state_file())
        try:
            updated = float(state.get("updated_monotonic", 0.0))
        except Exception:
            updated = 0.0
        try:
            signal_updated = float(
                state.get("signal_updated_monotonic", 0.0)
            )
        except Exception:
            signal_updated = 0.0
        transport_age = (max(0.0, now - updated)
                         if updated > 0.0 else float("inf"))
        signal_age = (max(0.0, now - signal_updated)
                      if signal_updated > 0.0 else float("inf"))
        if signal_age <= SOURCE_AUDIO_STALL_SECONDS:
            self._source_audio_seen = True
            return
        if not self._source_audio_seen:
            if (now - self._pipeline_started_steady <
                    SOURCE_AUDIO_START_TIMEOUT_SECONDS):
                return
            self._handle_source_audio_loss(
                "no source PCM within %.1fs" %
                SOURCE_AUDIO_START_TIMEOUT_SECONDS
            )
            return
        if (state.get("state") == "stopped" or
                transport_age >= SOURCE_AUDIO_STALL_SECONDS):
            self._handle_source_audio_loss(
                "source PCM stopped for %.1fs" % SOURCE_AUDIO_STALL_SECONDS
            )
            return
        # Once real source audio has been seen, fresh silent PCM is a valid
        # programme pause. Only transport loss (above) warrants a restart.

    def _capture_service_details(self, ref):
        name = "Unknown"
        frequency = "Unknown"
        satellite = "Unknown"
        try:
            service = self.session.nav.getCurrentService()
            info = service.info() if service is not None else None
            if info is not None:
                candidate = info.getName()
                if candidate:
                    name = candidate
                data = info.getInfoObject(iServiceInformation.sTransponderData)
                if isinstance(data, dict):
                    frequency = format_frequency(data.get("frequency"))
                    orbital = data.get("orbital_position")
                    if orbital is not None:
                        if nimmanager is not None:
                            try:
                                candidate = nimmanager.getSatName(int(orbital))
                                if candidate:
                                    satellite = candidate
                            except Exception:
                                pass
                        if satellite == "Unknown":
                            satellite = format_orbital_position(orbital)
        except Exception as error:
            self._log("Could not read service details: %s" % error)
        if name == "Unknown" and ref is not None:
            try:
                candidate = ref.getName()
                if candidate:
                    name = candidate
            except Exception:
                pass
        self.service_details = tuple(
            native_ui_text(value) for value in (name, frequency, satellite)
        )

    def _current_audio_pid(self):
        """Return the PID selected by Enigma2 instead of guessing 0:a:0."""
        try:
            service = self.session.nav.getCurrentService()
            tracks = service.audioTracks() if service is not None else None
            if tracks is None:
                return None
            current = int(tracks.getCurrentTrack())
            if current < 0:
                return None
            track_info = tracks.getTrackInfo(current)
            pid = int(track_info.getPID())
            if 0 < pid < 8192:
                return pid
        except Exception as error:
            self._log("Could not read active audio PID: %s" % error)
        return None

    def _current_pmt_pid(self):
        """Return the PMT PID for the currently playing DVB service."""
        try:
            service = self.session.nav.getCurrentService()
            info = service.info() if service is not None else None
            if info is None:
                return None
            pid = int(info.getInfo(iServiceInformation.sPMTPID))
            if 0 < pid < 8192:
                return pid
        except Exception as error:
            self._log("Could not read active PMT PID: %s" % error)
        return None

    def _current_video_pid(self):
        """Return the active service video PID without opening streamproxy."""
        try:
            key = getattr(iServiceInformation, "sVideoPID", None)
            if key is None:
                return None
            service = self.session.nav.getCurrentService()
            info = service.info() if service is not None else None
            if info is None:
                return None
            pid = int(info.getInfo(key))
            if 0 < pid < 8192:
                return pid
        except Exception as error:
            self._log("Could not read active video PID: %s" % error)
        return None

    def _current_pcr_pid(self):
        """Return PCR PID when exposed by the image; otherwise use video PID."""
        try:
            key = getattr(iServiceInformation, "sPCRPID", None)
            if key is not None:
                service = self.session.nav.getCurrentService()
                info = service.info() if service is not None else None
                if info is not None:
                    pid = int(info.getInfo(key))
                    if 0 < pid < 8192:
                        return pid
        except Exception as error:
            self._log("Could not read active PCR PID: %s" % error)
        return self._current_video_pid()

    def _notify(self, text, timeout=3):
        try:
            info_type = getattr(MessageBox, "TYPE_INFO", MessageBox.TYPE_ERROR)
            self.session.open(
                MessageBox, native_ui_text(text), info_type, timeout=timeout
            )
        except Exception as error:
            safe_log("Notification failed: %s" % error)

    def _show_startup_wait(self):
        """Keep one wait notice open until the local service is ready."""
        if self.startup_dialog is not None:
            return
        try:
            info_type = getattr(MessageBox, "TYPE_INFO", MessageBox.TYPE_ERROR)
            self.startup_dialog = self.session.open(
                MessageBox,
                native_ui_text("Preparing translation..."),
                info_type,
                timeout=30,
            )
        except Exception as error:
            safe_log("Startup notification failed: %s" % error)

    def _close_startup_wait(self):
        dialog = self.startup_dialog
        self.startup_dialog = None
        if dialog is None:
            return
        try:
            dialog.close()
        except Exception:
            pass

    def _infobar_timeshift(self):
        """Return InfoBar and its current Timeshift interface, if available.

        E2Dub never owns Timeshift. This lookup exists only to stop an already
        active user/image Timeshift before AudioEngine or delayed DreamOS
        subtitles replace the service with their fixed local stream.
        """
        try:
            # Lazy import: only AudioEngine conflict cleanup needs InfoBar.
            from Screens.InfoBar import InfoBar as _InfoBar
            infobar = _InfoBar.instance
            service = self.session.nav.getCurrentService()
            timeshift = service.timeshift() if service is not None else None
            return infobar, service, timeshift
        except Exception as error:
            self._log("Timeshift conflict lookup failed: %s" % error)
            return None, None, None

    def _update_infobar_timeshift_state(self, infobar):
        if infobar is None:
            return
        try:
            callback = getattr(
                infobar, "_InfoBarTimeshift__seekableStatusChanged", None
            )
            if callback is not None:
                callback()
        except Exception as error:
            self._log("Could not refresh Timeshift UI state: %s" % error)

    def _timeshift_is_enabled(self, infobar, timeshift):
        for owner, name in (
                (timeshift, "isTimeshiftEnabled"),
                (infobar, "timeshiftEnabled"),
                (timeshift, "isTimeshiftActive")):
            try:
                value = getattr(owner, name, None)
                if callable(value):
                    value = value()
                if value:
                    return True
            except Exception:
                pass
        return bool(getattr(infobar, "timeshift_enabled", False))

    def _set_legacy_timeshift_flag(self, infobar, value):
        if infobar is not None and hasattr(infobar, "timeshift_enabled"):
            try:
                infobar.timeshift_enabled = 1 if value else 0
            except Exception:
                pass

    def _stop_conflicting_timeshift(self, reason):
        """Stop only a pre-existing user/image Timeshift before local playback.

        This is service-conflict cleanup, not synchronization. E2Dub itself
        never starts, seeks, or controls Timeshift for either mode.
        """
        infobar, _service, timeshift = self._infobar_timeshift()
        if infobar is None or timeshift is None:
            return False
        try:
            if not self._timeshift_is_enabled(infobar, timeshift):
                return False
            timeshift.stopTimeshift()
            self._set_legacy_timeshift_flag(infobar, False)
            self._update_infobar_timeshift_state(infobar)
            self._log("Stopped conflicting user Timeshift before %s" % reason)
            return True
        except Exception as error:
            self._log(
                "Could not stop conflicting Timeshift before %s: %s" %
                (reason, error)
            )
            return False

    def _start_subtitle_overlay(self, status):
        self._close_startup_wait()
        self.switching = False
        self._startup_retry_count = 0
        self._recovery_notice_shown = False
        self._show_subtitles()
        self._set_status(status)

    def _is_local(self, ref):
        if ref is None:
            return False
        try:
            return str(UDP_PORT) in ref.toString()
        except Exception:
            return False

    def start(self):
        if self.active:
            return True
        self._stream_auth_blocked = False
        integrity_valid, integrity_detail, build_id = installation_integrity()
        if not integrity_valid:
            safe_log("Unofficial or modified build blocked: %s" %
                     integrity_detail)
            self._error(
                "Unofficial or modified e2dub build. Translation is disabled."
            )
            return False
        safe_log("Integrity verified: build=%s detail=%s" %
                 (build_id, integrity_detail))
        safe_log(runtime_environment_line(build_id))
        if self.timer_init_error is not None:
            self._error("e2dub timer initialization failed; see %s" % LOG_FILE)
            return False
        if not is_supported_receiver():
            self._error(unsupported_receiver_message())
            return False
        if is_oe_alliance_profile():
            worker_python = python_worker_executable()
            if not (os.path.exists(worker_python) and
                    os.access(worker_python, os.X_OK)):
                self._error("Python worker executable was not found: %s" %
                            worker_python)
                return False
            self._audio_capture_backend = oe_audio_capture_backend()
            if self._audio_capture_backend.get("mode") == "unsupported":
                detail = self._audio_capture_backend.get(
                    "detail", "required audio components are unavailable"
                )
                safe_log("Non-retryable audio capability error: %s" % detail)
                self._error(
                    "This image cannot capture channel audio for e2dub. "
                    "See %s" % LOG_FILE
                )
                return False
            safe_log("Audio capture backend: %s" %
                     self._audio_capture_backend.get("detail"))
        else:
            self._audio_capture_backend = {
                "mode": "dreamos-raw-pcm",
                "detail": "DreamOS FFmpeg raw PCM",
            }
        key_file = api_key_file()
        if not os.path.exists(key_file):
            self._error("%s was not found" % key_file)
            return False
        try:
            if os.path.getsize(key_file) <= 0:
                self._error("%s is empty" % key_file)
                return False
        except Exception:
            self._error("Cannot read %s" % key_file)
            return False
        ref = self._current_ref()
        if ref is None or self._is_local(ref):
            self._error("No DVB service is currently playing")
            return False
        self.enabled = True
        try:
            self.restart_timer.stop()
        except Exception:
            pass
        self.original_ref = ref
        self.original_audio_pid = self._current_audio_pid()
        self._startup_retry_count = 0
        self._background_retry_count = 0
        self._recovery_notice_shown = False
        self._start_notice_pending = True
        self._capture_service_details(ref)
        started = self._request_pipeline_start(ref)
        if not started:
            self.enabled = False
        return started

    def _block_streaming_authorization(self, detail):
        """Stop a non-retryable local streamproxy authorization failure."""
        self._stream_auth_blocked = True
        self.enabled = False
        self.active = False
        self.switching = False
        self._log(
            "Non-retryable receiver streaming authorization failure: %s" %
            (detail or "HTTP 401/403")
        )
        self._stop_timers(
            self.switch_timer, self.restart_timer, self.poll_timer,
            self.volume_apply_timer, self.stream_buffer_timer,
            self.signal_timer,
        )
        self._cleanup_processes()
        current = self._current_ref()
        if self.original_ref is not None and (
                current is None or self._is_local(current)):
            try:
                self.session.nav.playService(self.original_ref)
            except Exception as error:
                self._log("Could not restore service after stream auth failure: %s" % error)
        self._close_startup_wait()
        message = "Receiver streaming access denied"
        self._set_status(message)
        self._notify(
            "Receiver streaming authentication is enabled. "
            "Disable streaming authentication, then start e2dub again.",
            timeout=7,
        )
        return False

    def _relay_authorization_error(self):
        state = self._read_state_file(RELAY_STATE_FILE)
        if state.get("state") != "error":
            return ""
        error_type = str(state.get("error_type", "")).lower()
        detail = str(state.get("detail", ""))
        lowered = detail.lower()
        if (error_type == "stream_auth" or " 401 " in lowered or
                "authorization required" in lowered or
                " 403 " in lowered or "forbidden" in lowered):
            return detail or "streamproxy authorization required"
        return ""

    def _start_pipeline(self, ref):
        self._cleanup_processes()
        self._open_log()
        ref_text = ref.toString()
        try:
            temporary = "%s.%s" % (ORIGINAL_REF_FILE, os.getpid())
            with open(temporary, "wb") as handle:
                reference_data = ref_text.replace("\r", "").replace("\n", "")[:512]
                if not isinstance(reference_data, bytes):
                    reference_data = reference_data.encode("utf-8")
                handle.write(reference_data)
            os.rename(temporary, ORIGINAL_REF_FILE)
        except Exception as error:
            self._log("Could not publish original service reference: %s" % error)

        source_url = "http://127.0.0.1:8001/%s" % ref_text
        output_mode = self.output_mode()
        # OE-Alliance Audio mode uses a direct DVB demux/DVR source in 1.2.4.
        # Only paths that still need streamproxy should probe its authorization.
        if (is_oe_alliance_profile() and output_mode != "audio" and
                (self.original_audio_pid is None or
                 self._current_pmt_pid() is None)):
            access = streamproxy_access_probe(source_url)
            self._log(
                "Streamproxy preflight: kind=%s code=%s detail=%s" %
                (access.get("kind"), access.get("code", "-"),
                 access.get("detail", ""))
            )
            if access.get("kind") == "authorization":
                return self._block_streaming_authorization(
                    access.get("detail", "HTTP authorization required")
                )
        try:
            original_volume = self.original_volume()
        except Exception:
            original_volume = 0
        original_volume = max(0, min(100, original_volume))
        self._connection_retry_since = 0.0
        if not self._connection_fallback_active:
            self._connection_notice_shown = False
        self._http_client_missing_since = 0.0
        self._source_audio_seen = False
        target_language = self.target_language()
        audio_delay = self.audio_fixed_delay()
        audio_sync_correction = self.sync_correction("audio")
        subtitle_overlay_delay = self.subtitle_overlay_delay()

        # Timeshift is never used for synchronization.  A delayed subtitle
        # session, like AudioEngine, owns one fixed local RAM timeline.
        if output_mode == "audio":
            self._stop_conflicting_timeshift("translated audio playback")
        elif self._uses_delayed_subtitle_transport():
            self._stop_conflicting_timeshift("subtitle A/V delay")

        if self.original_audio_pid is None:
            self.original_audio_pid = self._current_audio_pid()
        if self.original_audio_pid is not None:
            audio_stream = "0:i:0x%X" % self.original_audio_pid
            self._log("Using Enigma2 active audio PID 0x%X" % self.original_audio_pid)
        else:
            audio_stream = "0:a:0"
            self._log("Active audio PID unavailable; using first audio stream")

        capture_backend = self._audio_capture_backend
        if capture_backend is None:
            capture_backend = ({
                "mode": "ffmpeg-matroska-pcm",
                "detail": "legacy OE development default",
            } if is_oe_alliance_profile() else {
                "mode": "dreamos-raw-pcm",
                "detail": "DreamOS development default",
            })

        self._log(
            "Starting %s engine for service %s "
            "(audio_fixed_delay=%.2fs audio_sync=%+.2fs subtitle_offset=%.2fs "
            "subtitle_av_delay=%.2fs subtitle_relay=%.2fs "
            "original_volume=%d language=%s)" %
            (output_mode, ref_text, audio_delay, audio_sync_correction,
             subtitle_overlay_delay, self.subtitle_fixed_delay(),
             self._subtitle_relay_delay(), original_volume, target_language)
        )
        try:
            # ORIGINAL_REF_FILE was just written a few lines above; it records
            # the service to restore later and must survive this cleanup.
            self._remove_state_files()

            context = self._engine_context(
                source_url, audio_stream, capture_backend,
                target_language, original_volume, audio_delay,
                audio_sync_correction,
            )
            if output_mode == "subtitles":
                self._active_engine = self.subtitle_engine
            else:
                self._active_engine = self.audio_engine
            # Reserve the frontend before the relay opens its raw demux
            # filters, so the allocation covers the whole capture lifetime
            # rather than appearing only at the moment playback zaps away.
            # _pin_tuner() is keyed on the service reference, so the later
            # call in _play_local() is then just a no-op safety net.
            if is_oe_alliance_profile():
                self._pin_tuner(ref)
            self._active_engine.start(context)
            self._sync_engine_process_aliases()

            self.active = True
            self.switching = True
            self._pipeline_started_at = time.time()
            self._pipeline_started_steady = steady_time()
            self._local_listener_wait_started_at = 0.0
            self._last_health_log = 0.0
            self._health_ticks = None
            self._health_time = None
            self._clock_pcr = None
            self._clock_video = None
            self._set_status(
                "Connecting subtitles..." if output_mode == "subtitles"
                else "Connecting audio..."
            )
            self.poll_timer.start(2000, False)
            self.switch_timer.start(100, False)
            return True
        except Exception as error:
            self._log("Engine startup failed: %s" % error)
            self._cleanup_processes()
            self._error("Could not start e2dub. See %s" % LOG_FILE)
            return False

    def _local_output(self):
        # TCP backpressure prevents silent local UDP packet loss when the
        # Enigma2 decoder briefly pauses.  FFmpeg serves one local HTTP client.
        return LOCAL_URL

    def _spawn(self, args, stdin=None, stdout=None,
               latency_sensitive=False):
        if is_oe_alliance_profile():
            # Do not fork Enigma2's large Python process merely to run a
            # pre-exec callback. This permits Python 3's low-memory spawn path
            # on VU+ and cleanup targets each direct child individually.
            process = subprocess.Popen(
                args, stdin=stdin, stdout=stdout, stderr=self.log_handle,
                close_fds=False,
            )
            process.e2dub_args = list(args)
            return process
        process = subprocess.Popen(
            args,
            stdin=stdin,
            stdout=stdout,
            stderr=self.log_handle,
            close_fds=True,
            preexec_fn=(playback_setup if latency_sensitive else child_setup),
        )
        process.e2dub_args = list(args)
        return process

    def _log_dead_worker(self, process):
        """Log which worker exited during startup, with its exact command."""
        if process is None:
            self._log("Pipeline worker was never started")
            return
        try:
            code = process.poll()
        except Exception:
            code = None
        args = getattr(process, "e2dub_args", None)
        if not args:
            self._log("Pipeline worker exited (code=%s); command unavailable"
                      % code)
            return
        try:
            command = " ".join(str(value) for value in args)
        except Exception:
            command = "unprintable"
        # _clean_log_value() caps at 180 characters, which truncates an FFmpeg
        # command line long before the option that failed.
        command = " ".join(command.split())
        self._log("Pipeline worker exited (code=%s): %s" % (code, command[:900]))

    def _play_local(self):
        if not self.active:
            return
        if self._start_notice_pending:
            if self.output_mode() == "subtitles":
                # Subtitle preparation must never cover or replace live TV.
                # The plugin screen/parent menus are already closing through
                # their normal UI path, so keep DVB visible while Gemini warms.
                self._start_notice_pending = False
                self._close_startup_wait()
            else:
                # Audio eventually switches to a local delayed TS, so wait
                # until the normal TV UI is visible before that transition.
                if not self._tv_ui_ready():
                    if not self._menu_close_requested:
                        self.request_close_parent_menus()
                    self._set_status("Closing menus...")
                    return
                self._start_notice_pending = False
                self._show_startup_wait()
        delayed_subtitles = self._uses_delayed_subtitle_transport()
        if self.output_mode() == "subtitles" and not delayed_subtitles:
            processes = [self.capture_process, self.helper_process]
            if self.capture_tap_process is not None:
                processes.insert(0, self.capture_tap_process)
        else:
            processes = [
                self.capture_process, self.helper_process,
                self.relay_process, self.playback_process, self.http_process,
            ]
        if self.capture_decode_process is not None:
            processes.insert(1, self.capture_decode_process)
        for process in processes:
            if process is None or process.poll() is not None:
                auth_detail = self._relay_authorization_error()
                if auth_detail:
                    self._block_streaming_authorization(auth_detail)
                    return
                # Without the failing worker's own command line, an image that
                # rejects one FFmpeg option is indistinguishable from a source
                # that never delivered data.  Both look like "a process stopped".
                self._log_dead_worker(process)
                self._pipeline_failed("A pipeline process stopped during startup")
                return
        helper_state = self._read_helper_state()
        state = helper_state.get("state", "")
        if self.output_mode() == "subtitles" and not delayed_subtitles:
            subtitle_state = self._read_state_file(SUBTITLE_STATE_FILE)
            try:
                subtitle_sequence = int(subtitle_state.get("sequence", 0))
            except Exception:
                subtitle_sequence = 0
            if state not in ("streaming", "audio") or subtitle_sequence <= 0:
                if state == "retrying":
                    detail = helper_state.get("detail") or "connection ended"
                    self._set_status(self._connection_status_text(
                        detail, helper_state.get("error_type")))
                elif state == "connecting":
                    self._set_status("Connecting to AI...")
                elif state in ("starting", "waiting_input"):
                    self._set_status("Waiting for Audio...")
                else:
                    self._set_status("Waiting for subtitles...")
                return
            try:
                self.switch_timer.stop()
                self._start_subtitle_overlay(
                    "LIVE - %s subtitles" %
                    self.target_language_name()
                )
                self._log(
                    "Live subtitle overlay started without A/V delay; "
                    "DVB service unchanged"
                )
            except Exception as error:
                self._pipeline_failed(
                    "Cannot show live subtitle overlay: %s" % error
                )
            return
        if self.output_mode() == "subtitles" and delayed_subtitles:
            # Do not make the viewer A/V timeline wait for Gemini. The
            # RAM relay and local original A/V can start as soon as media is
            # ready; subtitles join that stable timeline whenever text arrives.
            if state == "retrying":
                detail = helper_state.get("detail") or "connection ended"
                self._set_status(self._connection_status_text(
                    detail, helper_state.get("error_type")))
            elif state == "connecting":
                self._set_status("Connecting to AI...")
            elif state in ("starting", "waiting_input"):
                self._set_status("Waiting for Audio...")
            elif state in ("ready", "streaming", "audio"):
                self._set_status(
                    "Buffering %d ms subtitle A/V delay..." %
                    int(round(self.subtitle_fixed_delay() * 1000.0))
                )
            # Intentionally continue into relay/HTTP readiness checks.
        if self.output_mode() == "audio" and state != "audio":
            # Do not hold video startup hostage to Gemini.  The AudioEngine
            # always has a 100% delayed-original fallback track, so once the
            # fixed RAM transport and local HTTP stream are ready we can switch
            # smoothly and let translation join later on the same timeline.
            age = time.time() - self._pipeline_started_at
            if state in ("starting", "waiting_input"):
                if self.status != "Waiting for Audio...":
                    self._set_status("Waiting for Audio...")
            elif state == "ready" and age >= 20:
                self._log(
                    "Gemini is ready but translated speech has not started; "
                    "continuing with delayed original audio"
                )
            elif state in ("ready", "streaming", "audio_buffering"):
                if self.status != "Original audio - waiting for translation...":
                    self._set_status("Original audio - waiting for translation...")
            elif state == "retrying":
                detail = helper_state.get("detail") or "connection ended"
                text = self._connection_status_text(
                    detail, helper_state.get("error_type"))
                if self.status != text:
                    self._set_status(text)
            elif state == "connecting":
                profile = helper_state.get("profile") or "setup"
                attempt = helper_state.get("attempt")
                suffix = " #%s" % attempt if attempt is not None else ""
                text = "Connecting to AI (%s%s)..." % (profile, suffix)
                if self.status != text:
                    self._set_status(text)
            # Intentionally continue into relay/HTTP readiness checks.
        relay_state = self._read_state_file(RELAY_STATE_FILE)
        if relay_state.get("state") != "ready":
            if self.status != "Buffering synchronized picture...":
                self._set_status("Buffering...")
            return
        http_state = self._read_state_file(HTTP_STATE_FILE)
        if http_state.get("state") != "ready":
            if self.status != "Preparing bounded local media relay...":
                self._set_status("Preparing playback...")
            return
        # Relay data can be ready before the bounded local HTTP process has
        # bound its listener.  Inspect the kernel table instead of consuming
        # the single media client with a trial connection.
        if not tcp_port_is_listening(UDP_PORT):
            now = time.time()
            if not self._local_listener_wait_started_at:
                self._local_listener_wait_started_at = now
                self._log(
                    "Delayed data is ready; waiting for local HTTP listener"
                )
            elif now - self._local_listener_wait_started_at >= 15.0:
                self._pipeline_failed(
                    "Local translated HTTP listener did not become ready"
                )
                return
            self._set_status("Preparing stream...")
            return
        if self._local_listener_wait_started_at:
            self._log("Local translated HTTP listener is ready")
        self._local_listener_wait_started_at = 0.0
        if not self._ensure_tv_ui_ready():
            return
        try:
            self.switch_timer.stop()
            # Close the modal notice before showing the subtitle overlay.
            # Closing it afterwards can hide that overlay again on DreamOS.
            self._close_startup_wait()
            # Keep playback in DreamOS' DVB/TS service instead of service type
            # 4097/eServiceMP3.  Exact 4.5.1r11 binary inspection confirms that
            # an HTTP path is fetched by eTsRemoteSource/GStreamer, then fed to
            # the native TS demux. The mode-specific time buffer is set below
            # through iStreamedService's official API; subtitles keep a 100 ms
            # native jitter reservoir and place the rest of the selected A/V
            # delay in the bounded RAM relay.
            # Both local modes are remuxed to isolated service ids. Reusing a
            # scrambled channel's DVB identity can attach two demuxers to one
            # DreamOS CA slot and abort Enigma2.
            local_ref = eServiceReference(LOCAL_DVB_REFERENCE)
            local_ref.type = getattr(eServiceReference, "idDVB", 1)
            local_ref.setPath(LOCAL_URL)
            original_name = self.service_details[0]
            if not original_name or original_name == "Unknown":
                original_name = "e2dub %s" % self.target_language_name()
            local_ref.setName(original_name)
            # The direct DVB capture in 1.2.4 reads raw demux filters that stay
            # alive only while Enigma2 keeps the original service's frontend
            # allocated.  Reserve it before zapping away, otherwise the source
            # PCM dies ~5s later and the media watchdog restarts the pipeline
            # forever.  Streamproxy used to provide this hold implicitly.
            if is_oe_alliance_profile() and self.output_mode() == "audio":
                self._pin_tuner(self.original_ref)
            self.session.nav.playService(local_ref)
            self._reset_stream_buffer()
            # playService() can publish getCurrentService() immediately on
            # DreamOS.  Apply now, then retry briefly if construction of the
            # streamed service is still asynchronous.
            self._configure_stream_buffer()
            if self.output_mode() == "audio":
                translated_ready = (state == "audio")
                self._audio_fallback_active = not translated_ready
                self._audio_fallback_reason = (
                    "translation not on playback timeline yet"
                    if not translated_ready else ""
                )
                if is_oe_alliance_profile():
                    # OE-Alliance/Vu+ receives one mixed AAC track.  Avoid
                    # Enigma2 audio-track switching entirely; multiple real
                    # Vu+ receivers reported silent dubbing despite successful
                    # PID enumeration/selection with the dual-track layout.
                    self._preferred_local_audio_track = 0
                    self._selected_local_audio_track = 0
                    self._log(
                        "OE-Alliance receiver audio: single mixed AAC track "
                        "pid=0x%X; Enigma2 track switching disabled" %
                        LOCAL_TRANSLATED_AUDIO_PID
                    )
                else:
                    wanted_track = 0 if translated_ready else 1
                    self._preferred_local_audio_track = wanted_track
                    self._selected_local_audio_track = None
                    # Track enumeration can lag playService(), so polling retries.
                    self._select_local_audio_track(
                        wanted_track,
                        "translated startup" if translated_ready
                        else "startup original fallback",
                    )
            self.switching = False
            self._startup_retry_count = 0
            self._background_retry_count = 0
            self._recovery_notice_shown = False
            if self.output_mode() == "subtitles":
                self._show_subtitles()
                self._set_status(
                    "SYNC - %s subtitles" % self.target_language_name()
                )
            else:
                self._hide_subtitles()
                if self._audio_fallback_active:
                    self._set_status("Original audio - waiting for translation...")
                else:
                    self._set_status(
                        "SYNC - %s audio" % self.target_language_name()
                    )
            if delayed_subtitles:
                self._log(
                    "DreamOS subtitle viewer switched to selected %.0f ms A/V "
                    "timeline (RAM=%.0fms native=%dms playback=1.000x)" %
                    (self.subtitle_fixed_delay() * 1000.0,
                     self._subtitle_relay_delay() * 1000.0,
                     SUBTITLE_STREAM_BUFFER_DURATION_MS)
                )
            else:
                self._log(
                    "Synchronized translated service started with native "
                    "HTTP/TS playback (mode=%s)" % self.output_mode()
                )
        except Exception as error:
            self._pipeline_failed("Cannot play local stream: %s" % error)

    def _read_helper_state(self):
        return self._read_state_file(self._active_helper_state_file())

    def _read_state_file(self, path):
        try:
            with open(path, "rb") as handle:
                # Subtitle state includes a bounded event history so a 200 ms
                # GUI poll cannot lose burst phrases. It legitimately exceeds
                # the old 2 KB limit; truncating it made valid JSON look empty
                # and kept the overlay waiting forever.
                value = handle.read(65536).strip()
            if not isinstance(value, str):
                value = value.decode("utf-8")
            if value.startswith("{"):
                parsed = json.loads(value)
                if isinstance(parsed, dict):
                    return parsed
            return {"state": value}
        except Exception:
            return {"state": ""}

    def _same_ref(self, left, right):
        if left is None or right is None:
            return False
        try:
            return left.toString() == right.toString()
        except Exception:
            return False

    def _detect_channel_change(self):
        # A user can zap while Gemini is still connecting.  Do not let the
        # startup/switching flag hide that change; local playback is filtered
        # explicitly below.
        if not self.enabled:
            return
        ref = self._current_ref()
        if ref is None or self._is_local(ref) or self._same_ref(ref, self.original_ref):
            return
        self._log("Channel change detected: %s" % ref.toString())
        self.original_ref = ref
        # Enigma2 can still expose the previous track for a short period after
        # zap.  Refresh the PID only when the delayed restart timer fires.
        self.original_audio_pid = None
        self._startup_retry_count = 0
        self._background_retry_count = 0
        self._recovery_notice_shown = False
        self._start_notice_pending = True
        self._capture_service_details(ref)
        self.switching = True
        self._set_status("Channel changed - restarting...")
        self.switch_timer.stop()
        self.restart_timer.stop()
        self.poll_timer.stop()
        self.signal_timer.stop()
        self._signal_waiting = False
        self._signal_wait_ref = None
        self.volume_apply_timer.stop()
        self.stream_buffer_timer.stop()
        self._pending_restart_ref = ref
        self._cleanup_processes()
        self.restart_timer.start(2500, True)

    def _restart_after_channel_change(self):
        if not self.enabled:
            return
        if self._connection_fallback_active:
            self._start_connection_probe()
            return
        ref = self._pending_restart_ref
        self._pending_restart_ref = None
        current = self._current_ref()
        if current is not None and not self._is_local(current):
            if ref is None or not self._same_ref(current, ref):
                self._log("Using newer service for pending restart: %s" %
                          current.toString())
                ref = current
                self.original_ref = current
                self.original_audio_pid = None
                self._startup_retry_count = 0
                self._background_retry_count = 0
        if ref is not None:
            self.active = False
            self.original_audio_pid = self._current_audio_pid()
            self._capture_service_details(ref)
            if not self._request_pipeline_start(ref):
                self._schedule_background_recovery(
                    "Pipeline could not be recreated"
                )

    def _poll_processes(self):
        self._reap_retired_processes()
        if not self.enabled:
            return
        if not self.active:
            self._poll_while_idle()
            return
        self._apply_local_playback_tuning()
        # Each step below can stop the pipeline, which must end this tick.
        if not self._run_pipeline_monitors():
            return
        if self._handle_dead_worker():
            return
        self._log_health()
        self._detect_channel_change()

    def _poll_while_idle(self):
        """Watch for a channel change while no pipeline is running."""
        if self._connection_fallback_active and not self._signal_waiting:
            self._poll_connection_probe()
        self._detect_channel_change()

    def _apply_local_playback_tuning(self):
        """Set up the native buffer and audio track for local playback."""
        if (self._uses_local_media_transport() and
                self._is_local(self._current_ref()) and
                not self._stream_buffer_configured and
                self._stream_buffer_attempts <
                LOCAL_STREAM_BUFFER_MAX_ATTEMPTS):
            self._configure_stream_buffer()
        if (self.output_mode() == "audio" and
                self._is_local(self._current_ref())):
            self._apply_preferred_local_audio_track()

    def _run_pipeline_monitors(self):
        """Run the live monitors; return False once one has stopped us."""
        for monitor in (self._monitor_source_audio,
                        self._monitor_gemini_connection,
                        self._monitor_http_client):
            monitor()
            if not self.active:
                return False
        return True

    def _pipeline_workers(self):
        return (
            ("DVB subtitle tap", self.capture_tap_process),
            ("live audio capture", self.capture_process),
            ("AAC-to-PCM bridge", self.capture_decode_process),
            ("Gemini helper", self.helper_process),
            ("synchronized RAM relay", self.relay_process),
            ("delayed media playback", self.playback_process),
            ("bounded local HTTP relay", self.http_process),
        )

    def _handle_dead_worker(self):
        """Return True when a worker exit was handled and polling must stop."""
        for name, process in self._pipeline_workers():
            if process is None or process.poll() is None:
                continue
            auth_detail = self._relay_authorization_error()
            if auth_detail:
                self._block_streaming_authorization(auth_detail)
                return True
            if (not self._source_audio_seen and
                    name in ("live audio capture",
                             "AAC-to-PCM bridge",
                             "synchronized RAM relay")):
                self._handle_source_audio_loss(
                    "%s stopped before source PCM (code %s)" %
                    (name, process.returncode)
                )
                return True
            self._pipeline_failed(
                "%s stopped (code %s)" % (name, process.returncode)
            )
            return True
        return False

    def _connection_status_text(self, detail, error_type=""):
        """Return a short actionable UI message; full detail stays in log.

        Do not label every Gemini reconnect as an Internet outage.  Only
        explicit DNS/routing failures are reported as Internet problems;
        ordinary WebSocket/GOAWAY/service reconnects keep the user on the
        accurate reconnecting status.
        """
        lowered = str(detail or "").lower()
        # A 403 answered with an HTML page never reached the Live API, so it is
        # a refusal on the network path - not a key problem.  Saying "403" alone
        # sends the viewer off replacing an API key that works fine.
        if (str(error_type or "").lower() == "edge_block" or
                "does not have permission to get url" in lowered):
            return "Gemini blocked by network - change VPN."
        if ("429" in lowered or "resource_exhausted" in lowered or
                "quota" in lowered):
            return "Gemini quota exceeded."
        if ("permission_denied" in lowered or "api key" in lowered or
                "unauthorized" in lowered):
            return "Check Gemini API Key."
        if ("invalid json payload" in lowered or
                "unknown name" in lowered or
                "code=1007" in lowered):
            return "Gemini setup error."
        network_markers = (
            "dns failure",
            "getaddrinfo",
            "name or service not known",
            "temporary failure in name resolution",
            "nodename nor servname provided",
            "network lost",
            "network is unreachable",
            "network unreachable",
            "network is down",
            "no route to host",
            "host is unreachable",
            "eai_again",
            "eai_noname",
            "enetunreach",
            "enetdown",
        )
        if any(marker in lowered for marker in network_markers):
            return "Check Internet Connection."
        if ("403" in lowered or "forbidden" in lowered or
                "websocket upgrade rejected (403" in lowered):
            return "Gemini connection rejected."
        if (("certificate" in lowered or "cert_verify" in lowered) and
                ("ssl" in lowered or "tls" in lowered or
                 "verify" in lowered)):
            return "Gemini secure connection failed."
        return "Reconnecting to AI..."

    def _clear_stale_subtitle(self):
        try:
            if os.path.exists(SUBTITLE_STATE_FILE):
                os.unlink(SUBTITLE_STATE_FILE)
        except Exception as error:
            self._log("Could not clear stale subtitle: %s" % error)
        try:
            if self.subtitle_dialog is not None:
                self.subtitle_dialog._paint_subtitle("")
                self.subtitle_dialog._hide_subtitle()
                self.subtitle_dialog._pending_turns = {}
                self.subtitle_dialog._shown_at = 0.0
                self.subtitle_dialog._last_update_at = 0.0
        except Exception:
            pass

    def _local_audio_track_entries(self, tracks):
        """Return stable track telemetry without assuming Enigma2 track order."""
        try:
            count = int(tracks.getNumberOfTracks())
        except Exception:
            count = 0
        entries = []
        pid_api = False
        for index in range(max(0, count)):
            pid = None
            language = ""
            description = ""
            try:
                info = tracks.getTrackInfo(index)
            except Exception:
                info = None
            if info is not None:
                getter = getattr(info, "getPID", None)
                if getter is not None:
                    pid_api = True
                    try:
                        value = int(getter())
                        if value >= 0:
                            pid = value
                    except Exception:
                        pass
                for method, field in (("getLanguage", "language"),
                                      ("getDescription", "description")):
                    getter = getattr(info, method, None)
                    if getter is None:
                        continue
                    try:
                        value = getter()
                        if value is None:
                            value = ""
                        if not isinstance(value, str):
                            value = str(value)
                    except Exception:
                        value = ""
                    if field == "language":
                        language = value
                    else:
                        description = value
            entries.append({
                "index": index, "pid": pid,
                "language": language, "description": description,
            })
        signature = tuple(
            (item["index"], item["pid"], item["language"], item["description"])
            for item in entries
        )
        if signature != self._local_audio_track_signature:
            self._local_audio_track_signature = signature
            parts = []
            for item in entries:
                pid_text = ("0x%X" % item["pid"]
                            if item["pid"] is not None else "unknown")
                parts.append(
                    "%d:pid=%s lang=%s desc=%s" %
                    (item["index"], pid_text,
                     item["language"] or "-", item["description"] or "-")
                )
            self._log(
                "Local audio tracks: count=%d [%s]" %
                (count, "; ".join(parts))
            )
        return entries, pid_api

    def _resolve_local_audio_track(self, role, tracks):
        """Resolve logical translated/original role to the real Enigma2 index."""
        role = int(role)
        expected_pid = (LOCAL_TRANSLATED_AUDIO_PID if role == 0
                        else LOCAL_ORIGINAL_AUDIO_PID)
        entries, pid_api = self._local_audio_track_entries(tracks)
        for item in entries:
            if item["pid"] == expected_pid:
                self._log(
                    "%s track detected: index=%d pid=0x%X" %
                    ("Translated" if role == 0 else "Original",
                     item["index"], expected_pid)
                )
                return item["index"], expected_pid, False
        usable_pids = [item["pid"] for item in entries if item["pid"] is not None]
        if pid_api and usable_pids:
            self._log(
                "%s track PID 0x%X not ready yet (seen=%s)" %
                ("Translated" if role == 0 else "Original", expected_pid,
                 ",".join("0x%X" % value for value in usable_pids))
            )
            return None, expected_pid, False
        # Some Enigma2 variants expose audio tracks but no getPID().  Preserve
        # compatibility there, while making the fallback explicit in the log.
        legacy = 0 if role == 0 else 1
        if legacy < len(entries):
            self._log(
                "Audio track PID unavailable; legacy role fallback %s -> index %d" %
                ("translated" if role == 0 else "original", legacy)
            )
            return legacy, expected_pid, True
        return None, expected_pid, False

    def _select_local_audio_track(self, role, reason=""):
        """Select translated/original audio by PID without touching video."""
        if self.output_mode() != "audio" or not self.active:
            return False
        current = self._current_ref()
        if current is None or not self._is_local(current):
            return False
        try:
            service = self.session.nav.getCurrentService()
            tracks = service.audioTracks() if service is not None else None
            if tracks is None:
                return False
            role = int(role)
            wanted, expected_pid, legacy = self._resolve_local_audio_track(role, tracks)
            if wanted is None:
                try:
                    count = int(tracks.getNumberOfTracks())
                except Exception:
                    count = 0
                self._log(
                    "%s audio track is not ready yet (tracks=%d expected_pid=0x%X)" %
                    ("Translated" if role == 0 else "Original",
                     count, expected_pid)
                )
                return False
            try:
                current_track = int(tracks.getCurrentTrack())
            except Exception:
                current_track = -1
            if current_track != wanted:
                result = tracks.selectTrack(wanted)
                if result not in (None, 0, True):
                    self._log(
                        "Audio track switch returned %s for index %d" %
                        (result, wanted)
                    )
                    return False
                try:
                    current_track = int(tracks.getCurrentTrack())
                except Exception:
                    current_track = -1
            if current_track != wanted:
                self._log(
                    "Audio track selection pending: wanted=%d current=%d role=%s" %
                    (wanted, current_track,
                     "translated" if role == 0 else "original")
                )
                return False
            self._selected_local_audio_track = role
            self._preferred_local_audio_track = role
            self._log(
                "Selected %s track: index=%d pid=0x%X verified=YES%s" %
                ("translated" if role == 0 else "original",
                 wanted, expected_pid, " legacy-index" if legacy else "")
            )
            if reason:
                self._log(
                    "Local audio role -> %s (%s); video timeline unchanged" %
                    ("translated" if role == 0 else "original", reason)
                )
            return True
        except Exception as error:
            self._log("Local audio track switch pending: %s" % error)
            return False

    def _apply_preferred_local_audio_track(self):
        if self.output_mode() != "audio" or not self.active:
            return False
        if is_oe_alliance_profile():
            # OE-Alliance deliberately exposes one receiver-facing mixed track.
            self._preferred_local_audio_track = 0
            self._selected_local_audio_track = 0
            return True
        if self._selected_local_audio_track == self._preferred_local_audio_track:
            return True
        return self._select_local_audio_track(
            self._preferred_local_audio_track, "deferred selection"
        )

    def _enter_audio_fallback(self, detail):
        """Keep the fixed-delay video timeline while translated audio recovers."""
        if self.output_mode() != "audio" or not self.active:
            return
        if not self._audio_fallback_active:
            self._audio_fallback_active = True
            self._audio_fallback_reason = str(detail or "connection ended")
            if is_oe_alliance_profile():
                self._preferred_local_audio_track = 0
                self._selected_local_audio_track = 0
                self._log(
                    "Gemini audio unavailable; OE-Alliance keeps the single "
                    "mixed track and continues its configured original-audio "
                    "component: %s" % self._audio_fallback_reason
                )
            else:
                self._preferred_local_audio_track = 1
                self._selected_local_audio_track = None
                self._log(
                    "Gemini audio unavailable; switching only to delayed original "
                    "audio (fixed A/V timeline preserved): %s" %
                    self._audio_fallback_reason
                )
        if not is_oe_alliance_profile():
            self._select_local_audio_track(1, "Gemini fallback")
        self._set_status("Original audio - reconnecting...")
        if not self._connection_notice_shown:
            self._connection_notice_shown = True
            self._notify(self._connection_status_text(detail), timeout=4)

    def _leave_audio_fallback(self):
        """Resume translated audio without disturbing the fixed video timeline."""
        if not self._audio_fallback_active:
            self._preferred_local_audio_track = 0
            self._apply_preferred_local_audio_track()
            return
        self._audio_fallback_active = False
        self._audio_fallback_reason = ""
        self._preferred_local_audio_track = 0
        if is_oe_alliance_profile():
            self._selected_local_audio_track = 0
            self._log(
                "Gemini translation recovered in OE-Alliance single mixed track; "
                "no receiver audio-track switch required"
            )
        else:
            self._selected_local_audio_track = None
            self._select_local_audio_track(0, "Gemini translation recovered")
        self._connection_notice_shown = False
        self._set_status("SYNC - %s audio" % self.target_language_name())

    def _start_connection_probe(self):
        """Keep reconnect lightweight while the real DVB service is playing."""
        if not self.enabled or not self._connection_fallback_active:
            return False
        if (self.helper_process is not None and
                self.helper_process.poll() is None):
            self._connection_probe_active = True
            return True
        self._cleanup_processes()
        self._open_log()
        worker_python = python_worker_executable()
        helper_path = (SUBTITLE_HELPER if self.output_mode() == "subtitles"
                       else AUDIO_HELPER)
        helper_args = [worker_python, "-u", helper_path, "--probe"]
        helper_args.extend([
            "--language", self.target_language(),
            "--key-file", api_key_file(),
        ])
        try:
            # Keeping the pipe open lets the helper complete Gemini setup
            # without capturing, delaying or decoding the television stream.
            self.helper_process = self._spawn(
                helper_args, stdin=subprocess.PIPE,
            )
            self._connection_probe_active = True
            self._set_status("Reconnecting to AI...")
            self._log("Lightweight Gemini reconnect probe started")
            return True
        except Exception as error:
            self._connection_probe_active = False
            self._log("Could not start reconnect probe: %s" % error)
            self.restart_timer.start(CONNECTION_RETRY_SECONDS * 1000, True)
            return False

    def _poll_connection_probe(self):
        if not self._connection_probe_active:
            self._start_connection_probe()
            return
        process = self.helper_process
        if process is None or process.poll() is not None:
            self._log("Reconnect probe stopped; scheduling another attempt")
            self._cleanup_processes()
            if self.enabled:
                self.restart_timer.start(
                    CONNECTION_RETRY_SECONDS * 1000, True
                )
            return
        state = self._read_helper_state().get("state", "")
        if state != "ready":
            return
        self._log("Gemini probe succeeded; starting media pipeline")
        ref = self.original_ref
        self._cleanup_processes()
        if not self.enabled or ref is None:
            return
        self.original_audio_pid = self._current_audio_pid()
        if not self._request_pipeline_start(ref):
            self._connection_fallback_active = True
            self._start_connection_probe()

    def _resume_after_gemini_connection(self):
        self._log("Gemini connection recovered; rebuilding synchronization")
        self._connection_retry_since = 0.0
        self._connection_fallback_active = False
        self._connection_notice_shown = False
        self._connection_probe_active = False
        self._http_client_missing_since = 0.0
        self._source_audio_seen = False
        self.switch_timer.stop()
        self.switch_timer.start(100, False)
        self._set_status("Connected - resuming...")

    def _monitor_gemini_connection(self):
        """Recover Gemini in-place; never rebuild a healthy A/V timeline."""
        helper_state = self._read_helper_state()
        state = helper_state.get("state", "")
        now = time.time()
        try:
            reconnecting = (
                state == "connecting" and
                int(helper_state.get("attempt", 0)) > 1
            )
        except Exception:
            reconnecting = False

        if state == "retrying" or reconnecting:
            detail = helper_state.get("detail") or "connection ended"
            if not self._connection_retry_since:
                self._connection_retry_since = now
                self._log("Gemini retry started in %s engine: %s" %
                          (self.output_mode(), detail))
            elapsed = now - self._connection_retry_since
            if self.output_mode() == "subtitles":
                # Subtitle recovery is in-place. Clearing stale text is the
                # only Gemini failure action; an active selected A/V timeline is
                # never rebuilt merely because the network/session reconnects.
                self._clear_stale_subtitle()
                self._set_status(self._connection_status_text(
                    detail, helper_state.get("error_type")))
                return
            # The translated PCM buffer can bridge short planned hand-offs.
            # A longer outage selects track 1 (100% delayed original) while
            # relay, FFmpeg, HTTP and video all keep their exact timestamps.
            if elapsed >= AUDIO_FALLBACK_GRACE_SECONDS:
                self._enter_audio_fallback(detail)
            return

        if self.output_mode() == "audio":
            if state == "audio":
                self._connection_retry_since = 0.0
                self._leave_audio_fallback()
            elif self._audio_fallback_active:
                # Keep original audio until real translated PCM has returned;
                # setupComplete/streaming alone is not sufficient.
                self._apply_preferred_local_audio_track()
            return

        if state in ("ready", "streaming", "audio"):
            if self._connection_retry_since:
                self._log("Gemini subtitle connection recovered in-place")
                if self.subtitle_dialog is not None:
                    self._set_status(
                        "SYNC - %s subtitles" % self.target_language_name()
                    )
            self._connection_retry_since = 0.0
            self._connection_notice_shown = False

    def _monitor_http_client(self):
        """Recover if OE-Alliance abandons an active local HTTP stream."""
        if (not is_oe_alliance_profile() or
                not self._uses_local_media_transport() or
                not self._is_local(self._current_ref())):
            self._http_client_missing_since = 0.0
            return
        state = self._read_state_file(HTTP_STATE_FILE)
        if state.get("client") is True:
            self._http_client_missing_since = 0.0
            return
        now = time.time()
        if not self._http_client_missing_since:
            self._http_client_missing_since = now
            return
        if now - self._http_client_missing_since < HTTP_CLIENT_LOSS_GRACE_SECONDS:
            return
        self._http_client_missing_since = 0.0
        self._pipeline_failed("Local HTTP playback client disconnected")

    def _log_health(self):
        """Log low-overhead pipeline CPU/RAM telemetry every 30 seconds."""
        now = time.time()
        self._enforce_log_limit()
        if (self._health_ticks is not None and self._last_health_log and
                now - self._last_health_log < HEALTH_LOG_INTERVAL):
            return
        processes = (
            self.capture_process, self.capture_tap_process,
            self.capture_decode_process,
            self.helper_process, self.relay_process, self.playback_process,
            self.http_process,
        )
        ticks, rss_kb, alive = read_process_metrics(processes)
        subtitle_diagnostic = ""
        if self.output_mode() == "subtitles":
            subtitle_state = self._read_state_file(SUBTITLE_STATE_FILE)
            try:
                subtitle_updated = float(
                    subtitle_state.get("updated_monotonic", 0)
                )
                subtitle_age = (max(0.0, steady_time() - subtitle_updated)
                                if subtitle_updated else -1.0)
            except Exception:
                subtitle_age = -1.0
            subtitle_diagnostic = " subtitle_seq=%s subtitle_age=%.1fs" % (
                subtitle_state.get("sequence", "none"), subtitle_age
            )
        clock_diagnostic = self._media_clock_diagnostic()
        stream_buffer_diagnostic = self._stream_buffer_diagnostic()
        if self._health_ticks is None or self._health_time is None:
            self._health_ticks = ticks
            self._health_time = now
            self._last_health_log = now
            self._log(
                "Health baseline: workers=%d rss=%dKB "
                "worker_nice=%d playback_nice=0%s%s%s" %
                (alive, rss_kb, CHILD_NICE_LEVEL, subtitle_diagnostic,
                 clock_diagnostic, stream_buffer_diagnostic)
            )
            return
        elapsed = max(0.001, now - self._health_time)
        try:
            clock_ticks = float(os.sysconf("SC_CLK_TCK"))
        except Exception:
            clock_ticks = 100.0
        cpu = max(0.0, (ticks - self._health_ticks) * 100.0 /
                  (clock_ticks * elapsed))
        load1 = "unknown"
        try:
            with open("/proc/loadavg", "rb") as handle:
                value = handle.read(128).split()[0]
            if not isinstance(value, str):
                value = value.decode("ascii", "replace")
            load1 = value
        except Exception:
            pass
        self._log(
            "Health: pipeline_cpu=%.1f%% rss=%dKB workers=%d load1=%s%s%s%s" %
            (cpu, rss_kb, alive, load1, subtitle_diagnostic,
             clock_diagnostic, stream_buffer_diagnostic)
        )
        self._health_ticks = ticks
        self._health_time = now
        self._last_health_log = now

    def _stream_buffer_diagnostic(self):
        if (not self._uses_local_media_transport() or
                not self._stream_buffer_configured):
            return ""
        if is_oe_alliance_profile():
            return " stream_backend=oe-alliance-direct-http"
        try:
            service = self.session.nav.getCurrentService()
            streamed = service.streamed()
            charge = list(streamed.getBufferCharge()) if streamed else []
            if charge:
                self._stream_buffer_charge = charge
        except Exception:
            charge = self._stream_buffer_charge or []
        return " stream_buffer=%s" % (charge or "configured")

    def _media_clock_diagnostic(self):
        """Report native video-clock progress; never affects playback."""
        if (not self._uses_local_media_transport() or
                not self._is_local(self._current_ref())):
            self._clock_pcr = None
            self._clock_video = None
            return ""
        pcr = read_media_pts("/sys/class/tsync/pts_pcrscr")
        video = read_media_pts("/sys/class/tsync/pts_video")
        if pcr is None or video is None:
            self._clock_pcr = None
            self._clock_video = None
            return " media_clock=unavailable"
        pcr_delta = media_pts_delta(pcr, self._clock_pcr)
        video_delta = media_pts_delta(video, self._clock_video)
        self._clock_pcr = pcr
        self._clock_video = video
        if not pcr_delta or video_delta is None or pcr_delta > 90000 * 120:
            return " media_clock=baseline"
        ratio = video_delta * 100.0 / pcr_delta
        return " media_clock=%.1f%% pcr_step=%d vpts_step=%d" % (
            ratio, pcr_delta, video_delta
        )

    def _pipeline_failed(self, message):
        if self._stream_auth_blocked:
            return
        self._log(message)
        age = time.time() - self._pipeline_started_at
        if (self.original_ref is not None and age < 30 and
                self._startup_retry_count < MAX_PIPELINE_RETRIES):
            self._startup_retry_count += 1
            attempt = self._startup_retry_count
            ref = self.original_ref
            delay = min(6000, 1500 * attempt)
            self._log(
                "Transient startup failure; retry %d/%d in %dms" %
                (attempt, MAX_PIPELINE_RETRIES, delay)
            )
            self.active = False
            self.switching = True
            # restart_timer and stream_buffer_timer stay armed: this path is
            # about to retry the pipeline rather than tear it down.
            self._stop_timers(
                self.switch_timer, self.poll_timer,
                self.volume_apply_timer, self.signal_timer,
            )
            self._cleanup_processes()
            current = self._current_ref()
            if self.original_ref is not None and (
                    current is None or self._is_local(current)):
                try:
                    self.session.nav.playService(self.original_ref)
                except Exception as error:
                    self._log("Could not restore service before retry: %s" %
                              error)
            self.original_audio_pid = None
            self._pending_restart_ref = ref
            self._set_status(
                "Retrying (%d/%d)..." %
                (attempt, MAX_PIPELINE_RETRIES)
            )
            self.restart_timer.start(delay, True)
            return
        self._schedule_background_recovery(message)

    def _schedule_background_recovery(self, message):
        """Keep e2dub armed after a CAM/streamproxy startup failure.

        A paid channel may briefly return HTTP 502 until its entitlement and
        audio track are ready.  We restore the real service, keep watching for
        zaps and retry in the background instead of calling the user-facing
        stop(), which intentionally disables every timer.
        """
        if self._stream_auth_blocked:
            return
        self._log("Pipeline unavailable; staying armed: %s" % message)
        self.active = False
        self.switching = True
        # menu_close_timer stays armed so an open menu still closes itself
        # while recovery runs in the background.
        self._stop_timers(
            self.switch_timer, self.restart_timer, self.poll_timer,
            self.volume_apply_timer, self.stream_buffer_timer,
            self.signal_timer, self.process_reap_timer,
        )
        self._cleanup_processes()
        current = self._current_ref()
        if self.original_ref is not None and (
                current is None or self._is_local(current)):
            try:
                self.session.nav.playService(self.original_ref)
            except Exception as error:
                self._log("Could not restore service before recovery: %s" % error)
        self.original_audio_pid = None
        self._pending_restart_ref = self.original_ref
        self.switching = False
        self._set_status(
            "Channel unavailable - retrying..."
        )
        if self.enabled:
            # Polling lets a zap override the stale failed reference at once;
            # the one-shot timer also retries the same card channel after the
            # CAM has had time to descramble it.
            self.poll_timer.start(2000, False)
            if self._background_retry_count < MAX_BACKGROUND_RETRIES:
                self._background_retry_count += 1
                self.restart_timer.start(10000, True)
            else:
                self._log(
                    "Automatic recovery limit reached; waiting for a channel "
                    "change or manual restart"
                )
                self._set_status(
                    "Unavailable - change channel"
                )
            if not self._recovery_notice_shown:
                self._recovery_notice_shown = True
                self._notify(
                    "Channel is not ready; e2dub will retry", timeout=4
                )

    def stop(self, show_message=False, reason="requested"):
        was_enabled = self.enabled
        self.enabled = False
        self._connection_retry_since = 0.0
        self._connection_fallback_active = False
        self._connection_notice_shown = False
        self._connection_probe_active = False
        self._signal_waiting = False
        self._signal_wait_ref = None
        self._signal_locked_samples = 0
        self._signal_lost_samples = 0
        self._signal_notice_shown = False
        self.active = False
        self.switching = True
        self._stop_all_timers()
        self._cleanup_processes()
        self._release_tuner()
        self._hide_subtitles()
        self._close_startup_wait()
        current = self._current_ref()
        if self.original_ref is not None and (current is None or self._is_local(current)):
            try:
                self.session.nav.playService(self.original_ref)
            except Exception as error:
                self._log("Could not restore service: %s" % error)
        try:
            if os.path.exists(ORIGINAL_REF_FILE):
                os.unlink(ORIGINAL_REF_FILE)
        except Exception:
            pass
        self.switching = False
        self._set_status("Stopped")
        if was_enabled:
            self._log("Stopped cleanly (reason=%s)" % reason)
        if show_message:
            try:
                self.session.open(
                    MessageBox,
                    "e2dub stopped. Check %s" % LOG_FILE,
                    MessageBox.TYPE_ERROR,
                )
            except Exception:
                pass

    def shutdown_now(self, reason="Enigma2 shutdown"):
        """Synchronous, notification-free teardown for receiver shutdown.

        Enigma2 must never wait for Gemini sockets, FFmpeg pipes or Python
        worker threads. Child processes live in isolated process groups, so a
        direct SIGKILL is deterministic and does not touch unrelated services.
        """
        self.enabled = False
        self.active = False
        self.switching = True
        self._connection_retry_since = 0.0
        self._connection_fallback_active = False
        self._connection_notice_shown = False
        self._connection_probe_active = False
        self._signal_waiting = False
        self._signal_wait_ref = None
        self._stop_all_timers()
        self._kill_processes_now()
        # stopRecordService() is a local, synchronous Enigma2 call, so it is
        # safe here.  Without it a tuner reservation would survive into
        # standby and keep claiming a frontend.
        try:
            self._release_tuner()
        except Exception:
            pass
        try:
            self._hide_subtitles()
        except Exception:
            pass
        # Do not call playService(), stopTimeshift(), MessageBox or any network
        # operation here: Enigma2 is already leaving its normal run state.
        self.startup_dialog = None
        self._remove_state_files(include_original_ref=True)
        if self.log_handle is not None:
            try:
                self.log_handle.close()
            except Exception:
                pass
            self.log_handle = None

    def _kill_processes_now(self):
        """Kill all e2dub-owned process groups immediately, without waits."""
        processes = self._owned_processes()
        for process in processes:
            if process is None:
                continue
            try:
                if is_oe_alliance_profile():
                    process.kill()
                else:
                    os.killpg(process.pid, signal.SIGKILL)
            except Exception:
                try:
                    process.kill()
                except Exception:
                    pass
        self.helper_process = None
        self.capture_tap_process = None
        self.capture_decode_process = None
        self.capture_process = None
        self.playback_process = None
        self.relay_process = None
        self.http_process = None
        self._clear_engine_process_refs()
        self._preferred_local_audio_track = 0
        self._selected_local_audio_track = None
        self._local_audio_track_signature = None
        self._audio_fallback_active = False
        self._audio_fallback_reason = ""
        self._health_ticks = None
        self._health_time = None
        self._last_health_log = 0.0
        self._local_listener_wait_started_at = 0.0
        self._stream_buffer_configured = False
        self._stream_buffer_attempts = 0
        self._stream_buffer_charge = None
        self._connection_probe_active = False
        self._http_client_missing_since = 0.0

    def _owned_processes(self):
        # Engine.start can fail before aliases are published to the controller.
        # Include those partially started workers so retries cannot leak them.
        processes = [
            self.helper_process, self.capture_decode_process,
            self.capture_process, self.capture_tap_process,
            self.http_process,
            self.playback_process, self.relay_process,
        ]
        for engine in (self.audio_engine, self.subtitle_engine):
            processes.extend(engine.values())
        owned = []
        for process in processes:
            if process is not None and all(process is not old for old in owned):
                owned.append(process)
        return owned

    def _reserve_record_service(self, ref):
        """Reserve a record service, marked as streaming where supported.

        OE-Alliance enigma2 accepts pNavigation.isStreaming as a third
        recordService() argument.  That flag keeps the reservation out of
        getRecordings(), so Enigma2 never claims a recording is in progress
        and never warns the user at standby or shutdown.  Older images such as
        opendreambox 2.6.0 expose neither the flag nor the argument, so fall
        back to the plain two- and one-argument forms.
        """
        streaming_type = None
        try:
            from enigma import pNavigation
            streaming_type = getattr(pNavigation, "isStreaming", None)
        except Exception:
            streaming_type = None
        if streaming_type is not None:
            try:
                service = self.session.nav.recordService(
                    ref, False, streaming_type
                )
                if service is not None:
                    return service, True
            except Exception:
                # Image accepts the flag's name but not the signature.
                pass
        for arguments in ((ref, False), (ref,)):
            try:
                return self.session.nav.recordService(*arguments), False
            except TypeError:
                continue
        return None, False

    def _prepare_streaming(self, service):
        """Call prepareStreaming() across the OE-Alliance/DreamOS signatures."""
        prepare = getattr(service, "prepareStreaming", None)
        if prepare is None:
            return 0
        try:
            return prepare()
        except TypeError:
            # Newer OE-Alliance exposes prepareStreaming(descramble, includeecm).
            return prepare(True, False)

    def _pin_tuner(self, ref):
        """Hold the original service's frontend while playback zaps elsewhere.

        Enigma2 frees the frontend as soon as playService() moves to the local
        stream, which silences every raw DVB demux filter the relay depends on.
        A record service on the already tuned transponder keeps the allocation
        alive and costs no additional tuner, which is exactly how Enigma2's own
        streamproxy kept the source alive in earlier releases.
        """
        if ref is None:
            return
        ref_text = ref.toString()
        if getattr(self, "_tuner_hold", None) is not None:
            if getattr(self, "_tuner_hold_ref", "") == ref_text:
                return
            self._release_tuner()
        try:
            service, streaming = self._reserve_record_service(ref)
        except Exception as error:
            self._log("Tuner reservation unavailable: %s" % error)
            return
        if service is None:
            self._log("Tuner reservation refused by Enigma2; no free slot")
            return
        try:
            # Enigma2's own Components/Sources/StreamService.py ignores this
            # RESULT, so only note a non-zero value instead of giving up the
            # reservation the direct DVB capture depends on.
            result = self._prepare_streaming(service)
            if result:
                self._log("prepareStreaming returned %s; continuing" % result)
            service.start()
        except Exception as error:
            self._log("Tuner reservation failed: %s" % error)
            try:
                self.session.nav.stopRecordService(service)
            except Exception:
                pass
            return
        self._tuner_hold = service
        self._tuner_hold_ref = ref_text
        self._log(
            "Tuner pinned for direct DVB capture (streaming_flag=%s): %s" %
            ("yes" if streaming else "no", ref_text)
        )

    def _release_tuner(self):
        service = getattr(self, "_tuner_hold", None)
        self._tuner_hold = None
        self._tuner_hold_ref = ""
        if service is None:
            return
        try:
            self.session.nav.stopRecordService(service)
            self._log("Tuner reservation released")
        except Exception as error:
            self._log("Could not release tuner reservation: %s" % error)

    def _cleanup_processes(self):
        try:
            self.stream_buffer_timer.stop()
        except Exception:
            pass
        processes = self._owned_processes()
        self._reap_retired_processes()
        for process in processes:
            if process is None or process.poll() is not None:
                continue
            try:
                if is_oe_alliance_profile():
                    process.terminate()
                else:
                    os.killpg(process.pid, signal.SIGTERM)
            except Exception:
                try:
                    process.terminate()
                except Exception:
                    pass
        # Do not wait in Enigma2's GUI/timer thread. These workers are
        # stateless and can be killed immediately if TERM is not yet observed.
        for process in processes:
            if process is not None and process.poll() is None:
                try:
                    if is_oe_alliance_profile():
                        process.kill()
                    else:
                        os.killpg(process.pid, signal.SIGKILL)
                except Exception:
                    try:
                        process.kill()
                    except Exception:
                        pass
            if process is not None:
                try:
                    still_running = process.poll() is None
                except Exception:
                    still_running = False
                if still_running:
                    self._retired_processes.append(process)
        if self._retired_processes:
            # poll() reaps an exited child but it may still be alive in the
            # same scheduler tick as SIGKILL.  Keep this tiny timer independent
            # from the main poll timer, which is stopped when the plugin stops.
            try:
                self.process_reap_timer.start(100, False)
            except Exception:
                pass
        self.helper_process = None
        self.capture_tap_process = None
        self.capture_decode_process = None
        self.capture_process = None
        self.playback_process = None
        self.relay_process = None
        self.http_process = None
        self._clear_engine_process_refs()
        self._preferred_local_audio_track = 0
        self._selected_local_audio_track = None
        self._local_audio_track_signature = None
        self._audio_fallback_active = False
        self._audio_fallback_reason = ""
        self._health_ticks = None
        self._health_time = None
        self._last_health_log = 0.0
        self._local_listener_wait_started_at = 0.0
        self._stream_buffer_configured = False
        self._stream_buffer_attempts = 0
        self._stream_buffer_charge = None
        self._connection_probe_active = False
        self._http_client_missing_since = 0.0
        # stop() removes ORIGINAL_REF_FILE itself, but only after it has used
        # the reference to restore the viewer's own service.
        self._remove_state_files()
        if self.log_handle is not None:
            try:
                self.log_handle.close()
            except Exception:
                pass
            self.log_handle = None

    def _reap_retired_processes(self):
        remaining = []
        for process in self._retired_processes:
            try:
                if process.poll() is None:
                    remaining.append(process)
            except Exception:
                pass
        self._retired_processes = remaining
        if not remaining:
            try:
                self.process_reap_timer.stop()
            except Exception:
                pass

    def _error(self, text):
        text = native_ui_text(text)
        self._set_status(text)
        try:
            self.session.open(MessageBox, text, MessageBox.TYPE_ERROR)
        except Exception:
            pass


def get_controller(session):
    global CONTROLLER
    if CONTROLLER is None or CONTROLLER.session is not session:
        if CONTROLLER is not None and CONTROLLER.enabled:
            CONTROLLER.stop(reason="Enigma2 session replaced")
        CONTROLLER = E2DubController(session)
    return CONTROLLER


VOLUME_PIXMAPS = ",".join(
    os.path.join(PLUGIN_DIR, "volume_%02d.png" % index)
    for index in range(21)
)
SUBTITLE_PANGO_VIEW = "/usr/bin/pango-view"
SUBTITLE_RASTER_DIR = "/tmp/e2dub-subtitle-raster"


class E2DubSubtitleOverlay(Screen):
    """Lightweight persistent overlay fed by Gemini output transcription."""

    subtitle_font_name = FONT_NAME
    skinName = ["E2DubPersianSubtitleV0406"]
    skin = """
        <screen name="E2DubPersianSubtitleV0406" position="center,430" size="1100,260" flags="wfNoBorder" backgroundColor="#FF000000" zPosition="20">
            <widget name="subtitle_background" position="0,0" size="1100,260" backgroundColor="#8C000000" transparent="0" zPosition="1" />
            <widget name="subtitle_bitmap" position="0,0" size="1100,260" transparent="1" zPosition="2" />
            <widget name="subtitle" position="0,0" size="1100,130" font="Regular;76" foregroundColor="#FFFF00" backgroundColor="#FF000000" transparent="1" halign="center" valign="center" noWrap="1" zPosition="2" />
            <widget name="subtitle_line2" position="0,130" size="1100,130" font="Regular;76" foregroundColor="#FFFF00" backgroundColor="#FF000000" transparent="1" halign="center" valign="center" noWrap="1" zPosition="2" />
        </screen>
    """

    def __init__(self, session):
        Screen.__init__(self, session)
        self["subtitle_background"] = Label("")
        self._raster_available = bool(
            SubtitlePixmap is not None and LoadPixmap is not None and
            os.path.isfile(SUBTITLE_PANGO_VIEW)
        )
        if self._raster_available:
            self["subtitle_bitmap"] = SubtitlePixmap()
        else:
            self["subtitle_bitmap"] = Label("")
        self["subtitle_bitmap"].hide()
        # One label per rendered line.  Enigma2 converts RTL text to visual
        # order with fribidi before it lays out lines, so a single label given
        # a two-line string comes back with the lines swapped: viewers saw the
        # end of a sentence above its beginning.  Feeding each line to its own
        # single-line label makes that reordering impossible.
        self["subtitle"] = Label("")
        self["subtitle_line2"] = Label("")
        self["subtitle_background"].hide()
        self["subtitle_line2"].hide()
        self._subtitle_epoch = None
        self._seen_revisions = {}
        self._pending_turns = {}
        self._displayed_turn = None
        self._displayed_revision = None
        self._displayed_final = False
        self._displayed_text = ""
        self._subtitle_visible = False
        self._raster_displayed = False
        self._raster_generation = 0
        self._raster_sequence = 0
        self._raster_jobs = []
        self._raster_current_path = None
        self._raster_size = (0, 0)
        self._overlay_width = 1100
        self._overlay_height = 260
        self._fontconfig_path = None
        if self._raster_available:
            try:
                self._prepare_subtitle_rasterizer()
            except Exception as error:
                self._raster_available = False
                safe_log("Subtitle Pango renderer unavailable: %s" % error)
        self._shown_at = 0.0
        self._last_update_at = 0.0
        self._last_availability_clamp_ms = 0
        self.timer = eTimer()
        self.timer_conn = connect_timer(self.timer, self._refresh)
        self.onClose.append(self._on_close)
        self.onLayoutFinish.append(self._layout)
        self.timer.start(SUBTITLE_OVERLAY_POLL_MS, False)

    def _layout(self):
        self.apply_color()
        self.apply_font()
        self.apply_position()
        self.apply_background()

    def apply_position(self):
        if getDesktop is None or ePoint is None or eSize is None:
            return
        try:
            size = getDesktop(0).size()
            desktop_width = int(size.width())
            desktop_height = int(size.height())
            width = int(desktop_width * 0.90)
            self._overlay_width = width
            controller = get_controller(self.session)
            size_key = controller.subtitle_font_size()
            points = int(SUBTITLE_FONT_SIZES[size_key][1])
            # Two SRT-like lines, as in 1.0.8: a three-line reservation made
            # the background cover far more of the picture than viewers wanted.
            # e2dub_subtitle_helper.SUBTITLE_CUE_MAX_LINES must match this, or
            # wrapped cues lose their final line off the bottom of the window.
            requested_height = (
                int(points * SUBTITLE_OVERLAY_MAX_LINES * 1.25) + 24
            )
            height = max(120, min(int(desktop_height * 0.22), requested_height))
            self._overlay_height = height
            left = int((desktop_width - width) / 2)
            percent = controller.subtitle_position()
            travel = max(0, desktop_height - height)
            top = int(travel * percent / 100.0)
            top = max(0, min(desktop_height - height, top))
            self.instance.resize(eSize(width, height))
            self.instance.move(ePoint(left, top))
            self["subtitle_background"].instance.resize(eSize(width, height))
            # Each line owns its own band of the window, stacked top to bottom.
            line_height = int(height / SUBTITLE_OVERLAY_MAX_LINES)
            self["subtitle"].instance.resize(eSize(width, line_height))
            self["subtitle"].instance.move(ePoint(0, 0))
            self["subtitle_line2"].instance.resize(eSize(width, line_height))
            self["subtitle_line2"].instance.move(ePoint(0, line_height))
            self._position_subtitle_bitmap()
        except Exception as error:
            safe_log("Could not size subtitle overlay: %s" % error)

    def apply_color(self):
        try:
            key = get_controller(self.session).subtitle_color()
            if gRGB is not None:
                for widget in ("subtitle", "subtitle_line2"):
                    self[widget].instance.setForegroundColor(
                        gRGB(SUBTITLE_COLORS[key][1])
                    )
            if self._displayed_text:
                self._queue_subtitle_raster(self._displayed_text)
        except Exception as error:
            safe_log("Could not set subtitle foreground color: %s" % error)

    def apply_background(self):
        if gRGB is None:
            return
        try:
            opacity = get_controller(
                self.session
            ).subtitle_background_opacity()
            # Enigma2 uses inverse alpha: 0 is opaque and 255 transparent.
            alpha = int(round(255.0 * (100 - opacity) / 100.0))
            self["subtitle_background"].instance.setBackgroundColor(
                gRGB((alpha << 24) | 0x000000)
            )
        except Exception as error:
            safe_log("Could not set subtitle background: %s" % error)

    def apply_font_size(self):
        self.apply_font()
        self.apply_position()

    def apply_font(self):
        if gFont is None:
            return
        try:
            controller = get_controller(self.session)
            size_key = controller.subtitle_font_size()
            font_key = controller.subtitle_font()
            if font_key not in REGISTERED_FONT_KEYS:
                font_key = next(iter(sorted(REGISTERED_FONT_KEYS)),
                                SUBTITLE_FONT_DEFAULT)
            points = SUBTITLE_FONT_SIZES[size_key][1]
            self.subtitle_font_name = FONT_OPTIONS[font_key][1]
            for widget in ("subtitle", "subtitle_line2"):
                self[widget].instance.setFont(
                    gFont(self.subtitle_font_name, points)
                )
            if self._displayed_text:
                self._queue_subtitle_raster(self._displayed_text)
        except Exception as error:
            safe_log("Could not set subtitle font: %s" % error)

    def displayed_text(self):
        """Return what is currently on screen, as one logical string."""
        lines = [self["subtitle"].text, self["subtitle_line2"].text]
        return "\n".join(line for line in lines if line)

    def _paint_subtitle(self, text):
        """Put each wrapped line into its own label, never one joined string."""
        lines = (text or "").split("\n")
        self["subtitle"].setText(native_ui_text(lines[0] if lines else ""))
        self["subtitle_line2"].setText(
            native_ui_text(lines[1] if len(lines) > 1 else "")
        )
        if text:
            self._queue_subtitle_raster(text)
        else:
            self._raster_generation += 1

    def _prepare_subtitle_rasterizer(self):
        if not os.path.isdir(SUBTITLE_RASTER_DIR):
            os.makedirs(SUBTITLE_RASTER_DIR)
        cache_dir = os.path.join(SUBTITLE_RASTER_DIR, "font-cache")
        if not os.path.isdir(cache_dir):
            os.makedirs(cache_dir)
        config_path = os.path.join(SUBTITLE_RASTER_DIR, "fonts.conf")
        config_text = (
            '<?xml version="1.0"?>\n'
            '<!DOCTYPE fontconfig SYSTEM "fonts.dtd">\n'
            '<fontconfig><dir>%s</dir><cachedir>%s</cachedir></fontconfig>\n'
        ) % (PLUGIN_DIR, cache_dir)
        with open(config_path, "wb") as handle:
            handle.write(config_text.encode("utf-8"))
        self._fontconfig_path = config_path

    def _queue_subtitle_raster(self, text):
        if not self._raster_available or not text:
            return
        try:
            controller = get_controller(self.session)
            font_key = controller.subtitle_font()
            family = SUBTITLE_RENDER_FAMILIES.get(
                font_key, SUBTITLE_RENDER_FAMILIES[SUBTITLE_FONT_DEFAULT]
            )
            size_key = controller.subtitle_font_size()
            points = int(SUBTITLE_FONT_SIZES[size_key][1])
            color_key = controller.subtitle_color()
            color = SUBTITLE_COLORS[color_key][1] & 0xFFFFFF
            width = max(1, int(self._overlay_width) - 4)
            self._raster_sequence += 1
            sequence = self._raster_sequence
            stem = "cue-%d-%06d" % (os.getpid(), sequence)
            input_path = os.path.join(SUBTITLE_RASTER_DIR, stem + ".txt")
            output_path = os.path.join(SUBTITLE_RASTER_DIR, stem + ".png")
            value = text if isinstance(text, TEXT_TYPE) else text.decode(
                "utf-8", "replace"
            )
            with open(input_path, "wb") as handle:
                handle.write(value.encode("utf-8"))
            environment = os.environ.copy()
            environment["FONTCONFIG_FILE"] = self._fontconfig_path
            arguments = [
                SUBTITLE_PANGO_VIEW, "--no-display", "--pixels", "--dpi=72",
                "--font=%s %d" % (family, points),
                "--foreground=#%06X" % color,
                "--background=transparent", "--margin=2",
                "--width=%d" % width, "--wrap=word-char", "--align=center",
                "--rtl", "--output=" + output_path, input_path,
            ]
            null = open(os.devnull, "wb")
            try:
                process = subprocess.Popen(
                    arguments, stdin=null, stdout=null, stderr=null,
                    env=environment, close_fds=True,
                )
            finally:
                null.close()
            self._raster_generation += 1
            self._raster_jobs.append({
                "generation": self._raster_generation,
                "process": process,
                "input": input_path,
                "output": output_path,
            })
        except Exception as error:
            self._raster_available = False
            safe_log("Could not start subtitle Pango rendering: %s" % error)

    def _position_subtitle_bitmap(self):
        if not self._raster_displayed or ePoint is None or eSize is None:
            return
        try:
            image_width, image_height = self._raster_size
            self["subtitle_bitmap"].instance.move(ePoint(
                max(0, int((self._overlay_width - image_width) / 2)),
                max(0, int((self._overlay_height - image_height) / 2)),
            ))
        except Exception:
            pass

    def _finish_subtitle_raster(self, job):
        path = job["output"]
        try:
            with open(path, "rb") as handle:
                header = handle.read(24)
            if len(header) < 24 or header[:8] != b"\x89PNG\r\n\x1a\n":
                raise ValueError("Pango did not produce a PNG image")
            image_width, image_height = struct.unpack(">II", header[16:24])
            if image_width <= 0 or image_height <= 0:
                raise ValueError("Pango produced an empty subtitle image")
            desktop = getDesktop(0) if getDesktop is not None else None
            pixmap = LoadPixmap(path, desktop=desktop, cached=False)
            if pixmap is None:
                raise ValueError("Enigma2 could not load the subtitle image")
            self["subtitle_bitmap"].setPixmap(pixmap)
            self["subtitle_bitmap"].instance.resize(
                eSize(image_width, image_height)
            )
            self._raster_size = (image_width, image_height)
            self["subtitle_bitmap"].instance.move(ePoint(
                max(0, int((self._overlay_width - image_width) / 2)),
                max(0, int((self._overlay_height - image_height) / 2)),
            ))
            self._raster_displayed = True
            if self._subtitle_visible:
                self["subtitle_bitmap"].show()
                self["subtitle"].hide()
                self["subtitle_line2"].hide()
            safe_log("Subtitle raster ready: renderer=Pango size=%dx%d" % (
                image_width, image_height,
            ))
        except Exception as error:
            self._raster_available = False
            self._raster_displayed = False
            if self._subtitle_visible:
                self["subtitle_bitmap"].hide()
                self["subtitle"].show()
                if self["subtitle_line2"].text:
                    self["subtitle_line2"].show()
            safe_log("Subtitle Pango render failed; using Enigma2 text: %s" % error)
        finally:
            for candidate in (job["input"], job["output"]):
                try:
                    os.unlink(candidate)
                except OSError:
                    pass

    def _poll_subtitle_raster_jobs(self):
        pending = []
        for job in self._raster_jobs:
            process = job["process"]
            result = process.poll()
            if result is None:
                pending.append(job)
                continue
            if (job["generation"] == self._raster_generation and
                    self._subtitle_visible):
                if result == 0:
                    self._finish_subtitle_raster(job)
                else:
                    self._raster_available = False
                    self._raster_displayed = False
                    self["subtitle_bitmap"].hide()
                    self["subtitle"].show()
                    if self["subtitle_line2"].text:
                        self["subtitle_line2"].show()
                    for candidate in (job["input"], job["output"]):
                        try:
                            os.unlink(candidate)
                        except OSError:
                            pass
                    safe_log(
                        "Subtitle Pango process exited with status %s; "
                        "using Enigma2 text" % result
                    )
            else:
                for candidate in (job["input"], job["output"]):
                    try:
                        os.unlink(candidate)
                    except OSError:
                        pass
        self._raster_jobs = pending

    def _stop_subtitle_raster_jobs(self):
        self._raster_generation += 1
        for job in self._raster_jobs:
            try:
                job["process"].terminate()
            except Exception:
                pass
            for candidate in (job["input"], job["output"]):
                try:
                    os.unlink(candidate)
                except OSError:
                    pass
        self._raster_jobs = []

    def _show_subtitle(self):
        self._subtitle_visible = True
        if get_controller(self.session).subtitle_background_opacity() > 0:
            self["subtitle_background"].show()
        else:
            self["subtitle_background"].hide()
        if self._raster_displayed and self._raster_available:
            self["subtitle_bitmap"].show()
            self["subtitle"].hide()
            self["subtitle_line2"].hide()
        else:
            self["subtitle_bitmap"].hide()
            self["subtitle"].show()
            # An empty second line must not reserve a visible band of picture.
            if self["subtitle_line2"].text:
                self["subtitle_line2"].show()
            else:
                self["subtitle_line2"].hide()

    def _hide_subtitle(self):
        self._subtitle_visible = False
        self._raster_displayed = False
        self._raster_generation += 1
        self["subtitle_background"].hide()
        self["subtitle_bitmap"].hide()
        self["subtitle"].hide()
        self["subtitle_line2"].hide()

    def _reading_target_seconds(self, text):
        length = len((text or "").replace("\n", " ").strip())
        target = float(length) / SUBTITLE_READING_CHARS_PER_SECOND
        return max(
            SUBTITLE_READING_MIN_SECONDS,
            min(SUBTITLE_READING_MAX_SECONDS, target),
        )

    def _display_timeout_seconds(self):
        return max(SUBTITLE_DISPLAY_SECONDS,
                   self._reading_target_seconds(self._displayed_text))

    def _refresh(self):
        try:
            self._poll_subtitle_raster_jobs()
            with open(SUBTITLE_STATE_FILE, "rb") as handle:
                raw = handle.read(65536)
            if not isinstance(raw, str):
                raw = raw.decode("ascii", "replace")
            state = json.loads(raw)
            now = steady_time()
            user_offset = get_controller(self.session).subtitle_overlay_delay()
            epoch = state.get("epoch")
            if epoch != self._subtitle_epoch:
                self._paint_subtitle("")
                self._hide_subtitle()
                self._subtitle_epoch = epoch
                self._seen_revisions = {}
                self._pending_turns = {}
                self._displayed_turn = None
                self._displayed_revision = None
                self._displayed_final = False
                self._displayed_text = ""
                self._shown_at = 0.0
                self._last_update_at = 0.0

            events = state.get("events")
            if not isinstance(events, list):
                events = [state]
            for event in events:
                try:
                    turn_id = int(event.get("turn_id", event.get("sequence", 0)))
                    revision = int(event.get("revision", event.get("sequence", 0)))
                except (TypeError, ValueError):
                    continue
                if revision <= int(self._seen_revisions.get(turn_id, -1)):
                    continue
                self._seen_revisions[turn_id] = revision
                available_value = event.get("available_monotonic")
                if available_value is None:
                    available_value = event.get("updated_monotonic")
                if available_value is None:
                    available = now + (
                        float(event.get("updated", time.time())) - time.time()
                    )
                else:
                    available = float(available_value)
                requested_due = available + float(user_offset)
                due_at = max(available, requested_due)
                clamp_ms = max(0.0, available - requested_due) * 1000.0
                self._last_availability_clamp_ms = int(round(clamp_ms))
                text = (event.get("text") or "").strip()
                # A legacy event carries no "final" key and was always
                # committed text, so absence must mean final.  Only an explicit
                # false marks one of the current helper's previews.
                final = bool(event.get("final", True))
                # 1.0.8 display model: the helper marks a revision final at a
                # real sentence/size/turn boundary and emits provisional
                # previews in between.  Showing the previews is what made the
                # subtitle visibly rewrite itself while being read, so drop
                # them and display only committed text.
                if not final:
                    continue
                if (self._displayed_turn is not None and
                        turn_id < self._displayed_turn):
                    continue
                # Do not resurrect an old subtitle after opening/recovering the
                # overlay. A busy GUI may be a little late, but multi-second
                # stale text is worse than dropping that already-missed turn.
                if now - due_at > SUBTITLE_MAX_EVENT_LATENESS_SECONDS:
                    # A newer but already-missed turn supersedes anything
                    # currently visible; never leave unrelated old text up.
                    continue
                self._pending_turns[turn_id] = (
                    due_at, revision, text, final, available,
                )
                # Keep an ordered window so a fast speaker change is not lost,
                # but never allow an unbounded live-subtitle queue.
                pending_keys = sorted(self._pending_turns)
                while len(pending_keys) > SUBTITLE_PENDING_TURNS_MAX:
                    oldest = pending_keys.pop(0)
                    self._pending_turns.pop(oldest, None)
                if len(self._seen_revisions) > SUBTITLE_SEEN_REVISIONS_MAX:
                    keep = sorted(
                        self._seen_revisions
                    )[-SUBTITLE_SEEN_REVISIONS_KEEP:]
                    self._seen_revisions = dict(
                        (key, self._seen_revisions[key]) for key in keep
                    )

            due_candidates = []
            for turn_id, item in list(self._pending_turns.items()):
                if (self._displayed_turn is not None and
                        turn_id < self._displayed_turn):
                    self._pending_turns.pop(turn_id, None)
                    continue
                if item[0] <= now:
                    due_candidates.append((turn_id, item))

            # Revisions of the currently visible sentence update in-place.
            # They must not restart its reading clock or flicker the overlay.
            same_turn = [
                value for value in due_candidates
                if value[0] == self._displayed_turn
            ]
            if same_turn:
                turn_id, item = max(
                    same_turn, key=lambda value: value[1][1]
                )
                due_at, revision, text, final, _available = item
                self._pending_turns.pop(turn_id, None)
                self._displayed_revision = revision
                self._displayed_final = final
                if text != self._displayed_text:
                    self._shown_at = now
                self._displayed_text = text
                self._last_update_at = now
                self._paint_subtitle(text)
                if text:
                    self._show_subtitle()
                else:
                    self._hide_subtitle()
                due_candidates = [
                    value for value in due_candidates
                    if value[0] != turn_id
                ]

            if due_candidates:
                # Preserve natural dialogue order.  Skipping ahead is a last
                # resort: it silently destroys sentences, so it may only run
                # when the queue is genuinely full and can no longer be drained
                # in order.  A merely busy exchange must be played in full.
                due_candidates.sort(key=lambda value: (value[0], value[1][1]))
                turn_id, item = due_candidates[0]
                due_at, revision, text, final, _available = item
                consumed_turns = [turn_id]
                # Fast dialogue often yields two short final phrases about a
                # second apart. Each needs a two-second reading floor, so
                # showing them separately would either build delay or discard
                # one. Put two one-line phrases in the existing two-line box.
                # Their order remains explicit and the shared reading target
                # grows with their combined character count.
                if (len(due_candidates) > 1 and text and
                        "\n" not in text):
                    next_turn, next_item = due_candidates[1]
                    next_text = next_item[2]
                    line_budget = get_controller(
                        self.session
                    ).subtitle_line_budget()
                    if (next_text and next_text != text and
                            "\n" not in next_text and
                            len(text) <= line_budget and
                            len(next_text) <= line_budget):
                        text = text + "\n" + next_text
                        turn_id = next_turn
                        revision = next_item[1]
                        final = bool(final and next_item[3])
                        consumed_turns.append(next_turn)
                can_switch = True
                if self._displayed_turn is not None and self._shown_at:
                    current_age = max(0.0, now - self._shown_at)
                    reading_target = self._reading_target_seconds(
                        self._displayed_text
                    )
                    if current_age < reading_target:
                        can_switch = False

                if can_switch:
                    previous_hold_ms = int(max(
                        0.0, now - self._shown_at
                    ) * 1000.0) if self._shown_at else 0
                    for consumed_turn in consumed_turns:
                        self._pending_turns.pop(consumed_turn, None)
                    self._displayed_turn = turn_id
                    self._displayed_revision = revision
                    self._displayed_final = final
                    self._displayed_text = text
                    self._shown_at = now
                    self._last_update_at = now
                    self._paint_subtitle(text)
                    if text:
                        self._show_subtitle()
                    else:
                        self._hide_subtitle()
                    safe_log(
                        "Subtitle cue displayed: turn=%d chars=%d lines=%d "
                        "previous_hold_ms=%d" % (
                            turn_id, len(text),
                            len(text.split("\n")) if text else 0,
                            previous_hold_ms,
                        )
                    )
            elif (self._last_update_at and
                  now - self._last_update_at > self._display_timeout_seconds()):
                self._hide_subtitle()
        except Exception:
            # Missing/partially replaced state must never affect live DVB.
            try:
                if (self._last_update_at and
                        steady_time() - self._last_update_at > self._display_timeout_seconds()):
                    self._hide_subtitle()
            except Exception:
                pass

    def _on_close(self):
        try:
            self.timer.stop()
        except Exception:
            pass
        self._stop_subtitle_raster_jobs()


class E2DubSubtitleCompatOverlay(E2DubSubtitleOverlay):
    """Fallback renderer if an image does not export Enigma2 addFont()."""

    subtitle_font_name = "Regular"
    skinName = ["E2DubPersianSubtitleCompatV0406"]
    skin = """
        <screen name="E2DubPersianSubtitleCompatV0406" position="center,430" size="1100,260" flags="wfNoBorder" backgroundColor="#FF000000" zPosition="20">
            <widget name="subtitle_background" position="0,0" size="1100,260" backgroundColor="#8C000000" transparent="0" zPosition="1" />
            <widget name="subtitle_bitmap" position="0,0" size="1100,260" transparent="1" zPosition="2" />
            <widget name="subtitle" position="0,0" size="1100,130" font="Regular;76" foregroundColor="#FFFF00" backgroundColor="#FF000000" transparent="1" halign="center" valign="center" noWrap="1" zPosition="2" />
            <widget name="subtitle_line2" position="0,130" size="1100,130" font="Regular;76" foregroundColor="#FFFF00" backgroundColor="#FF000000" transparent="1" halign="center" valign="center" noWrap="1" zPosition="2" />
        </screen>
    """


class E2DubScreen(Screen):
    # A unique skin name prevents third-party skins from replacing this
    # plugin's embedded layout with an incompatible screen definition.
    skinName = ["E2DubBuiltinMainV0509"]
    skin = """
        <screen name="E2DubBuiltinMainV0509" position="center,center" size="900,750" title="e2dub" backgroundColor="#101820">
            <eLabel position="0,0" size="900,6" backgroundColor="#24D18B" />
            <widget name="status" position="55,24" size="790,72" font="Regular;26" foregroundColor="#42E6A4" backgroundColor="#172733" transparent="0" halign="center" valign="center" />
            <eLabel position="174,109" size="552,58" backgroundColor="#526875" />
            <widget name="mode_left_border" position="178,113" size="272,50" backgroundColor="#FFFFFF" transparent="0" zPosition="1" />
            <widget name="subtitle_mode" position="184,119" size="260,38" font="Regular;22" foregroundColor="#42E6A4" backgroundColor="#24343E" transparent="0" halign="center" valign="center" zPosition="2" />
            <widget name="mode_right_border" position="450,113" size="272,50" backgroundColor="#FFFFFF" transparent="0" zPosition="1" />
            <widget name="audio_mode" position="456,119" size="260,38" font="Regular;22" foregroundColor="#8296A2" backgroundColor="#1B2932" transparent="0" halign="center" valign="center" zPosition="2" />
            <eLabel position="174,177" size="552,58" backgroundColor="#526875" />
            <widget name="language_left_border" position="178,181" size="272,50" backgroundColor="#FFFFFF" transparent="0" zPosition="1" />
            <widget name="persian_language" position="184,187" size="260,38" font="Regular;22" foregroundColor="#42E6A4" backgroundColor="#24343E" transparent="0" halign="center" valign="center" zPosition="2" />
            <widget name="language_right_border" position="450,181" size="272,50" backgroundColor="#FFFFFF" transparent="0" zPosition="1" />
            <widget name="arabic_language" position="456,187" size="260,38" font="Regular;22" foregroundColor="#8296A2" backgroundColor="#1B2932" transparent="0" halign="center" valign="center" zPosition="2" />
            <widget name="subtitle_color_title" position="145,265" size="195,48" font="Regular;21" foregroundColor="#D7E1E7" transparent="1" halign="right" valign="center" />
            <widget name="color_yellow_border" position="365,265" size="48,48" backgroundColor="#FFFFFF" transparent="0" zPosition="1" />
            <widget name="color_yellow" position="371,271" size="36,36" backgroundColor="#FFFF00" transparent="0" zPosition="2" />
            <widget name="color_red_border" position="445,265" size="48,48" backgroundColor="#FFFFFF" transparent="0" zPosition="1" />
            <widget name="color_red" position="451,271" size="36,36" backgroundColor="#FF4040" transparent="0" zPosition="2" />
            <widget name="color_green_border" position="525,265" size="48,48" backgroundColor="#FFFFFF" transparent="0" zPosition="1" />
            <widget name="color_green" position="531,271" size="36,36" backgroundColor="#40FF40" transparent="0" zPosition="2" />
            <widget name="color_blue_border" position="605,265" size="48,48" backgroundColor="#FFFFFF" transparent="0" zPosition="1" />
            <widget name="color_blue" position="611,271" size="36,36" backgroundColor="#3399FF" transparent="0" zPosition="2" />
            <widget name="color_white_border" position="685,265" size="48,48" backgroundColor="#FFFFFF" transparent="0" zPosition="1" />
            <widget name="color_white" position="691,271" size="36,36" backgroundColor="#E8E8E8" transparent="0" zPosition="2" />
            <widget name="color_black_border" position="765,265" size="48,48" backgroundColor="#FFFFFF" transparent="0" zPosition="1" />
            <widget name="color_black" position="771,271" size="36,36" backgroundColor="#000000" transparent="0" zPosition="2" />
            <widget name="subtitle_size_value" position="365,376" size="448,42" font="Regular;22" foregroundColor="#42E6A4" transparent="1" halign="center" valign="center" />
            <widget name="subtitle_font_title" position="145,330" size="195,42" font="Regular;21" foregroundColor="#D7E1E7" transparent="1" halign="right" valign="center" />
            <widget name="subtitle_font_value" position="365,330" size="448,42" font="Regular;22" foregroundColor="#42E6A4" transparent="1" halign="center" valign="center" />
            <widget name="subtitle_size_title" position="145,376" size="195,42" font="Regular;21" foregroundColor="#D7E1E7" transparent="1" halign="right" valign="center" />
            <widget name="subtitle_position_title" position="145,422" size="195,42" font="Regular;21" foregroundColor="#D7E1E7" transparent="1" halign="right" valign="center" />
            <widget name="subtitle_position_value" position="365,422" size="448,42" font="Regular;22" foregroundColor="#42E6A4" transparent="1" halign="center" valign="center" />
            <widget name="subtitle_background_title" position="145,468" size="195,42" font="Regular;21" foregroundColor="#D7E1E7" transparent="1" halign="right" valign="center" />
            <widget name="subtitle_background_value" position="365,468" size="448,42" font="Regular;22" foregroundColor="#42E6A4" transparent="1" halign="center" valign="center" />
            <widget name="audio_sync_title" position="145,510" size="195,42" font="Regular;21" foregroundColor="#D7E1E7" transparent="1" halign="right" valign="center" />
            <widget name="audio_sync_value" position="365,510" size="448,42" font="Regular;22" foregroundColor="#42E6A4" transparent="1" halign="center" valign="center" />
            <widget name="subtitle_sync_title" position="145,552" size="195,42" font="Regular;21" foregroundColor="#D7E1E7" transparent="1" halign="right" valign="center" />
            <widget name="subtitle_sync_value" position="365,552" size="448,42" font="Regular;22" foregroundColor="#42E6A4" transparent="1" halign="center" valign="center" />
            <eLabel position="40,600" size="820,2" backgroundColor="#28404D" />
            <widget name="volume_title" position="55,608" size="250,40" font="Regular;22" foregroundColor="#D7E1E7" transparent="1" valign="center" />
            <widget name="volume_bar" position="310,615" size="430,26" pixmaps="__VOLUME_PIXMAPS__" alphatest="blend" />
            <widget name="volume_value" position="755,606" size="95,44" font="Regular;27" foregroundColor="#42E6A4" transparent="1" halign="center" valign="center" />
            <eLabel position="40,654" size="820,2" backgroundColor="#28404D" />
            <widget name="help" position="50,658" size="800,36" font="Regular;19" foregroundColor="#AAB8C2" transparent="1" halign="center" valign="center" />
            <widget name="telegram" position="50,708" size="400,30" font="Regular;20" foregroundColor="#42E6A4" transparent="1" halign="left" valign="center" />
            <widget name="version" position="450,708" size="400,30" font="Regular;19" foregroundColor="#71838F" transparent="1" halign="right" valign="center" />
        </screen>
    """.replace("__VOLUME_PIXMAPS__", VOLUME_PIXMAPS)

    def __init__(self, session):
        Screen.__init__(self, session)
        self.controller = get_controller(session)
        self._selection_index = MENU_ROW_OUTPUT_MODE
        # _render_volume_bar also runs from onLayoutFinish; give it a value to
        # read even if a future change reorders __init__.
        self._volume_value = 0
        self["status"] = Label(native_ui_text(self.controller.status))
        self["audio_mode"] = Label("")
        self["subtitle_mode"] = Label("")
        self["mode_left_border"] = Label("")
        self["mode_right_border"] = Label("")
        self["persian_language"] = Label("Persian")
        self["arabic_language"] = Label("Arabic")
        self["language_left_border"] = Label("")
        self["language_right_border"] = Label("")
        self["subtitle_color_title"] = Label("Subtitle color")
        for key in SUBTITLE_COLOR_ORDER:
            self["color_%s_border" % key] = Label("")
            self["color_%s" % key] = Label("")
        self["subtitle_size_title"] = Label("Subtitle size")
        self["subtitle_size_value"] = Label("")
        self["subtitle_font_title"] = Label("Subtitle font")
        self["subtitle_font_value"] = Label("")
        self["subtitle_position_title"] = Label("Subtitle position")
        self["subtitle_position_value"] = Label("")
        self["subtitle_background_title"] = Label("Subtitle background")
        self["subtitle_background_value"] = Label("")
        self["audio_sync_title"] = Label("Audio sync")
        self["audio_sync_value"] = Label("")
        self["subtitle_sync_title"] = Label(
            "Subtitle text delay" if is_oe_alliance_profile()
            else "Subtitle A/V delay"
        )
        self["subtitle_sync_value"] = Label("")
        self["volume_title"] = Label("Original Volume")
        self["volume_bar"] = MultiPixmap()
        self["volume_value"] = Label("")
        self["help"] = Label(
            "OK: Select   RED: Start / Stop   LEFT/RIGHT: Change"
        )
        self["telegram"] = Label("t.me/Routekernel1")
        self["version"] = Label(VERSION)
        self["actions"] = ActionMap(
            ["OkCancelActions", "ColorActions", "DirectionActions"],
            {
                "ok": self._ok,
                "red": self._safe_red_toggle,
                "up": self._up,
                "down": self._down,
                "left": self._left,
                "right": self._right,
                "cancel": self._safe_close,
            },
            -1,
        )
        self.controller.add_listener(self._status_changed)
        self.onClose.append(self._on_close)
        self.onLayoutFinish.append(self._render_volume_bar)
        self.onLayoutFinish.append(self._render_subtitle_colors)
        self.onLayoutFinish.append(self._render_focus)
        self._show_original_volume()
        self._show_output_mode()
        self._show_target_language()
        self._show_subtitle_font_size()
        self._show_subtitle_font()
        self._show_subtitle_position()
        self._show_subtitle_background()
        self._show_sync_adjustments()

    def _status_changed(self, text):
        try:
            self["status"].setText(native_ui_text(text))
        except Exception:
            pass

    def _safe_red_toggle(self):
        try:
            if self.controller.enabled:
                self.controller.stop(reason="RED toggle")
            elif self.controller.start():
                self._close_to_tv()
        except Exception as error:
            safe_log("Unexpected error in RED action: %s" % error)
            self.controller._emergency_recover("RED action")

    def _safe_close(self):
        try:
            self.close()
        except Exception as error:
            safe_log("Unexpected error in EXIT action: %s" % error)

    def _show_output_mode(self):
        if self.controller.output_mode() == "subtitles":
            self["subtitle_mode"].setText("Subtitle Translation")
            self["audio_mode"].setText("Audio Translation")
            self["mode_left_border"].show()
            self["mode_right_border"].hide()
        else:
            self["subtitle_mode"].setText("Subtitle Translation")
            self["audio_mode"].setText("Audio Translation")
            self["mode_left_border"].hide()
            self["mode_right_border"].show()
        self._render_focus()
        self._render_subtitle_colors()
        self._show_sync_adjustments()

    def _show_target_language(self):
        if self.controller.target_language() == "ar":
            self["language_left_border"].hide()
            self["language_right_border"].show()
        else:
            self["language_left_border"].show()
            self["language_right_border"].hide()
        self._render_focus()

    def _focus_color(self, row, idle=MENU_IDLE_COLOR):
        """Return the highlight colour for a settings row."""
        return MENU_FOCUS_COLOR if self._selection_index == row else idle

    def _paint(self, widget, row, idle=MENU_IDLE_COLOR):
        """Colour one settings widget according to the focused row."""
        self[widget].instance.setForegroundColor(
            gRGB(self._focus_color(row, idle))
        )

    def _render_focus(self):
        """Highlight the navigated setting row in yellow."""
        if gRGB is None:
            return
        try:
            focus_widgets = (
                self["audio_mode"], self["subtitle_mode"],
                self["persian_language"], self["arabic_language"],
                self["subtitle_color_title"], self["subtitle_size_title"],
                self["subtitle_font_title"],
                self["subtitle_position_title"],
                self["subtitle_background_title"],
                self["audio_sync_title"], self["subtitle_sync_title"],
                self["volume_title"],
            )
            if any(getattr(widget, "instance", None) is None
                   for widget in focus_widgets):
                return
            audio_active = self.controller.output_mode() == "audio"
            audio_color = MENU_VALUE_COLOR if audio_active else MENU_DIM_COLOR
            subtitle_color = MENU_DIM_COLOR if audio_active else MENU_VALUE_COLOR
            if self._selection_index == MENU_ROW_OUTPUT_MODE:
                if audio_active:
                    audio_color = MENU_FOCUS_COLOR
                else:
                    subtitle_color = MENU_FOCUS_COLOR
            self["audio_mode"].instance.setForegroundColor(gRGB(audio_color))
            self["subtitle_mode"].instance.setForegroundColor(
                gRGB(subtitle_color)
            )
            arabic_active = self.controller.target_language() == "ar"
            persian_color = MENU_DIM_COLOR if arabic_active else MENU_VALUE_COLOR
            arabic_color = MENU_VALUE_COLOR if arabic_active else MENU_DIM_COLOR
            if self._selection_index == MENU_ROW_TARGET_LANGUAGE:
                if arabic_active:
                    arabic_color = MENU_FOCUS_COLOR
                else:
                    persian_color = MENU_FOCUS_COLOR
            self["persian_language"].instance.setForegroundColor(
                gRGB(persian_color)
            )
            self["arabic_language"].instance.setForegroundColor(
                gRGB(arabic_color)
            )
            self._paint("subtitle_color_title", MENU_ROW_SUBTITLE_COLOR)
            if self.controller.output_mode() == "subtitles":
                volume_color = MENU_DIM_COLOR
            else:
                volume_color = self._focus_color(MENU_ROW_ORIGINAL_VOLUME)
            self["volume_title"].instance.setForegroundColor(
                gRGB(volume_color)
            )
            self["volume_value"].instance.setForegroundColor(
                gRGB(volume_color)
            )
            self._paint("subtitle_size_title", MENU_ROW_SUBTITLE_FONT_SIZE)
            self._paint("subtitle_font_title", MENU_ROW_SUBTITLE_FONT)
            self._paint(
                "subtitle_font_value", MENU_ROW_SUBTITLE_FONT, MENU_VALUE_COLOR
            )
            self._paint("audio_sync_title", MENU_ROW_AUDIO_SYNC)
            self._paint(
                "audio_sync_value", MENU_ROW_AUDIO_SYNC, MENU_VALUE_COLOR
            )
            self._paint("subtitle_sync_title", MENU_ROW_SUBTITLE_DELAY)
            self._paint(
                "subtitle_sync_value", MENU_ROW_SUBTITLE_DELAY,
                MENU_VALUE_COLOR
            )
            subtitles_off = self.controller.output_mode() == "audio"
            background_color = (
                MENU_DIM_COLOR if subtitles_off else
                self._focus_color(MENU_ROW_SUBTITLE_BACKGROUND)
            )
            self["subtitle_background_title"].instance.setForegroundColor(
                gRGB(background_color)
            )
            self["subtitle_background_value"].instance.setForegroundColor(
                gRGB(background_color)
            )
            position_color = (
                MENU_DIM_COLOR if subtitles_off else
                self._focus_color(MENU_ROW_SUBTITLE_POSITION)
            )
            self["subtitle_position_title"].instance.setForegroundColor(
                gRGB(position_color)
            )
            self["subtitle_position_value"].instance.setForegroundColor(
                gRGB(position_color)
            )
        except Exception as error:
            safe_log("Could not render settings focus: %s" % error)

    def _up(self):
        self._selection_index = (self._selection_index - 1) % MENU_ROW_COUNT
        self._render_focus()

    def _down(self):
        self._selection_index = (self._selection_index + 1) % MENU_ROW_COUNT
        self._render_focus()

    def _toggle_output_mode(self):
        """Toggle the output mode when the user presses OK."""
        current = self.controller.output_mode()
        value = "subtitles" if current == "audio" else "audio"
        self._select_output_mode(value)

    def _ok(self):
        if self._selection_index == MENU_ROW_OUTPUT_MODE:
            self._toggle_output_mode()
        elif self._selection_index == MENU_ROW_TARGET_LANGUAGE:
            value = "fa" if self.controller.target_language() == "ar" else "ar"
            self._select_target_language(value)

    def _select_target_language(self, value):
        try:
            if self.controller.enabled:
                self.controller.set_status(
                    "Stop before changing language"
                )
                return
            self.controller.set_target_language(value)
            self._show_target_language()
        except Exception as error:
            safe_log("Could not change target language: %s" % error)

    def _select_output_mode(self, value):
        """Select audio/subtitles without ever restarting an active pipeline."""
        try:
            if self.controller.enabled:
                self.controller.set_status(
                    "Stop before changing mode"
                )
                return
            value = "subtitles" if value == "subtitles" else "audio"
            self.controller.set_output_mode(value)
            self._show_output_mode()
        except Exception as error:
            safe_log("Could not change output mode: %s" % error)

    def _cycle_subtitle_color(self, direction=1):
        try:
            self.controller.cycle_subtitle_color(direction)
            self._show_output_mode()
        except Exception as error:
            safe_log("Could not cycle subtitle color: %s" % error)

    def _render_subtitle_colors(self):
        """Show a white frame only around the currently selected swatch."""
        selected = self.controller.subtitle_color()
        for key in SUBTITLE_COLOR_ORDER:
            try:
                border = self["color_%s_border" % key]
                if key == selected:
                    border.show()
                else:
                    border.hide()
                self["color_%s" % key].show()
            except Exception:
                pass

    def _show_subtitle_font_size(self):
        key = self.controller.subtitle_font_size()
        self["subtitle_size_value"].setText(
            "<  %s  >" % SUBTITLE_FONT_SIZES[key][0]
        )

    def _show_subtitle_font(self):
        # Label by position, not by key: a withdrawn face must not leave a gap
        # in the numbering the viewer sees.
        key = self.controller.subtitle_font()
        try:
            number = SUBTITLE_FONT_ORDER.index(key) + 1
        except ValueError:
            number = 1
        self["subtitle_font_value"].setText("<  Font %d  >" % number)

    def _cycle_subtitle_font(self, direction=1):
        try:
            self.controller.cycle_subtitle_font(direction)
            self._show_subtitle_font()
        except Exception as error:
            safe_log("Could not cycle subtitle font: %s" % error)

    def _cycle_subtitle_font_size(self, direction=1):
        try:
            self.controller.cycle_subtitle_font_size(direction)
            self._show_subtitle_font_size()
        except Exception as error:
            safe_log("Could not cycle subtitle font size: %s" % error)

    def _show_subtitle_position(self):
        self["subtitle_position_value"].setText(
            "<  %d%%  >" % self.controller.subtitle_position()
        )

    def _cycle_subtitle_position(self, direction=1):
        if self.controller.output_mode() != "subtitles":
            self.controller.set_status(
                "Subtitle mode only"
            )
            return
        try:
            self.controller.cycle_subtitle_position(direction)
            self._show_subtitle_position()
        except Exception as error:
            safe_log("Could not cycle subtitle position: %s" % error)

    def _show_subtitle_background(self):
        value = self.controller.subtitle_background_opacity()
        self["subtitle_background_value"].setText("<  %d%%  >" % value)

    def _adjust_subtitle_background(self, change):
        if self.controller.output_mode() != "subtitles":
            self.controller.set_status("Subtitle mode only")
            return
        try:
            self.controller.adjust_subtitle_background_opacity(change)
            self._show_subtitle_background()
        except Exception as error:
            safe_log("Could not adjust subtitle background: %s" % error)

    def _show_sync_adjustment(self, mode):
        correction = self.controller.sync_correction(mode)
        correction_text = ("0.00s" if abs(correction) < 0.001
                           else "%+.2fs" % correction)
        self["%s_sync_value" % mode.rstrip("s")].setText(
            "<  %s  >" % correction_text
        )

    def _show_subtitle_delay(self):
        if is_oe_alliance_profile():
            delay = max(0.0, self.controller.subtitle_overlay_delay())
        else:
            delay = self.controller.subtitle_fixed_delay()
        delay_ms = int(round(delay * 1000.0))
        self["subtitle_sync_value"].setText("<  %d ms  >" % delay_ms)

    def _show_sync_adjustments(self):
        self._show_sync_adjustment("audio")
        self._show_subtitle_delay()

    def _adjust_subtitle_delay(self, direction):
        if self.controller.output_mode() != "subtitles":
            self.controller.set_status("Subtitle mode only")
            return
        try:
            if self.controller.enabled:
                self.controller.set_status(
                    "Stop before changing subtitle delay"
                )
                return
            if is_oe_alliance_profile():
                self.controller.adjust_sync_delay(direction, "subtitles")
            else:
                self.controller.adjust_subtitle_av_delay(direction)
            self._show_subtitle_delay()
        except Exception as error:
            safe_log("Could not adjust subtitle delay: %s" % error)

    def _adjust_sync_delay(self, direction, mode):
        try:
            if self.controller.enabled:
                self.controller.set_status(
                    "Stop before changing sync"
                )
                return
            self.controller.adjust_sync_delay(direction, mode)
            self._show_sync_adjustment(mode)
        except Exception as error:
            safe_log("Could not adjust synchronization: %s" % error)

    def _show_original_volume(self):
        try:
            value = self.controller.original_volume()
        except Exception as error:
            safe_log("Could not read original volume: %s" % error)
            value = 0
        value = max(0, min(100, value))
        self._volume_value = value
        self["volume_value"].setText("%d%%" % value)
        self._render_volume_bar()

    def _render_volume_bar(self):
        """Select a pre-rendered PNG level; reliable on all DreamOS skins."""
        try:
            value = max(0, min(100, int(self._volume_value)))
            self["volume_bar"].setPixmapNum(int((value + 4) / 5))
        except Exception as error:
            safe_log("Could not render original volume bar: %s" % error)

    def _adjust_original_volume(self, change):
        if self.controller.output_mode() == "subtitles":
            self.controller.set_status(
                "Audio mode only"
            )
            return
        try:
            value = self.controller.original_volume() + change
            self.controller.set_original_volume(value)
            self._show_original_volume()
        except Exception as error:
            safe_log("Could not adjust original volume: %s" % error)

    def _volume_down(self):
        self._adjust_original_volume(-5)

    def _volume_up(self):
        self._adjust_original_volume(5)

    def _row_actions(self):
        """Map each settings row to its (left, right) handler.

        One table replaces the two parallel if-chains that previously had to
        stay in step by hand, so a new row needs a single entry here.
        """
        return {
            MENU_ROW_OUTPUT_MODE: (
                lambda: self._select_output_mode("subtitles"),
                lambda: self._select_output_mode("audio"),
            ),
            MENU_ROW_TARGET_LANGUAGE: (
                lambda: self._select_target_language("fa"),
                lambda: self._select_target_language("ar"),
            ),
            MENU_ROW_SUBTITLE_COLOR: (
                lambda: self._cycle_subtitle_color(-1),
                lambda: self._cycle_subtitle_color(1),
            ),
            MENU_ROW_SUBTITLE_FONT: (
                lambda: self._cycle_subtitle_font(-1),
                lambda: self._cycle_subtitle_font(1),
            ),
            MENU_ROW_SUBTITLE_FONT_SIZE: (
                lambda: self._cycle_subtitle_font_size(-1),
                lambda: self._cycle_subtitle_font_size(1),
            ),
            MENU_ROW_SUBTITLE_POSITION: (
                lambda: self._cycle_subtitle_position(-1),
                lambda: self._cycle_subtitle_position(1),
            ),
            MENU_ROW_SUBTITLE_BACKGROUND: (
                lambda: self._adjust_subtitle_background(-5),
                lambda: self._adjust_subtitle_background(5),
            ),
            MENU_ROW_AUDIO_SYNC: (
                lambda: self._adjust_sync_delay(-1, "audio"),
                lambda: self._adjust_sync_delay(1, "audio"),
            ),
            MENU_ROW_SUBTITLE_DELAY: (
                lambda: self._adjust_subtitle_delay(-1),
                lambda: self._adjust_subtitle_delay(1),
            ),
            MENU_ROW_ORIGINAL_VOLUME: (
                self._volume_down,
                self._volume_up,
            ),
        }

    def _activate_row(self, side):
        actions = self._row_actions().get(self._selection_index)
        if actions:
            actions[side]()

    def _left(self):
        self._activate_row(0)

    def _right(self):
        self._activate_row(1)

    def _close_to_tv(self):
        """Close this screen, then ask parents to close through normal APIs."""
        try:
            self.close()
            self.controller.request_close_parent_menus()
        except Exception as error:
            safe_log("Could not close parent menus: %s" % error)

    def _on_close(self):
        self.controller.remove_listener(self._status_changed)


class E2DubCompatScreen(E2DubScreen):
    """Conservative fallback for images/skins rejecting the rich layout."""

    skinName = ["E2DubBuiltinCompatV0509"]
    skin = """
        <screen name="E2DubBuiltinCompatV0509" position="center,center" size="820,620" title="e2dub">
            <widget name="status" position="40,22" size="740,62" font="Regular;24" halign="center" valign="center" />
            <eLabel position="134,96" size="552,52" backgroundColor="#526875" />
            <widget name="mode_left_border" position="138,100" size="272,44" backgroundColor="#FFFFFF" transparent="0" zPosition="1" />
            <widget name="subtitle_mode" position="144,106" size="260,32" font="Regular;20" halign="center" valign="center" zPosition="2" />
            <widget name="mode_right_border" position="410,100" size="272,44" backgroundColor="#FFFFFF" transparent="0" zPosition="1" />
            <widget name="audio_mode" position="416,106" size="260,32" font="Regular;20" halign="center" valign="center" zPosition="2" />
            <eLabel position="134,150" size="552,48" backgroundColor="#526875" />
            <widget name="language_left_border" position="138,154" size="272,40" backgroundColor="#FFFFFF" transparent="0" zPosition="1" />
            <widget name="persian_language" position="144,160" size="260,28" font="Regular;19" halign="center" valign="center" zPosition="2" />
            <widget name="language_right_border" position="410,154" size="272,40" backgroundColor="#FFFFFF" transparent="0" zPosition="1" />
            <widget name="arabic_language" position="416,160" size="260,28" font="Regular;19" halign="center" valign="center" zPosition="2" />
            <widget name="subtitle_color_title" position="170,202" size="170,44" font="Regular;20" transparent="1" halign="right" valign="center" />
            <widget name="color_yellow_border" position="365,202" size="44,44" backgroundColor="#FFFFFF" transparent="0" zPosition="1" />
            <widget name="color_yellow" position="371,208" size="32,32" backgroundColor="#FFFF00" transparent="0" zPosition="2" />
            <widget name="color_red_border" position="435,202" size="44,44" backgroundColor="#FFFFFF" transparent="0" zPosition="1" />
            <widget name="color_red" position="441,208" size="32,32" backgroundColor="#FF4040" transparent="0" zPosition="2" />
            <widget name="color_green_border" position="505,202" size="44,44" backgroundColor="#FFFFFF" transparent="0" zPosition="1" />
            <widget name="color_green" position="511,208" size="32,32" backgroundColor="#40FF40" transparent="0" zPosition="2" />
            <widget name="color_blue_border" position="575,202" size="44,44" backgroundColor="#FFFFFF" transparent="0" zPosition="1" />
            <widget name="color_blue" position="581,208" size="32,32" backgroundColor="#3399FF" transparent="0" zPosition="2" />
            <widget name="color_white_border" position="645,202" size="44,44" backgroundColor="#FFFFFF" transparent="0" zPosition="1" />
            <widget name="color_white" position="651,208" size="32,32" backgroundColor="#E8E8E8" transparent="0" zPosition="2" />
            <widget name="color_black_border" position="715,202" size="44,44" backgroundColor="#FFFFFF" transparent="0" zPosition="1" />
            <widget name="color_black" position="721,208" size="32,32" backgroundColor="#000000" transparent="0" zPosition="2" />
            <widget name="subtitle_font_title" position="170,250" size="170,36" font="Regular;20" transparent="1" halign="right" valign="center" />
            <widget name="subtitle_font_value" position="365,250" size="394,36" font="Regular;20" transparent="1" halign="center" valign="center" />
            <widget name="subtitle_size_title" position="170,286" size="170,36" font="Regular;20" transparent="1" halign="right" valign="center" />
            <widget name="subtitle_size_value" position="365,286" size="394,36" font="Regular;20" transparent="1" halign="center" valign="center" />
            <widget name="subtitle_position_title" position="170,322" size="170,36" font="Regular;20" transparent="1" halign="right" valign="center" />
            <widget name="subtitle_position_value" position="365,322" size="394,36" font="Regular;20" transparent="1" halign="center" valign="center" />
            <widget name="subtitle_background_title" position="170,358" size="170,36" font="Regular;20" transparent="1" halign="right" valign="center" />
            <widget name="subtitle_background_value" position="365,358" size="394,36" font="Regular;20" transparent="1" halign="center" valign="center" />
            <widget name="audio_sync_title" position="170,394" size="170,36" font="Regular;20" transparent="1" halign="right" valign="center" />
            <widget name="audio_sync_value" position="365,394" size="394,36" font="Regular;20" transparent="1" halign="center" valign="center" />
            <widget name="subtitle_sync_title" position="170,430" size="170,36" font="Regular;20" transparent="1" halign="right" valign="center" />
            <widget name="subtitle_sync_value" position="365,430" size="394,36" font="Regular;20" transparent="1" halign="center" valign="center" />
            <widget name="volume_title" position="45,472" size="400,35" font="Regular;21" transparent="1" />
            <widget name="volume_value" position="620,467" size="150,42" font="Regular;25" transparent="1" halign="right" />
            <widget name="help" position="30,513" size="760,42" font="Regular;18" transparent="1" halign="center" valign="center" />
            <widget name="telegram" position="30,577" size="380,28" font="Regular;18" transparent="1" halign="left" />
            <widget name="version" position="410,577" size="380,28" font="Regular;18" transparent="1" halign="right" />
        </screen>
    """

    def _render_volume_bar(self):
        # The numeric value remains fully functional.  Deliberately avoid
        # MultiPixmap here because this screen is only used after a skin or
        # renderer rejected the normal rich UI.
        return None


def main(session, **kwargs):
    try:
        session.open(E2DubScreen)
    except Exception as error:
        safe_log(
            "Rich UI could not open: %s\n%s" %
            (error, traceback.format_exc())
        )
        try:
            session.open(E2DubCompatScreen)
            safe_log("Compatibility UI opened successfully")
            return
        except Exception as fallback_error:
            safe_log(
                "Compatibility UI could not open: %s\n%s" %
                (fallback_error, traceback.format_exc())
            )
            try:
                session.open(
                    MessageBox,
                    "e2dub could not open. Check %s" % LOG_FILE,
                    MessageBox.TYPE_ERROR,
                )
            except Exception:
                pass


def lifecycle(reason, **kwargs):
    """Receive Enigma2 session/autostart teardown before system shutdown."""
    global CONTROLLER
    if reason == 0:
        return
    controller = CONTROLLER
    CONTROLLER = None
    if controller is not None:
        try:
            controller.shutdown_now(reason="Enigma2 lifecycle %s" % reason)
        except Exception as error:
            safe_log("Immediate shutdown cleanup failed: %s" % error)


def Plugins(**kwargs):
    descriptors = [
        PluginDescriptor(
            name="e2dub",
            description="Live translation to Persian/Arabic audio/subtitle",
            where=PluginDescriptor.WHERE_PLUGINMENU,
            icon="plugin.png",
            fnc=main,
        )
    ]
    lifecycle_where = []
    for name in ("WHERE_SESSIONSTART", "WHERE_AUTOSTART"):
        value = getattr(PluginDescriptor, name, None)
        if value is not None and value not in lifecycle_where:
            lifecycle_where.append(value)
    if lifecycle_where:
        descriptors.append(
            PluginDescriptor(where=lifecycle_where, fnc=lifecycle)
        )
    return descriptors
