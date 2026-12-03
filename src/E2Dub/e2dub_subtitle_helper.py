#!/usr/bin/python
# -*- coding: utf-8 -*-
# E2Dub - live AI dubbing and subtitle translation for Enigma2.
# Copyright (c) 2026 Routekernel. All rights reserved.
# Proprietary software. Redistribution, modification or republication
# under another name is prohibited. See LICENSE. https://t.me/Routekernel1
from __future__ import print_function

import base64
import collections
import errno
import hashlib
import json
import os
import re
import signal
import socket
import ssl
import struct
import sys
import threading
import time

try:
    import Queue as queue
except ImportError:
    import queue

try:
    TEXT_TYPE = unicode
except NameError:
    TEXT_TYPE = str


HOST = "generativelanguage.googleapis.com"
PORT = 443
MODEL = "gemini-3.5-live-translate-preview"
DEFAULT_KEY_FILE = "/root/apikey.txt"
ALLOWED_KEY_FILES = (DEFAULT_KEY_FILE, "/home/root/apikey.txt")
STATE_FILE = "/tmp/e2dub-subtitle-helper-state"
SUBTITLE_STATE_FILE = "/tmp/e2dub-subtitle-events"
INPUT_STATE_FILE = "/tmp/e2dub-subtitle-input-state"
INPUT_CHUNK_BYTES = 3200       # 100 ms, s16le mono, 16 kHz
# Subtitle is a live overlay. Never preserve seconds of old speech merely to
# avoid dropping input: stale audio produces a perfectly translated subtitle
# for the wrong picture. Four 100ms frames bound normal queueing to 400ms, and
# the age gate below drops anything that still became stale during a network
# or scheduler hiccup.
SUBTITLE_INPUT_QUEUE_FRAMES = 4
SUBTITLE_INPUT_MAX_AGE_SECONDS = 0.45
# The Live API rotates sessions roughly every nine minutes (goAway), and the
# reconnect used to throw away every frame captured while it ran - measured on
# a Dreambox One at 15 frames, 1.5 s of speech, gone from the subtitles each
# time.  That discard assumed the audio was already too old to match the
# picture, which is not true in subtitle mode: the viewer's picture is held
# back by the plugin's A/V delay, so audio captured a second ago is still
# ahead of what is on screen and its subtitle can still arrive on time.  Hold
# the frames instead, bounded by that delay less a margin for Gemini's own
# latency, and replay them the moment the new session is ready.
SUBTITLE_RECONNECT_MARGIN_SECONDS = 0.75
SUBTITLE_RECONNECT_HOLD_MAX_SECONDS = 6.0
INPUT_SIGNAL_PEAK_THRESHOLD = 32
INPUT_SIGNAL_MIN_SAMPLES = 8
INPUT_SIGNAL_CONFIRM_FRAMES = 3
# Normal Gemini jitter in receiver tests stays below 0.6 seconds. Keep enough
# headroom for a burst, but discard old speech before it becomes a many-second
# delayed dub that no longer matches the live picture.
MAX_WS_MESSAGE_BYTES = 8 * 1024 * 1024
SETUP_TIMEOUT_SECONDS = 15
TLS_HANDSHAKE_TIMEOUT_SECONDS = 30
HTTP_UPGRADE_TIMEOUT_SECONDS = 10
WEBSOCKET_READ_TIMEOUT_SECONDS = 2
HEALTHY_RECONNECT_DELAY_SECONDS = 0.25
FLOW_LOG_INTERVAL_SECONDS = 30
MATROSKA_PCM_MODE = "--matroska-pcm" in sys.argv[1:]
CONNECTION_PROBE_MODE = "--probe" in sys.argv[1:]

# Stable subtitle cue policy. Gemini may send many tiny transcription updates;
# they are not user-visible units. Publish short completed cues instead of a
# growing typewriter string.
# A semantic cue follows sentence/turn boundaries. The character cap is only
# an emergency guard for pathological unpunctuated transcription, not a normal
# sentence boundary.
SUBTITLE_CUE_MIN_CHARS = 3
# The overlay renders with wrapping disabled, because enigma2 converts RTL text
# to visual order with fribidi BEFORE it breaks lines: a line it has to break
# is split in visual order, and the fragment lands detached at the opposite
# edge of the screen.  Viewers saw the end of a sentence appear before its
# beginning.  With wrapping off the renderer can no longer do that, so the
# budget below must be conservative enough that a line rarely reaches the
# window edge - a clipped tail is bad, a scrambled sentence is worse.
SUBTITLE_CUE_LINE_CHARS = 46
# Measured against the 64 px "large" face in a window 90% of a 1920 desktop.
# Smaller faces fit proportionally more, so the plugin passes --line-chars and
# the viewer keeps every font size instead of losing the large one.
SUBTITLE_CUE_LINE_CHARS_MIN = 24
SUBTITLE_CUE_LINE_CHARS_MAX = 96
# MUST equal SUBTITLE_OVERLAY_MAX_LINES in plugin.py.  The overlay reserves a
# fixed window; a cue wrapped to more lines than that window holds loses its
# last line on screen, and because wrapping puts the end of the sentence there,
# viewers see a subtitle stop mid-sentence and report it as a dropped subtitle.
SUBTITLE_CUE_MAX_LINES = 2
# Derived, never hand-set: a cue may never carry more text than its own line
# budget can render, so an over-long sentence is split into consecutive cues at
# a word boundary instead of having its tail silently clipped.
SUBTITLE_CUE_MAX_CHARS = SUBTITLE_CUE_LINE_CHARS * SUBTITLE_CUE_MAX_LINES
SUBTITLE_CUE_MAX_WAIT_SECONDS = 0.12
SUBTITLE_CUE_ENDS = u".!?؟؛\n"


def steady_time():
    """Cross-process monotonic clock available on Python 2 and Python 3."""
    callback = getattr(time, "monotonic", None)
    if callback is not None:
        return float(callback())
    return float(os.times()[4])


def command_line_language(arguments):
    try:
        index = arguments.index("--language")
        value = str(arguments[index + 1]).lower()
    except (ValueError, IndexError, TypeError):
        value = "fa"
    return value if value in ("fa", "ar") else "fa"


def command_line_key_file(arguments):
    try:
        index = arguments.index("--key-file")
        value = str(arguments[index + 1])
    except (ValueError, IndexError, TypeError):
        value = DEFAULT_KEY_FILE
    return value if value in ALLOWED_KEY_FILES else DEFAULT_KEY_FILE


def command_line_line_chars(arguments):
    """Return the per-line character budget the overlay can actually render."""
    try:
        index = arguments.index("--line-chars")
        value = int(arguments[index + 1])
    except (ValueError, IndexError, TypeError):
        return SUBTITLE_CUE_LINE_CHARS
    return max(SUBTITLE_CUE_LINE_CHARS_MIN,
               min(SUBTITLE_CUE_LINE_CHARS_MAX, value))


def command_line_reconnect_hold(arguments):
    """Return how much audio may be replayed after a session rotation.

    The viewer's picture lags live by the selected subtitle A/V delay, so a
    frame stays useful until that delay runs out.  Subtract a margin for the
    reconnect and Gemini's own latency; without a delay there is nothing to
    catch up to and the old drop-everything behaviour is correct.
    """
    try:
        index = arguments.index("--av-delay")
        delay = float(arguments[index + 1])
    except (ValueError, IndexError, TypeError):
        return 0.0
    return max(0.0, min(SUBTITLE_RECONNECT_HOLD_MAX_SECONDS,
                        delay - SUBTITLE_RECONNECT_MARGIN_SECONDS))


TARGET_LANGUAGE = command_line_language(sys.argv[1:])
KEY_FILE = command_line_key_file(sys.argv[1:])
SUBTITLE_CUE_LINE_CHARS = command_line_line_chars(sys.argv[1:])
SUBTITLE_CUE_MAX_CHARS = SUBTITLE_CUE_LINE_CHARS * SUBTITLE_CUE_MAX_LINES
SUBTITLE_RECONNECT_HOLD_SECONDS = command_line_reconnect_hold(sys.argv[1:])


def create_ipv4_connection(host, port, timeout):
    """Connect over IPv4 so full-device IPv4 TUN clients carry Gemini traffic."""
    last_error = None
    addresses = socket.getaddrinfo(
        host, port, socket.AF_INET, socket.SOCK_STREAM
    )
    for family, socktype, proto, _canonname, sockaddr in addresses:
        raw = socket.socket(family, socktype, proto)
        raw.settimeout(timeout)
        try:
            raw.connect(sockaddr)
            return raw
        except Exception as error:
            last_error = error
            try:
                raw.close()
            except Exception:
                pass
    if last_error is not None:
        raise last_error
    raise socket.error("No IPv4 address found for %s" % host)


def is_read_timeout(error):
    """Recognize socket and Python 2.7/OpenSSL read-timeout variants."""
    if isinstance(error, socket.timeout):
        return True
    error_number = getattr(error, "errno", None)
    if error_number is None:
        try:
            error_number = error.args[0]
        except Exception:
            error_number = None
    transient = (errno.EAGAIN, errno.EWOULDBLOCK)
    if error_number in transient:
        return True
    if isinstance(error, ssl.SSLError):
        message = str(error).lower()
        return (
            "timed out" in message or
            "read operation timed out" in message or
            "did not complete (read)" in message or
            "want read" in message
        )
    return False


def to_bytes(value):
    """Return exact byte content on both Python 2 and Python 3."""
    if isinstance(value, bytearray):
        if sys.version_info[0] >= 3:
            return bytes(value)
        return value.decode("latin-1").encode("latin-1")
    return value


def log(message):
    try:
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        sys.stderr.write("%s [subtitle] %s\n" % (stamp, message))
        sys.stderr.flush()
    except Exception:
        pass


def sanitize_detail(value):
    """Keep state/log diagnostics useful without leaking credentials or payloads."""
    try:
        value = str(value).replace("\r", " ").replace("\n", " ")
    except Exception:
        value = "unknown error"
    if "?key=" in value:
        value = value.split("?key=", 1)[0] + "?key=[redacted]"
    return value[:240]


def set_state(value, profile=None, attempt=None, detail=None, error_type=None):
    """Publish non-secret structured readiness state atomically."""
    temporary = "%s.%s" % (STATE_FILE, os.getpid())
    try:
        state = {"state": value, "updated": int(time.time())}
        if profile:
            state["profile"] = profile
        if attempt is not None:
            state["attempt"] = int(attempt)
        if detail:
            state["detail"] = sanitize_detail(detail)
        if error_type:
            state["error_type"] = sanitize_detail(error_type)
        payload = json.dumps(state, separators=(",", ":"), sort_keys=True)
        with open(temporary, "wb") as handle:
            handle.write(payload.encode("utf-8"))
        os.rename(temporary, STATE_FILE)
    except Exception as error:
        log("Helper state publish failed: %s" % sanitize_detail(error))
        try:
            os.unlink(temporary)
        except Exception:
            pass


SUBTITLE_EVENTS = []
SUBTITLE_EVENTS_LOCK = threading.Lock()
SUBTITLE_EPOCH = [0]
MAX_SUBTITLE_EVENTS = 16


def set_subtitle(text, sequence=0, due_monotonic=None,
                 media_position=None, turn_id=None, revision=None,
                 final=False, source_start=None, source_end=None,
                 source_captured_at=None, source_sent_at=None,
                 input_text=None, available_monotonic=None):
    """Publish the latest revision of one subtitle turn atomically.

    Subtitle timing is deliberately based on text availability and the source
    PCM clock. It never uses Gemini's translated-audio playback clock.
    """
    temporary = "%s.%s" % (SUBTITLE_STATE_FILE, os.getpid())
    try:
        if text is None:
            text = ""
        if not isinstance(text, TEXT_TYPE):
            text = text.decode("utf-8", "replace")
        updated_wall = time.time()
        updated_steady = steady_time()
        available = (updated_steady if available_monotonic is None
                     else float(available_monotonic))
        if due_monotonic is None:
            due_monotonic = available
        if turn_id is None:
            turn_id = int(sequence)
        if revision is None:
            revision = int(sequence)
        event = {
            "text": text[-600:],
            "sequence": int(sequence),
            "turn_id": int(turn_id),
            "revision": int(revision),
            "final": bool(final),
            "updated": updated_wall,
            "updated_monotonic": updated_steady,
            "available_monotonic": available,
            "due_monotonic": float(due_monotonic),
        }
        if media_position is not None:
            event["media_position"] = round(float(media_position), 3)
        if source_start is not None:
            event["source_start"] = round(float(source_start), 3)
        if source_end is not None:
            event["source_end"] = round(float(source_end), 3)
        if source_captured_at is not None:
            event["source_captured_at"] = float(source_captured_at)
        if source_sent_at is not None:
            event["source_sent_at"] = float(source_sent_at)
            event["arrival_gap_ms"] = int(round(max(
                0.0, available - float(source_sent_at)
            ) * 1000.0))
        if input_text:
            event["input_text"] = input_text[-600:]
        with SUBTITLE_EVENTS_LOCK:
            if int(sequence) == 0:
                SUBTITLE_EPOCH[0] += 1
                del SUBTITLE_EVENTS[:]
            event["epoch"] = "%d-%d" % (os.getpid(), SUBTITLE_EPOCH[0])
            # Revisions of the same turn replace one another. Keep completed
            # turns only for short GUI polling history; partial revisions never
            # form a backlog.
            retained = []
            for old in SUBTITLE_EVENTS:
                if int(old.get("turn_id", -1)) != int(turn_id):
                    retained.append(old)
            SUBTITLE_EVENTS[:] = retained
            SUBTITLE_EVENTS.append(event)
            del SUBTITLE_EVENTS[:-MAX_SUBTITLE_EVENTS]
            state = dict(event)
            state["events"] = list(SUBTITLE_EVENTS)
        payload = json.dumps(
            state, ensure_ascii=True, separators=(",", ":"), sort_keys=True
        )
        with open(temporary, "wb") as handle:
            handle.write(payload.encode("ascii"))
        replace = getattr(os, "replace", os.rename)
        replace(temporary, SUBTITLE_STATE_FILE)
    except Exception as error:
        log("Subtitle state publish failed: %s" % sanitize_detail(error))
        try:
            os.unlink(temporary)
        except Exception:
            pass


def set_input_state(state, total_bytes=0, signal_updated_monotonic=0.0):
    """Publish source-media progress independently from Gemini state."""
    temporary = "%s.%s" % (INPUT_STATE_FILE, os.getpid())
    try:
        payload = json.dumps({
            "state": state,
            "bytes": int(total_bytes),
            "updated": time.time(),
            "updated_monotonic": steady_time(),
            "signal_updated_monotonic": float(signal_updated_monotonic or 0.0),
        }, separators=(",", ":"), sort_keys=True)
        with open(temporary, "wb") as handle:
            handle.write(payload.encode("ascii"))
        replace = getattr(os, "replace", os.rename)
        replace(temporary, INPUT_STATE_FILE)
    except Exception:
        try:
            os.unlink(temporary)
        except Exception:
            pass


def merge_transcription(current, chunk):
    """Merge either delta-style or cumulative transcription updates."""
    if not isinstance(chunk, TEXT_TYPE):
        chunk = chunk.decode("utf-8", "replace")
    if not current:
        return chunk
    if chunk.startswith(current):
        return chunk
    if current.endswith(chunk):
        return current
    return current + chunk


def _normalize_cue_text(value):
    if not isinstance(value, TEXT_TYPE):
        value = value.decode("utf-8", "replace")
    return u" ".join(value.replace(u"\n", u" ").split()).strip()


def _format_cue_lines(value):
    """Balance a semantic cue over the overlay's readable line budget.

    This is deliberately presentation-only: line wrapping never finalizes a
    cue. Sentence punctuation/turn completion (or the emergency 180-char guard)
    remains responsible for semantic boundaries.
    """
    text = _normalize_cue_text(value)
    if not text or len(text) <= SUBTITLE_CUE_LINE_CHARS:
        return text

    line_count = min(
        SUBTITLE_CUE_MAX_LINES,
        max(2, int((len(text) + SUBTITLE_CUE_LINE_CHARS - 1) //
                   SUBTITLE_CUE_LINE_CHARS)),
    )
    words = text.split()
    if len(words) <= 1:
        # Last-resort hard wrapping for languages/input without spaces.
        chunk = int((len(text) + line_count - 1) // line_count)
        return u"\n".join(
            text[index:index + chunk].strip()
            for index in range(0, len(text), chunk)
        )

    lines = []
    start = 0
    for line_index in range(line_count - 1):
        remaining_lines = line_count - line_index
        remaining_text = u" ".join(words[start:])
        target = max(1, int(round(float(len(remaining_text)) / remaining_lines)))
        best_end = start + 1
        best_delta = None
        current = u""
        # Leave at least one word for every remaining line.
        max_end = len(words) - (remaining_lines - 1)
        for end in range(start + 1, max_end + 1):
            candidate = u" ".join(words[start:end])
            delta = abs(len(candidate) - target)
            if best_delta is None or delta <= best_delta:
                best_delta = delta
                best_end = end
                current = candidate
            elif len(candidate) > target:
                break
        lines.append((current or u" ".join(words[start:best_end])).strip())
        start = best_end
    lines.append(u" ".join(words[start:]).strip())
    return u"\n".join(line for line in lines if line)


def _next_cue(raw, force=False, timed_out=False):
    """Return (display_text, consumed_chars) or (None, 0).

    ``consumed_chars`` refers to the un-normalized transcription buffer so
    cumulative Gemini revisions can be tracked without re-showing old text.
    A short unfinished phrase is released after a small wall-clock timeout so
    Live subtitles do not wait for punctuation or the emergency size guard.
    """
    if not raw:
        return None, 0
    leading = len(raw) - len(raw.lstrip())
    body = raw[leading:]
    if not body:
        return None, 0

    scan_limit = min(len(body), SUBTITLE_CUE_MAX_CHARS)
    punctuation_end = None
    for index in range(scan_limit):
        if body[index] in SUBTITLE_CUE_ENDS and index + 1 >= SUBTITLE_CUE_MIN_CHARS:
            punctuation_end = index + 1
            break

    if punctuation_end is not None:
        end = punctuation_end
    elif len(body) >= SUBTITLE_CUE_MAX_CHARS:
        end = SUBTITLE_CUE_MAX_CHARS
        boundary = body.rfind(u" ", SUBTITLE_CUE_MIN_CHARS, end + 1)
        if boundary > 0:
            end = boundary
    elif force or (timed_out and len(body) >= SUBTITLE_CUE_MIN_CHARS):
        end = len(body)
    else:
        return None, 0

    # Consume whitespace following a completed cue as well.
    consumed_body = end
    while consumed_body < len(body) and body[consumed_body].isspace():
        consumed_body += 1
    cue = _format_cue_lines(body[:end])
    if not cue:
        return None, leading + consumed_body
    return cue, leading + consumed_body


def _publish_cue_revision(flow, cue, final=False, media_position=None):
    """Publish one semantic subtitle cue, revising it until sentence end.

    A 120 ms timeout may expose the beginning of a still-growing sentence for
    low latency. Later Gemini chunks revise that *same* cue instead of creating
    a train of short replacement cues. The cue id advances only after sentence
    punctuation, the emergency size guard, or turn completion finalizes the cue.
    """
    cue = _format_cue_lines(cue)
    if not cue:
        return 0

    active_id = flow.get("subtitle_active_cue_id")
    if active_id is None:
        active_id = int(flow.get("subtitle_cue_id", 1))
        flow["subtitle_cue_id"] = active_id + 1
        flow["subtitle_active_cue_id"] = active_id
        flow["subtitle_active_revision"] = 0
        flow["subtitle_active_text"] = u""

    previous = flow.get("subtitle_active_text", u"")
    # Do not churn the overlay when a timer wakes without any new text.
    if cue == previous and not final:
        return 0

    revision = int(flow.get("subtitle_active_revision", 0)) + 1
    flow["subtitle_active_revision"] = revision
    flow["subtitle_active_text"] = cue
    flow["subtitle_sequence"] = int(flow.get("subtitle_sequence", 0)) + 1
    now = steady_time()
    set_subtitle(
        cue, flow["subtitle_sequence"],
        due_monotonic=now, media_position=media_position,
        turn_id=active_id, revision=revision, final=bool(final),
        source_start=flow.get("input_source_start"),
        source_end=flow.get("input_source_end"),
        source_captured_at=flow.get("input_captured_at"),
        source_sent_at=flow.get("input_sent_at"),
        input_text=flow.get("input_transcription", u""),
        available_monotonic=now,
    )
    if final:
        flow["subtitle_active_cue_id"] = None
        flow["subtitle_active_revision"] = 0
        flow["subtitle_active_text"] = u""
    return 1


def _subtitle_flow_lock(flow):
    lock = flow.get("subtitle_lock")
    if lock is None:
        lock = threading.Lock()
        flow["subtitle_lock"] = lock
    return lock


def _flush_subtitle_cues_locked(flow, force=False, media_position=None):
    """Publish/revise one readable cue without turning fragments into a train."""
    current = flow.get("subtitle_current", u"")
    committed = max(0, int(flow.get("subtitle_committed_len", 0)))
    if committed > len(current):
        committed = len(current)

    now = steady_time()
    pending_since = float(flow.get("subtitle_pending_since", 0.0) or 0.0)
    timed_out = bool(
        pending_since and
        now - pending_since >= SUBTITLE_CUE_MAX_WAIT_SECONDS
    )
    if committed >= len(current):
        flow["subtitle_pending_since"] = 0.0
        return 0

    remainder = current[committed:]

    # Continuous translation can omit turnComplete, even for a short phrase.
    # Commit text after two seconds without a change; the preview timer alone
    # must not keep that phrase invisible forever.
    changed_at = flow.get("subtitle_text_changed_at")
    stable = (changed_at is not None and now - float(changed_at) >= 2.0)
    cue, consumed = _next_cue(
        remainder, force=(force or stable), timed_out=False
    )
    if consumed > 0 and cue:
        emitted = _publish_cue_revision(
            flow, cue, final=True, media_position=media_position
        )
        committed += consumed
        flow["subtitle_committed_len"] = committed
        flow["subtitle_pending_since"] = (now if committed < len(current) else 0.0)
        return emitted

    # Low-latency preview: show the currently available beginning of this
    # sentence after 120 ms, but keep the same cue id. Subsequent chunks update
    # this same subtitle until it becomes final.
    if timed_out:
        preview = _normalize_cue_text(remainder)
        if len(preview) >= SUBTITLE_CUE_MIN_CHARS:
            if len(preview) > SUBTITLE_CUE_MAX_CHARS:
                preview = preview[:SUBTITLE_CUE_MAX_CHARS].rstrip()
            emitted = _publish_cue_revision(
                flow, preview, final=False, media_position=media_position
            )
            # Throttle provisional revisions; do not republish on every 250 ms
            # helper wake-up when no additional Gemini text has arrived.
            flow["subtitle_pending_since"] = now
            return emitted

    if not pending_since:
        flow["subtitle_pending_since"] = now
    return 0


def flush_subtitle_cues(flow, force=False, media_position=None):
    lock = _subtitle_flow_lock(flow)
    lock.acquire()
    try:
        emitted = 0
        while True:
            before = int(flow.get("subtitle_committed_len", 0))
            emitted += _flush_subtitle_cues_locked(
                flow, force=force, media_position=media_position
            )
            if (not force or
                    int(flow.get("subtitle_committed_len", 0)) <= before):
                return emitted
    finally:
        lock.release()


def publish_subtitle_chunk(flow, chunk, due_monotonic=None,
                           media_position=None):
    """Merge Gemini text and revise one semantic cue until it is complete."""
    if not chunk:
        return 0
    lock = _subtitle_flow_lock(flow)
    lock.acquire()
    try:
        previous = flow.get("subtitle_current", u"")
        committed = max(0, int(flow.get("subtitle_committed_len", 0)))
        had_pending = committed < len(previous)
        current = merge_transcription(previous, chunk)
        if current == previous:
            return 0
        flow["subtitle_current"] = current
        flow["subtitle_text_changed_at"] = steady_time()
        if not had_pending and committed < len(current):
            flow["subtitle_pending_since"] = steady_time()
        return _flush_subtitle_cues_locked(
            flow, force=False, media_position=media_position
        )
    finally:
        lock.release()


def finish_subtitle_turn(flow, interrupted=False):
    """Finish/reset under the same lock as the periodic cue publisher."""
    with _subtitle_flow_lock(flow):
        if not interrupted:
            while True:
                before = int(flow.get("subtitle_committed_len", 0))
                _flush_subtitle_cues_locked(flow, force=True)
                if int(flow.get("subtitle_committed_len", 0)) <= before:
                    break
        # Committed captions keep their reading time. An interruption only
        # cancels the unfinished revision, not the viewer's current caption.
        flow["subtitle_current"] = u""
        flow["subtitle_committed_len"] = 0
        flow["subtitle_pending_since"] = 0.0
        flow["subtitle_text_changed_at"] = None
        flow["subtitle_active_cue_id"] = None
        flow["subtitle_active_revision"] = 0
        flow["subtitle_active_text"] = u""
        flow["input_transcription"] = u""
        flow["subtitle_revision"] = 0
        flow["subtitle_turn_id"] = int(flow.get("subtitle_turn_id", 1)) + 1

def pcm_has_meaningful_signal(data):
    """Reject synthetic near-zero PCM while preserving ordinary quiet audio."""
    try:
        samples = bytearray(data)
    except Exception:
        return False
    meaningful = 0
    end = len(samples) - (len(samples) % 2)
    for index in range(0, end, 2):
        sample = samples[index] | (samples[index + 1] << 8)
        if sample >= 32768:
            sample -= 65536
        if abs(sample) >= INPUT_SIGNAL_PEAK_THRESHOLD:
            meaningful += 1
            if meaningful >= INPUT_SIGNAL_MIN_SAMPLES:
                return True
    return False




class WebSocketClosed(IOError):
    def __init__(self, code, reason):
        self.code = code
        self.reason = sanitize_detail(reason)
        IOError.__init__(self, "WebSocket closed (code=%s, reason=%s)" %
                         (code, self.reason or "none"))


class LiveAPIError(IOError):
    pass


class GoAwayError(LiveAPIError):
    """The server asked a healthy resumable session to migrate."""


class WebSocketUpgradeError(IOError):
    def __init__(self, status_code, status_line, error_kind=""):
        self.status_code = status_code
        self.status_line = sanitize_detail(status_line)
        self.error_kind = error_kind
        IOError.__init__(
            self, "WebSocket upgrade rejected (%s)" % self.status_line
        )


# The one sentence Google's edge serves when it refuses the client itself.
EDGE_BLOCK_MARKERS = (
    "does not have permission to get url",
    "client does not have permission",
)
EDGE_BLOCK_REPORTED = [False]


def upgrade_rejection_kind(status_code, body_detail):
    """Separate a Gemini denial from a refusal somewhere on the network path.

    The Live API answers a denied request with its documented JSON error body.
    A 403 carrying an HTML page was written by something in front of the API -
    Google's own edge refusing the client IP, or a proxy or captive portal - so
    the request never reached Gemini and the API key cannot be the cause.
    """
    lowered = (body_detail or "").lower()
    if any(marker in lowered for marker in EDGE_BLOCK_MARKERS):
        return "edge_block"
    if status_code == 403 and lowered.startswith("unparsed_body="):
        return "edge_block"
    return ""


def report_edge_block():
    """Explain a network-path refusal once, not on every retry.

    Without this the viewer only ever sees "403" and spends the evening
    replacing a working API key.
    """
    if EDGE_BLOCK_REPORTED[0]:
        return
    EDGE_BLOCK_REPORTED[0] = True
    log("Gemini refused before the Live API was reached: HTTP 403 whose body "
        "is an HTML page instead of the API's JSON error. The request never "
        "arrived at Gemini, so the API key is not the cause - the exit IP of "
        "the current Internet path is blocked. Replacing the key will not "
        "help; change the VPN/proxy server or the network route.")


def parse_http_status(response):
    """Return a safe HTTP status without logging the credential-bearing URL."""
    try:
        first = response.split("\r\n", 1)[0].strip()
    except Exception:
        first = "unreadable HTTP response"
    first = sanitize_detail(first)
    code = None
    parts = first.split(" ", 2)
    if len(parts) >= 2:
        try:
            code = int(parts[1])
        except Exception:
            pass
    return code, first


def parse_http_error_body(body):
    """Extract only documented Google error fields; never log arbitrary HTML."""
    if not body:
        return ""
    try:
        if not isinstance(body, str):
            body = body.decode("utf-8", "replace")
        try:
            parsed = json.loads(body)
        except ValueError:
            # Chunked framing wraps the JSON in hex length lines, so fall back
            # to the outermost brace pair before giving up on the payload.
            start = body.find("{")
            end = body.rfind("}")
            if start < 0 or end <= start:
                raise
            parsed = json.loads(body[start:end + 1])
        error = parsed.get("error") if isinstance(parsed, dict) else None
        if not isinstance(error, dict):
            return ""
        parts = []
        for key in ("code", "status", "message"):
            if error.get(key) is not None:
                parts.append("%s=%s" % (key, sanitize_detail(error.get(key))))
        return ", ".join(parts)[:240]
    except Exception:
        # A proxy or Google's own edge can answer with an HTML page instead.
        # Dropping it left the status line as the only evidence, which is what
        # made a network block indistinguishable from a rejected API key.  Log
        # a short, tag-free snippet instead.
        try:
            if not isinstance(body, str):
                body = body.decode("utf-8", "replace")
            # Google's edge 403 page carries its stylesheet inline, which
            # otherwise fills the whole snippet with CSS and truncates away the
            # one sentence that says why the request was refused.
            cleaned = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", body)
            text = re.sub(r"<[^>]*>", " ", cleaned)
            text = " ".join(text.split())
            return ("unparsed_body=%s" % sanitize_detail(text)[:180]) if text else ""
        except Exception:
            return ""


def certificate_common_name(certificate, field):
    """Return one public certificate CN without dumping the full certificate."""
    try:
        for relative_name in certificate.get(field, ()):
            for name, value in relative_name:
                if name == "commonName":
                    return sanitize_detail(value)
    except Exception:
        pass
    return "unknown"


def tls_session_summary(tls, verified):
    """Return non-secret TLS diagnostics supported by old embedded Python."""
    version = "unknown"
    cipher_name = "unknown"
    subject = "unknown"
    issuer = "unknown"
    try:
        callback = getattr(tls, "version", None)
        if callback is not None:
            version = sanitize_detail(callback())
    except Exception:
        pass
    try:
        cipher = tls.cipher()
        if cipher:
            cipher_name = sanitize_detail(cipher[0])
    except Exception:
        pass
    try:
        certificate = tls.getpeercert() or {}
        subject = certificate_common_name(certificate, "subject")
        issuer = certificate_common_name(certificate, "issuer")
    except Exception:
        pass
    return ("version=%s cipher=%s verified=%s subject_cn=%s issuer_cn=%s" %
            (version, cipher_name, "yes" if verified else "legacy",
             subject, issuer))


class WebSocket(object):
    def __init__(self, api_key):
        self.api_key = api_key
        self.sock = None
        self.write_lock = threading.Lock()
        self.fragments = bytearray()
        self.fragment_opcode = None
        self.recv_buffer = bytearray()

    def connect(self):
        # Prefer IPv4 because many receiver/router VPN policies cover IPv4 but
        # let an AAAA route bypass the tunnel. Log stage boundaries so a TCP,
        # TLS, proxy/DPI or WebSocket failure can be distinguished remotely.
        tcp_started = steady_time()
        log("Gemini connection stage=tcp_connect started host=%s port=%d family=IPv4" %
            (HOST, PORT))
        try:
            raw = create_ipv4_connection(HOST, PORT, 15)
        except Exception as error:
            log("Gemini connection stage=tcp_connect failed elapsed=%.2fs detail=%s" %
                (steady_time() - tcp_started, sanitize_detail(error)))
            raise
        try:
            peer = raw.getpeername()[0]
            log("Gemini connection stage=tcp_connect complete elapsed=%.2fs peer=%s" %
                (steady_time() - tcp_started, peer))
        except Exception:
            log("Gemini connection stage=tcp_connect complete elapsed=%.2fs peer=unknown" %
                (steady_time() - tcp_started))
        # Keep the connection timeout for the TLS handshake.  Version 0.3.0
        # shortened this to two seconds before wrap_socket(), which made
        # otherwise healthy embedded receivers fail behind a TUN/VPN.
        raw.settimeout(TLS_HANDSHAKE_TIMEOUT_SECONDS)
        context = None
        if hasattr(ssl, "create_default_context"):
            context = ssl.create_default_context()
        tls_started = steady_time()
        log("Gemini connection stage=tls_handshake started timeout=%.1fs sni=%s" %
            (TLS_HANDSHAKE_TIMEOUT_SECONDS, HOST))
        try:
            if context is not None:
                tls = context.wrap_socket(raw, server_hostname=HOST)
            else:
                tls = ssl.wrap_socket(raw, ssl_version=ssl.PROTOCOL_TLSv1_2)
        except Exception as error:
            log("Gemini connection stage=tls_handshake failed elapsed=%.2fs detail=%s" %
                (steady_time() - tls_started, sanitize_detail(error)))
            try:
                raw.close()
            except Exception:
                pass
            raise
        log("Gemini connection stage=tls_handshake complete elapsed=%.2fs %s" %
            (steady_time() - tls_started,
             tls_session_summary(tls, context is not None)))
        tls.settimeout(HTTP_UPGRADE_TIMEOUT_SECONDS)

        nonce = base64.b64encode(os.urandom(16))
        if not isinstance(nonce, str):
            nonce = nonce.decode("ascii")
        path = ("/ws/google.ai.generativelanguage.v1beta."
                "GenerativeService.BidiGenerateContent?key=" + self.api_key)
        request = (
            "GET %s HTTP/1.1\r\n"
            "Host: %s\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            "Sec-WebSocket-Key: %s\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            "User-Agent: e2dub/1.2.45\r\n\r\n"
        ) % (path, HOST, nonce)
        upgrade_started = steady_time()
        log("Gemini connection stage=websocket_upgrade started timeout=%.1fs" %
            HTTP_UPGRADE_TIMEOUT_SECONDS)
        try:
            tls.sendall(request.encode("ascii"))
            log("Gemini connection stage=websocket_upgrade request_sent")
            response, remainder = self._read_headers(tls)
            lines = response.split("\r\n")
            status_code, status_line = parse_http_status(response)
            log("Gemini connection stage=websocket_upgrade response elapsed=%.2fs status=%s" %
                (steady_time() - upgrade_started,
                 status_code if status_code is not None else "unknown"))
            if not lines or " 101 " not in lines[0]:
                body = self._read_http_error_body(tls, lines, remainder)
                body_detail = parse_http_error_body(body)
                if body_detail:
                    body_detail = body_detail.replace(self.api_key, "[redacted]")
                    status_line = "%s: %s" % (status_line, body_detail)
                raise WebSocketUpgradeError(
                    status_code, status_line,
                    upgrade_rejection_kind(status_code, body_detail),
                )
            headers = {}
            for line in lines[1:]:
                if ":" in line:
                    name, value = line.split(":", 1)
                    headers[name.strip().lower()] = value.strip()
            expected = base64.b64encode(hashlib.sha1(
                (nonce + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")
            ).digest())
            if not isinstance(expected, str):
                expected = expected.decode("ascii")
            if headers.get("sec-websocket-accept") != expected:
                raise IOError("Invalid WebSocket handshake")
        except Exception as error:
            log("Gemini connection stage=websocket_upgrade failed elapsed=%.2fs detail=%s" %
                (steady_time() - upgrade_started, sanitize_detail(error)))
            try:
                tls.close()
            except Exception:
                pass
            raise
        tls.settimeout(WEBSOCKET_READ_TIMEOUT_SECONDS)
        self.recv_buffer = bytearray(remainder)
        self.sock = tls
        log("Gemini connection stage=websocket_upgrade complete elapsed=%.2fs buffered=%d" %
            (steady_time() - upgrade_started, len(remainder)))

    def _read_headers(self, sock):
        data = bytearray()
        marker = b"\r\n\r\n"
        while data.find(marker) < 0:
            chunk = sock.recv(1024)
            if not chunk:
                raise IOError("Connection closed during handshake")
            data.extend(bytearray(chunk))
            if len(data) > 32768:
                raise IOError("Oversized handshake")
        end = data.find(marker) + len(marker)
        raw = to_bytes(data[:end])
        remainder = to_bytes(data[end:])
        text = raw.decode("iso-8859-1") if not isinstance(raw, str) else raw
        return text, remainder

    def _read_http_error_body(self, sock, header_lines, remainder):
        length = 0
        for line in header_lines[1:]:
            if line.lower().startswith("content-length:"):
                try:
                    length = min(4096, int(line.split(":", 1)[1].strip()))
                except Exception:
                    length = 0
                break
        data = bytearray(remainder[:4096])
        while length and len(data) < length:
            try:
                chunk = sock.recv(min(1024, length - len(data)))
            except Exception as error:
                if is_read_timeout(error):
                    break
                raise
            if not chunk:
                break
            data.extend(bytearray(chunk))
        return to_bytes(data[:length or len(data)])

    def send_json(self, value):
        payload = json.dumps(value, separators=(",", ":"))
        self.send_frame(0x1, payload.encode("utf-8"))

    def send_frame(self, opcode, payload):
        if self.sock is None:
            raise IOError("WebSocket is closed")
        if isinstance(payload, bytearray):
            payload = to_bytes(payload)
        length = len(payload)
        header = bytearray([0x80 | opcode])
        if length < 126:
            header.append(0x80 | length)
        elif length <= 0xffff:
            header.append(0x80 | 126)
            header.extend(bytearray(struct.pack("!H", length)))
        else:
            header.append(0x80 | 127)
            header.extend(bytearray(struct.pack("!Q", length)))
        mask = os.urandom(4)
        header.extend(bytearray(mask))
        masked = bytearray(payload)
        mask_values = bytearray(mask)
        for index in range(length):
            masked[index] ^= mask_values[index & 3]
        packet = header + masked
        packet = to_bytes(packet)
        with self.write_lock:
            self.sock.sendall(packet)

    def recv_message(self):
        while True:
            first = self._recv_exact(2)
            b1, b2 = bytearray(first)
            final = bool(b1 & 0x80)
            if b1 & 0x70:
                raise IOError("Unsupported WebSocket RSV bits")
            opcode = b1 & 0x0f
            masked = bool(b2 & 0x80)
            if masked:
                raise IOError("Protocol error: masked server frame")
            length = b2 & 0x7f
            if length == 126:
                length = struct.unpack("!H", self._recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._recv_exact(8))[0]
            if length > MAX_WS_MESSAGE_BYTES:
                raise IOError("WebSocket frame is too large")
            if opcode >= 0x8 and (not final or length > 125):
                raise IOError("Invalid WebSocket control frame")
            mask = self._recv_exact(4) if masked else None
            payload = bytearray(self._recv_exact(length))
            if mask:
                mask_values = bytearray(mask)
                for index in range(length):
                    payload[index] ^= mask_values[index & 3]

            raw_payload = to_bytes(payload)
            if opcode == 0x8:
                code = 1005
                reason = ""
                if len(raw_payload) >= 2:
                    code = struct.unpack("!H", raw_payload[:2])[0]
                    try:
                        reason = raw_payload[2:].decode("utf-8", "replace")
                    except Exception:
                        reason = "unreadable"
                try:
                    self.send_frame(0x8, raw_payload or struct.pack("!H", 1000))
                except Exception:
                    pass
                raise WebSocketClosed(code, reason)
            if opcode == 0x9:
                self.send_frame(0xA, raw_payload)
                continue
            if opcode == 0xA:
                continue
            if opcode in (0x1, 0x2):
                if self.fragment_opcode is not None:
                    raise IOError("Unexpected data frame during fragmentation")
                if final:
                    return opcode, raw_payload
                self.fragment_opcode = opcode
                self.fragments = bytearray(payload)
                continue
            if opcode == 0x0 and self.fragment_opcode is not None:
                self.fragments.extend(payload)
                if len(self.fragments) > MAX_WS_MESSAGE_BYTES:
                    raise IOError("WebSocket message is too large")
                if final:
                    result = self.fragments
                    result_opcode = self.fragment_opcode
                    self.fragments = bytearray()
                    self.fragment_opcode = None
                    raw = to_bytes(result)
                    return result_opcode, raw
                continue
            raise IOError("Unsupported WebSocket opcode %s" % opcode)

    def _recv_exact(self, size):
        chunks = []
        remaining = size
        if self.recv_buffer:
            count = min(remaining, len(self.recv_buffer))
            chunks.append(to_bytes(self.recv_buffer[:count]))
            del self.recv_buffer[:count]
            remaining -= count
        sock = self.sock
        if sock is None:
            raise IOError("WebSocket is closed")
        while remaining:
            try:
                chunk = sock.recv(remaining)
            except Exception as error:
                if is_read_timeout(error):
                    if STOP.is_set():
                        raise IOError("Stopping")
                    continue
                raise
            if not chunk:
                raise IOError("WebSocket connection lost")
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)

    def close(self):
        sock = self.sock
        self.sock = None
        if sock is not None:
            # Safe even if a signal interrupts send_frame under write_lock.
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass
            try:
                sock.close()
            except Exception:
                pass


STOP = threading.Event()
INPUT_QUEUE = queue.Queue(SUBTITLE_INPUT_QUEUE_FRAMES)
INPUT_QUEUE_FULL_DROPS = [0]
INPUT_DISCONNECTED_DROPS = [0]
INPUT_READY = threading.Event()
STREAM_ACCEPTING_INPUT = threading.Event()
CURRENT_WS = [None]
SESSION_HANDLE = [None]


def read_api_key():
    with open(KEY_FILE, "rb") as handle:
        key = handle.read(4096).strip()
    if not key:
        raise ValueError("API key file is empty")
    if not isinstance(key, str):
        key = key.decode("ascii")
    if any(ch.isspace() for ch in key):
        raise ValueError("API key file contains whitespace")
    return key


def ebml_vint(data, offset, keep_marker=False):
    if offset >= len(data):
        return None
    first = data[offset]
    if not isinstance(first, int):
        first = ord(first)
    mask = 0x80
    width = 1
    while width <= 8 and not (first & mask):
        mask >>= 1
        width += 1
    if width > 8 or offset + width > len(data):
        return None
    value = first if keep_marker else first & (mask - 1)
    for index in range(1, width):
        item = data[offset + index]
        if not isinstance(item, int):
            item = ord(item)
        value = (value << 8) | item
    return value, width


class MatroskaPCMExtractor(object):
    """Extract un-laced PCM blocks from FFmpeg's bounded live clusters."""
    CLUSTER_ID = b"\x1f\x43\xb6\x75"

    def __init__(self):
        self.buffer = bytearray()

    def _block(self, payload):
        track = ebml_vint(payload, 0)
        if track is None:
            return b""
        _track_number, width = track
        if len(payload) < width + 3:
            return b""
        flags = payload[width + 2]
        if not isinstance(flags, int):
            flags = ord(flags)
        if flags & 0x06:
            return b""
        return bytes(payload[width + 3:])

    def _elements(self, payload):
        output = []
        offset = 0
        while offset < len(payload):
            id_info = ebml_vint(payload, offset, keep_marker=True)
            if id_info is None:
                break
            identifier, id_width = id_info
            size_info = ebml_vint(payload, offset + id_width)
            if size_info is None:
                break
            size, size_width = size_info
            start = offset + id_width + size_width
            end = start + size
            if end > len(payload):
                break
            body = payload[start:end]
            if identifier in (0xA3, 0xA1):
                pcm = self._block(body)
                if pcm:
                    output.append(pcm)
            elif identifier == 0xA0:
                output.extend(self._elements(body))
            offset = end
        return output

    def feed(self, chunk):
        if chunk:
            self.buffer.extend(bytearray(chunk))
        output = []
        while True:
            start = self.buffer.find(self.CLUSTER_ID)
            if start < 0:
                if len(self.buffer) > 3:
                    del self.buffer[:-3]
                break
            if start:
                del self.buffer[:start]
            size_info = ebml_vint(self.buffer, len(self.CLUSTER_ID))
            if size_info is None:
                break
            size, width = size_info
            header = len(self.CLUSTER_ID) + width
            if size > 1024 * 1024:
                del self.buffer[0]
                continue
            end = header + size
            if len(self.buffer) < end:
                break
            output.extend(self._elements(self.buffer[header:end]))
            del self.buffer[:end]
        return output


def stdin_reader():
    pending = bytearray()
    extractor = MatroskaPCMExtractor() if MATROSKA_PCM_MODE else None
    total_bytes = 0
    last_state_at = 0.0
    last_signal_at = 0.0
    signal_frames = 0
    set_input_state("waiting", 0, 0.0)
    while not STOP.is_set():
        try:
            chunk = os.read(0, 8192)
        except OSError as error:
            if error.errno == errno.EINTR:
                continue
            log("Source PCM read failed: %s" % sanitize_detail(error))
            set_input_state("stopped", total_bytes, last_signal_at)
            STOP.set()
            return
        if not chunk:
            set_input_state("stopped", total_bytes, last_signal_at)
            STOP.set()
            return
        chunks = extractor.feed(chunk) if extractor is not None else (chunk,)
        for pcm in chunks:
            pending.extend(bytearray(pcm))
            while len(pending) >= INPUT_CHUNK_BYTES:
                frame = pending[:INPUT_CHUNK_BYTES]
                del pending[:INPUT_CHUNK_BYTES]
                raw = to_bytes(frame)
                source_start = total_bytes / 32000.0
                total_bytes += len(raw)
                source_end = total_bytes / 32000.0
                captured_at = steady_time()
                if pcm_has_meaningful_signal(raw):
                    signal_frames += 1
                    last_signal_at = captured_at
                    if signal_frames >= INPUT_SIGNAL_CONFIRM_FRAMES:
                        INPUT_READY.set()
                    input_state = ("ready" if INPUT_READY.is_set()
                                   else "detecting")
                else:
                    signal_frames = 0
                    input_state = "silence"
                now = steady_time()
                if not last_state_at or now - last_state_at >= 1.0:
                    set_input_state(input_state, total_bytes, last_signal_at)
                    last_state_at = now
                if not STREAM_ACCEPTING_INPUT.is_set():
                    # A subtitle for audio captured during a reconnect cannot
                    # be produced until after setup latency. Replaying it made
                    # Gemini work through historical speech, delayed the first
                    # fresh cue by tens of seconds, then flooded the overlay.
                    INPUT_DISCONNECTED_DROPS[0] += 1
                    continue
                try:
                    INPUT_QUEUE.put_nowait(
                        (raw, source_start, source_end, captured_at)
                    )
                except queue.Full:
                    # Live subtitles prefer the newest speech. If Gemini or the
                    # scheduler pauses, drop the oldest frame instead of building
                    # a multi-second FIFO behind the live picture.
                    try:
                        INPUT_QUEUE.get_nowait()
                        INPUT_QUEUE_FULL_DROPS[0] += 1
                    except queue.Empty:
                        pass
                    try:
                        INPUT_QUEUE.put_nowait(
                            (raw, source_start, source_end, captured_at)
                        )
                    except queue.Full:
                        INPUT_QUEUE_FULL_DROPS[0] += 1




def setup_message(profile="official", subtitles=True, target_language=None,
                  session_handle=None):
    """Build the bare Live Translation setup accepted by the Live endpoint.

    Keep translation in generationConfig, but keep audio transcription at the
    BidiGenerateContentSetup level.  The DreamOS hardware endpoint rejects the
    guide-example nesting with WebSocket 1007/Invalid JSON.  No custom VAD,
    custom VAD or context compression is enabled here.
    """
    target_language = target_language or TARGET_LANGUAGE
    if target_language not in ("fa", "ar"):
        raise ValueError("Unsupported target language")
    if profile != "official":
        raise ValueError("Unknown setup profile")
    return {
        "setup": {
            "model": "models/" + MODEL,
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "translationConfig": {
                    "targetLanguageCode": target_language,
                    "echoTargetLanguage": False,
                },
            },
            "inputAudioTranscription": {},
            "outputAudioTranscription": {},
            "sessionResumption": {"handle": session_handle},
        }
    }


def api_error_text(error):
    if not isinstance(error, dict):
        return sanitize_detail(error)
    parts = []
    for key in ("code", "status", "message"):
        if error.get(key) is not None:
            parts.append("%s=%s" % (key, sanitize_detail(error.get(key))))
    return ", ".join(parts) or "unspecified Live API error"


def should_fast_reconnect(error):
    """Retry transport loss quickly, but back off quota/policy failures."""
    if isinstance(error, GoAwayError):
        return True
    if isinstance(error, (LiveAPIError, WebSocketUpgradeError)):
        return False
    if isinstance(error, WebSocketClosed):
        return error.code not in (1008, 1011, 1013)
    return True


def goaway_reconnect_delay(value, margin=8.0):
    """Rotate before shutdown while using most of the advertised window."""
    match = re.search(r"([0-9]+(?:\.[0-9]+)?)", str(value or ""))
    if match is None:
        return 0.0
    return max(0.0, float(match.group(1)) - float(margin))


def receiver(ws, dead, ready, failure, state_context, flow):
    """Receive translated text; never derive timing from translated PCM."""
    reported_input = False
    flow.setdefault("subtitle_current", u"")
    flow.setdefault("input_transcription", u"")
    flow.setdefault("subtitle_sequence", 0)
    flow.setdefault("subtitle_turn_id", 1)
    flow.setdefault("subtitle_revision", 0)
    flow.setdefault("subtitle_cue_id", 1)
    flow.setdefault("subtitle_active_cue_id", None)
    flow.setdefault("subtitle_active_revision", 0)
    flow.setdefault("subtitle_active_text", u"")
    flow.setdefault("subtitle_committed_len", 0)
    flow.setdefault("subtitle_pending_since", 0.0)
    flow.setdefault("subtitle_lock", threading.Lock())
    flow.setdefault("subtitle_chunks", 0)
    flow.setdefault("subtitle_chars", 0)
    flow.setdefault("subtitle_last_at", 0.0)
    flow.setdefault("pcm_first_sent_at", 0.0)
    flow.setdefault("input_first_at", 0.0)
    flow.setdefault("input_last_at", 0.0)
    flow.setdefault("input_chunks", 0)
    flow.setdefault("output_first_at", 0.0)
    flow.setdefault("output_last_at", 0.0)
    flow.setdefault("output_max_gap", 0.0)
    flow.setdefault("turn_complete_count", 0)
    flow.setdefault("interrupted_count", 0)
    try:
        while not STOP.is_set() and not dead.is_set():
            rotate_at = flow.get("go_away_reconnect_at")
            if rotate_at is not None and steady_time() >= rotate_at:
                raise GoAwayError("scheduled session rotation")
            opcode, payload = ws.recv_message()
            if not isinstance(payload, str):
                payload = payload.decode("utf-8", "replace")
            message = json.loads(payload)
            if not isinstance(message, dict):
                raise IOError("Unexpected non-object Live API message")
            if message.get("error") is not None:
                raise LiveAPIError(api_error_text(message.get("error")))
            if message.get("setupComplete") is not None:
                set_state("ready", **state_context)
                ready.set()
            update = message.get("sessionResumptionUpdate")
            if update and update.get("resumable") and update.get("newHandle"):
                SESSION_HANDLE[0] = update.get("newHandle")
            if message.get("goAway") is not None:
                go_away = message.get("goAway") or {}
                if not flow.get("go_away_seen"):
                    flow["go_away_seen"] = True
                    flow["go_away_reconnect_at"] = (
                        steady_time() + goaway_reconnect_delay(
                            go_away.get("timeLeft"))
                    )
                    log("Gemini subtitle session rotation announced; "
                        "continuing until the safe reconnect point "
                        "(timeLeft=%s)" % sanitize_detail(
                            go_away.get("timeLeft", "unknown")))
            content = message.get("serverContent") or {}
            input_transcription = content.get("inputTranscription") or {}
            input_chunk = input_transcription.get("text")
            if input_chunk:
                now_input = steady_time()
                flow["input_transcription"] = merge_transcription(
                    flow.get("input_transcription", u""), input_chunk
                )
                flow["input_chunks"] = int(flow.get("input_chunks", 0)) + 1
                flow["input_last_at"] = now_input
                if not flow.get("input_first_at"):
                    flow["input_first_at"] = now_input
                if not reported_input:
                    pcm_start = float(flow.get("pcm_first_sent_at", 0.0) or 0.0)
                    latency = (now_input - pcm_start) if pcm_start else -1.0
                    log("First source transcription received (pcm_to_input=%.3fs)" % latency)
                    reported_input = True
            if content.get("interrupted"):
                flow["interrupted_count"] = int(flow.get("interrupted_count", 0)) + 1
                finish_subtitle_turn(flow, interrupted=True)
                log("Gemini interrupted unfinished subtitle turn")
                continue
            output_transcription = content.get("outputTranscription") or {}
            subtitle_chunk = output_transcription.get("text")
            if subtitle_chunk:
                now_output = steady_time()
                previous_output = float(flow.get("output_last_at", 0.0) or 0.0)
                if previous_output:
                    gap = max(0.0, now_output - previous_output)
                    flow["output_max_gap"] = max(float(flow.get("output_max_gap", 0.0) or 0.0), gap)
                    if gap >= 2.0:
                        log("Subtitle output gap=%.3fs" % gap)
                if flow["subtitle_chunks"] == 0:
                    flow["output_first_at"] = now_output
                    pcm_start = float(flow.get("pcm_first_sent_at", 0.0) or 0.0)
                    input_first = float(flow.get("input_first_at", 0.0) or 0.0)
                    pcm_latency = (now_output - pcm_start) if pcm_start else -1.0
                    input_latency = (now_output - input_first) if input_first else -1.0
                    log("First %s output transcription received (pcm_to_output=%.3fs input_to_output=%.3fs)" %
                        (TARGET_LANGUAGE, pcm_latency, input_latency))
                publish_subtitle_chunk(flow, subtitle_chunk)
                flow["subtitle_chunks"] += 1
                flow["subtitle_chars"] += len(subtitle_chunk)
                flow["subtitle_last_at"] = now_output
                flow["output_last_at"] = now_output
                set_state("streaming", **state_context)
            if content.get("turnComplete"):
                flow["turn_complete_count"] = int(flow.get("turn_complete_count", 0)) + 1
                # Flush the final short fragment once. Never republish the full
                # growing turn, which caused the old typewriter/train effect.
                finish_subtitle_turn(flow)
    except Exception as error:
        if not STOP.is_set():
            failure.append(error)
            log("Receiver disconnected: %s" % sanitize_detail(error))
        dead.set()


def discard_queued_input():
    """Drop all PCM already queued and return the number of discarded frames.

    This is intentionally used after Gemini setup completes. Audio captured
    during TLS/WebSocket/setup is already behind live television by definition;
    sending it would permanently establish a delayed subtitle timeline.
    """
    dropped = 0
    while True:
        try:
            INPUT_QUEUE.get_nowait()
            dropped += 1
        except queue.Empty:
            return dropped


def input_queue_depth():
    try:
        return int(INPUT_QUEUE.qsize())
    except Exception:
        return -1


def input_frame_age_seconds(captured_at, now=None):
    if captured_at is None:
        return None
    if now is None:
        now = steady_time()
    return max(0.0, float(now) - float(captured_at))


def connect_and_stream(api_key, profile, attempt, result,
                       reconnect_detail=None, resume=False):
    discard_queued_input()
    ws = WebSocket(api_key)
    CURRENT_WS[0] = ws
    setup_started_at = steady_time()
    try:
        state_context = {"profile": profile, "attempt": attempt}
        set_state("connecting", detail=reconnect_detail, **state_context)
        ws.connect()
        log("Connected to Gemini Live API; subtitle profile=%s attempt=%s "
            "setup_layout=top_level_transcription" % (profile, attempt))
        if resume and SESSION_HANDLE[0]:
            log("Resuming Gemini subtitle session with server-issued token")
        ws.send_json(setup_message(
            profile, True,
            session_handle=SESSION_HANDLE[0] if resume else None
        ))
        if attempt <= 1:
            set_subtitle("", 0)
        dead = threading.Event()
        ready = threading.Event()
        failure = []
        flow = {
            "input_bytes": 0,
            "started": steady_time(),
            "last_log": steady_time(),
            "subtitle_current": u"",
            "input_transcription": u"",
            "subtitle_sequence": 0,
            "subtitle_turn_id": 1,
            "subtitle_revision": 0,
            "subtitle_cue_id": attempt * 100000 + 1,
            "subtitle_active_cue_id": None,
            "subtitle_active_revision": 0,
            "subtitle_active_text": u"",
            "subtitle_committed_len": 0,
            "subtitle_pending_since": 0.0,
            "subtitle_lock": threading.Lock(),
            "subtitle_chunks": 0,
            "subtitle_chars": 0,
            "subtitle_last_at": 0.0,
            "pcm_first_sent_at": 0.0,
            "input_first_at": 0.0,
            "input_last_at": 0.0,
            "input_chunks": 0,
            "output_first_at": 0.0,
            "output_last_at": 0.0,
            "output_max_gap": 0.0,
            "turn_complete_count": 0,
            "interrupted_count": 0,
        }
        thread = threading.Thread(
            target=receiver,
            args=(ws, dead, ready, failure, state_context, flow),
        )
        thread.daemon = True
        thread.start()
        deadline = steady_time() + SETUP_TIMEOUT_SECONDS
        while not STOP.is_set() and not dead.is_set() and not ready.is_set():
            if steady_time() >= deadline:
                raise IOError("Timed out waiting for setupComplete")
            STOP.wait(0.1)
        if dead.is_set():
            if failure:
                raise failure[0]
            raise IOError("Connection ended during setup without an error message")
        # Anything captured while the Live API setup was negotiating is no
        # longer live. Throw it away once setupComplete arrives and begin from
        # the next fresh DVB frame. This prevents a startup backlog from
        # becoming a permanent subtitle offset.
        startup_dropped = discard_queued_input()
        STREAM_ACCEPTING_INPUT.set()
        log(
            "Gemini subtitle session is ready (profile=%s, setup=%.1fs, "
            "startup_dropped=%d)" %
            (profile, steady_time() - setup_started_at, startup_dropped)
        )
        result["ready"] = True
        reported_input_send = False
        stale_dropped = 0
        last_input_age_ms = -1.0
        stream_started_at = 0.0
        while not STOP.is_set() and not dead.is_set():
            chunk = None
            try:
                chunk = INPUT_QUEUE.get(timeout=0.25)
            except queue.Empty:
                pass
            if chunk is not None:
                source_start = None
                source_end = None
                captured_at = None
                if isinstance(chunk, tuple) and len(chunk) == 4:
                    chunk, source_start, source_end, captured_at = chunk
                now_before_send = steady_time()
                if captured_at is not None:
                    input_age = input_frame_age_seconds(
                        captured_at, now_before_send
                    )
                    last_input_age_ms = input_age * 1000.0
                    allowance = SUBTITLE_INPUT_MAX_AGE_SECONDS
                    if input_age > allowance:
                        stale_dropped += 1
                        # Do not translate historical speech against the current
                        # live picture. The next fresh frame is preferable.
                        continue
                else:
                    last_input_age_ms = -1.0
                encoded = base64.b64encode(chunk)
                if not isinstance(encoded, str):
                    encoded = encoded.decode("ascii")
                ws.send_json({
                    "realtimeInput": {
                        "audio": {
                            "mimeType": "audio/pcm;rate=16000",
                            "data": encoded
                        }
                    }
                })
                flow["input_bytes"] += len(chunk)
                if source_end is not None:
                    flow["input_source_start"] = source_start
                    flow["input_source_end"] = source_end
                    flow["input_captured_at"] = captured_at
                    flow["input_sent_at"] = steady_time()
                if not reported_input_send:
                    stream_started_at = steady_time()
                    flow["pcm_first_sent_at"] = stream_started_at
                    log(
                        "Source PCM is streaming to Gemini subtitle engine "
                        "(input_age_ms=%.0f queue_depth=%d stale_dropped=%d "
                        "startup_dropped=%d queue_full_dropped=%d "
                        "disconnected_dropped=%d)" %
                        (last_input_age_ms, input_queue_depth(), stale_dropped,
                         startup_dropped, INPUT_QUEUE_FULL_DROPS[0],
                         INPUT_DISCONNECTED_DROPS[0])
                    )
                    set_state("streaming", profile=profile, attempt=attempt)
                    reported_input_send = True
            now = steady_time()
            # Release an unfinished subtitle after a short wall-clock wait even
            # when Gemini has not sent another transcription message. This is
            # what keeps local cue-building latency below roughly 0.4-0.65s.
            flush_subtitle_cues(flow, force=False)
            if now - flow["last_log"] >= FLOW_LOG_INTERVAL_SECONDS:
                pcm_start = float(flow.get("pcm_first_sent_at", 0.0) or 0.0)
                input_first = float(flow.get("input_first_at", 0.0) or 0.0)
                output_first = float(flow.get("output_first_at", 0.0) or 0.0)
                log(
                    "Subtitle flow: sent=%.1fs live_run=%.1fs input_chunks=%d "
                    "output_chunks=%d chars=%d subtitle_age=%.1fs input_age_ms=%.0f "
                    "queue_depth=%d stale_dropped=%d startup_dropped=%d "
                    "queue_full_dropped=%d disconnected_dropped=%d "
                    "pcm_to_input=%.3fs pcm_to_output=%.3fs "
                    "output_max_gap=%.3fs turn_complete=%d interrupted=%d" % (
                        flow["input_bytes"] / 32000.0,
                        (now - stream_started_at if stream_started_at else 0.0),
                        flow.get("input_chunks", 0), flow["subtitle_chunks"],
                        flow["subtitle_chars"],
                        (now - flow["subtitle_last_at"]
                         if flow["subtitle_last_at"] else -1.0),
                        last_input_age_ms, input_queue_depth(), stale_dropped,
                        startup_dropped, INPUT_QUEUE_FULL_DROPS[0],
                        INPUT_DISCONNECTED_DROPS[0],
                        ((input_first - pcm_start) if input_first and pcm_start else -1.0),
                        ((output_first - pcm_start) if output_first and pcm_start else -1.0),
                        float(flow.get("output_max_gap", 0.0) or 0.0),
                        int(flow.get("turn_complete_count", 0)),
                        int(flow.get("interrupted_count", 0)),
                    )
                )
                flow["last_log"] = now
        if not STOP.is_set():
            if failure:
                raise failure[0]
            raise IOError("Connection ended")
    finally:
        STREAM_ACCEPTING_INPUT.clear()
        discard_queued_input()
        ws.close()
        if 'dead' in locals():
            dead.set()
        if 'thread' in locals():
            thread.join(0.4)
        if CURRENT_WS[0] is ws:
            CURRENT_WS[0] = None


def stop_handler(signum, frame):
    STOP.set()
    ws = CURRENT_WS[0]
    if ws is not None:
        ws.close()


def main():
    signal.signal(signal.SIGTERM, stop_handler)
    signal.signal(signal.SIGINT, stop_handler)
    try:
        api_key = read_api_key()
    except Exception as error:
        log("Cannot read %s: %s" % (KEY_FILE, error))
        return 2

    set_state("starting")
    set_subtitle("", 0)
    worker_threads = []
    targets = [] if CONNECTION_PROBE_MODE else [stdin_reader]
    for target in targets:
        thread = threading.Thread(target=target)
        thread.daemon = True
        thread.start()
        worker_threads.append(thread)

    if not CONNECTION_PROBE_MODE:
        set_state("waiting_input")
        while not STOP.is_set() and not INPUT_READY.wait(0.25):
            pass
        if STOP.is_set():
            set_state("stopped")
            return 0
        log("Meaningful live channel audio detected; subtitle Gemini may start")

    backoff = 2
    attempt = 0
    reconnect_detail = None
    resume = False
    SESSION_HANDLE[0] = None
    while not STOP.is_set():
        attempt += 1
        # Live Translation is a continuous translation stream. Keep every
        # attempt on the exact official bare profile; do not reintroduce the
        # old agent/VAD/session-management settings on reconnect.
        profile = "official"
        result = {"ready": False}
        try:
            connect_and_stream(
                api_key, profile, attempt, result, reconnect_detail, resume
            )
            backoff = 2
            reconnect_detail = None
        except Exception as error:
            if STOP.is_set():
                break
            healthy_session = result.get("ready")
            fast_reconnect = healthy_session and should_fast_reconnect(error)
            resume = bool(fast_reconnect and SESSION_HANDLE[0])
            if fast_reconnect:
                backoff = 2
            detail = sanitize_detail(error)
            error_kind = getattr(error, "error_kind", "")
            if error_kind == "edge_block":
                report_edge_block()
            reconnect_detail = detail
            delay = (HEALTHY_RECONNECT_DELAY_SECONDS
                     if fast_reconnect else backoff)
            set_state("retrying", profile=profile, attempt=attempt, detail=detail,
                      error_type=error_kind)
            log("Subtitle connection failed (profile=%s); retrying in %.2fs: %s" %
                (profile, delay, detail))
            STOP.wait(delay)
            if not fast_reconnect:
                backoff = min(backoff * 2, 30)
    STOP.set()
    for thread in worker_threads:
        try:
            thread.join(0.4)
        except Exception:
            pass
    set_subtitle("", 0)
    if not CONNECTION_PROBE_MODE:
        set_input_state("stopped")
    set_state("stopped")
    log("Stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
