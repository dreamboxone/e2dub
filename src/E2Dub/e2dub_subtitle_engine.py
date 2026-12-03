#!/usr/bin/python
# -*- coding: utf-8 -*-
# E2Dub - live AI dubbing and subtitle translation for Enigma2.
# Copyright (c) 2026 Routekernel. All rights reserved.
# Proprietary software. Redistribution, modification or republication
# under another name is prohibited. See LICENSE. https://t.me/Routekernel1
from __future__ import print_function

import os
import subprocess


FFMPEG_DEBUG_MARKER = "/tmp/e2dub-ffmpeg-debug"


def ffmpeg_diagnostic_loglevel():
    """Return the playback FFmpeg log level for this session."""
    try:
        if os.path.exists(FFMPEG_DEBUG_MARKER):
            return "warning"
    except Exception:
        pass
    return "fatal"

try:
    from .e2dub_engine_common import EngineProcesses, build_capture_plan
except (ImportError, ValueError):
    from e2dub_engine_common import EngineProcesses, build_capture_plan


class SubtitleEngine(EngineProcesses):
    """Live subtitles with an optional fixed, monotonic viewer A/V delay.

    Gemini always receives the pre-delay transport stream.  When the DreamOS
    subtitle delay is enabled, the broadcaster TS is held in the bounded RAM
    relay, remuxed bit-exact to an isolated local DVB identity, and played at
    1.000x through Enigma2's native HTTP/TS service.  No seek, Timeshift,
    playback-rate correction, audio re-encode, or video re-encode is used.
    """

    def __init__(self, runtime):
        EngineProcesses.__init__(self)
        self.runtime = runtime
        self.fixed_delay = 0.0
        self.relay_delay = 0.0

    def _start_dreamos_passive_capture(self, context):
        """Read active audio through Linux DVB demux when A/V delay is off."""
        r = self.runtime
        pid = context.get("audio_pid")
        pmt_pid = context.get("pmt_pid")
        if pid is None:
            raise RuntimeError("Active DVB audio PID is unavailable")
        if pmt_pid is None:
            raise RuntimeError("Active DVB PMT PID is unavailable")
        tap_args = [
            context["worker_python"], "-u", context["dvb_audio_tap"],
            "--pid", str(int(pid)),
            "--pmt-pid", str(int(pmt_pid)),
        ]
        # The passive fallback mini-TS carries PAT, PMT and selected audio.
        decode_args = [
            context["ffmpeg_path"], "-nostdin", "-hide_banner",
            "-loglevel", "fatal", "-thread_queue_size", "64",
            "-probesize", "262144", "-analyzeduration", "500000",
            "-f", "mpegts", "-i", "pipe:0",
            "-map", "0:a:0", "-vn", "-sn", "-dn",
            "-c:a", "pcm_s16le", "-ar", "16000", "-ac", "1",
            "-f", "s16le", "pipe:1",
        ]
        self.capture_process = r["spawn"](
            tap_args, stdout=subprocess.PIPE
        )
        self.capture_decode_process = r["spawn"](
            decode_args, stdin=self.capture_process.stdout,
            stdout=subprocess.PIPE,
        )
        self.capture_process.stdout.close()
        r["log"](
            "Subtitle capture backend: passive DreamOS DVB mini-TS tap "
            "(PAT=0x0 PMT=0x%X AUDIO=0x%X); streamproxy not opened" %
            (int(pmt_pid), int(pid))
        )
        return self.capture_decode_process.stdout, False

    def _start_oe_capture(self, context):
        r = self.runtime
        # OE-Alliance streamproxy answers 401 whenever the image enables
        # streaming authentication, and recent images enable it by default even
        # when no web-interface password is set.  Subtitle mode is overlay-only
        # and never zaps away from the live service, so the passive DVB mini-TS
        # tap stays readable and needs no authentication at all.  DreamOS has
        # used this transport all along; streamproxy remains the fallback.
        capture_input = context["source_url"]
        audio_stream = context["audio_stream"]
        tap_stdout = None
        tap_has_video = False
        audio_pid = context.get("audio_pid")
        pmt_pid = context.get("pmt_pid")
        tap_script = context.get("dvb_audio_tap")
        if tap_script and None not in (audio_pid, pmt_pid):
            video_pid = context.get("video_pid")
            pcr_pid = context.get("pcr_pid") or video_pid
            tap_args = [
                context["worker_python"], "-u", tap_script,
                "--pid", str(int(audio_pid)),
                "--pmt-pid", str(int(pmt_pid)),
            ]
            if video_pid is not None:
                # Ask for the same ordered service TS the audio relay attaches
                # with; the audio-only variant can scan past the source-PCM
                # watchdog on receivers that expose many demux nodes.
                tap_args.extend([
                    "--video-pid", str(int(video_pid)),
                    "--pcr-pid", str(int(pcr_pid)),
                ])
            try:
                self.capture_tap_process = r["spawn"](
                    tap_args, stdout=subprocess.PIPE)
                tap_stdout = self.capture_tap_process.stdout
                # A service TS made by the VU+ DVR tap retains the original
                # transponder PAT, while it forwards only this service's PMT.
                # ``0:a:0`` can therefore resolve to an advertised programme
                # whose PMT is intentionally absent.  Map the PID Enigma2
                # selected instead.  This keeps subtitle capture independent
                # from AudioEngine/its relay and is harmless for the audio-only
                # mini-TS fallback as well.
                capture_input = "pipe:0"
                audio_stream = "0:i:0x%X" % int(audio_pid)
                tap_has_video = video_pid is not None
                if video_pid is not None:
                    r["log"](
                        "Subtitle source: direct DVB service TS "
                        "(PAT=0x0 PMT=0x%X VIDEO=0x%X AUDIO=0x%X PCR=0x%X); "
                        "FFmpeg maps active audio PID directly; "
                        "streamproxy not opened" %
                        (int(pmt_pid), int(video_pid), int(audio_pid),
                         int(pcr_pid))
                    )
                else:
                    r["log"](
                        "Subtitle source: passive DVB mini-TS tap "
                        "(PAT=0x0 PMT=0x%X AUDIO=0x%X); streamproxy not opened"
                        % (int(pmt_pid), int(audio_pid))
                    )
            except Exception as error:
                self.capture_tap_process = None
                tap_stdout = None
                r["log"]("Passive DVB tap unavailable; "
                         "streamproxy fallback: %s" % error)
        plan = build_capture_plan(
            context["ffmpeg_path"], capture_input,
            audio_stream, context["capture_backend"],
            # The small mini-TS probe suits an audio-only tap.  Once the tap
            # carries video the stream is a full ~7 Mbit/s service, where
            # 256 KB is roughly 0.3 s and FFmpeg cannot identify the audio
            # stream before the source-PCM watchdog fires.
            mini_ts=tap_stdout is not None and not tap_has_video,
        )
        r["log"]("Subtitle capture backend: %s" %
                 context["capture_backend"].get(
                     "detail", context["capture_backend"].get("mode")))
        self.capture_process = r["spawn"](
            plan.capture_args, stdin=tap_stdout, stdout=subprocess.PIPE
        )
        if tap_stdout is not None:
            tap_stdout.close()
        helper_input = self.capture_process.stdout
        if plan.bridge_args is not None:
            self.capture_decode_process = r["spawn"](
                plan.bridge_args, stdin=self.capture_process.stdout,
                stdout=subprocess.PIPE,
            )
            self.capture_process.stdout.close()
            helper_input = self.capture_decode_process.stdout
        return helper_input, plan.helper_matroska

    def _start_live_relay_capture(self, context):
        """Listen to the relay's zero-delay UDP tap before viewer buffering."""
        r = self.runtime
        live_capture = (
            "udp://127.0.0.1:%d?fifo_size=4096&overrun_nonfatal=1&"
            "buffer_size=524288" % int(context["live_ts_udp_port"])
        )
        # Delayed subtitles are currently DreamOS-only. Keep the same small
        # probe used by the proven passive 1.1.9 path rather than inheriting
        # AudioEngine's 1 MB probe; otherwise option B would accidentally add
        # capture startup latency before Gemini even sees the live speech.
        if context["capture_backend"].get("mode") == "dreamos-raw-pcm":
            capture_args = [
                context["ffmpeg_path"], "-nostdin", "-hide_banner",
                "-loglevel", "fatal", "-thread_queue_size", "64",
                "-probesize", "262144", "-analyzeduration", "500000",
                "-scan_all_pmts", "1", "-f", "mpegts", "-i", live_capture,
                "-map", context["audio_stream"], "-vn", "-sn", "-dn",
                "-c:a", "pcm_s16le", "-ar", "16000", "-ac", "1",
                "-f", "s16le", "pipe:1",
            ]
            self.capture_process = r["spawn"](
                capture_args, stdout=subprocess.PIPE
            )
            helper_input = self.capture_process.stdout
            helper_matroska = False
        else:
            plan = build_capture_plan(
                context["ffmpeg_path"], live_capture,
                context["audio_stream"], context["capture_backend"],
            )
            self.capture_process = r["spawn"](
                plan.capture_args, stdout=subprocess.PIPE
            )
            helper_input = self.capture_process.stdout
            if plan.bridge_args is not None:
                self.capture_decode_process = r["spawn"](
                    plan.bridge_args, stdin=self.capture_process.stdout,
                    stdout=subprocess.PIPE,
                )
                self.capture_process.stdout.close()
                helper_input = self.capture_decode_process.stdout
            helper_matroska = plan.helper_matroska
        r["log"](
            "Subtitle Gemini capture uses pre-delay live TS tap; viewer RAM "
            "delay cannot enter the transcription path"
        )
        return helper_input, helper_matroska

    def _start_helper(self, context, helper_input, helper_matroska):
        r = self.runtime
        helper_args = [
            context["worker_python"], "-u", context["subtitle_helper"],
        ]
        if helper_matroska:
            helper_args.append("--matroska-pcm")
        helper_args.extend([
            "--language", context["target_language"],
            "--key-file", context["key_file"],
        ])
        line_chars = context.get("subtitle_line_chars")
        if line_chars:
            helper_args.extend(["--line-chars", str(int(line_chars))])
        # How far the viewer's picture lags live.  The helper uses it to decide
        # how much speech may be replayed after a Live API session rotation
        # instead of being dropped from the subtitles.
        av_delay = context.get("subtitle_av_delay")
        if av_delay:
            helper_args.extend(["--av-delay", "%.2f" % float(av_delay)])
        self.helper_process = r["spawn"](
            helper_args, stdin=helper_input
        )
        helper_input.close()

    def _delayed_playback_args(self, context):
        """Bit-exact A/V remux with synthetic DVB ids; timestamps unchanged."""
        ffmpeg = context["ffmpeg_path"]
        is_oe = bool(context["is_oe_alliance"])
        # Playback stays silent by default: the 1 MB capped log must not
        # be flooded by routine FFmpeg chatter.  Creating the marker file
        # raises it for one diagnostic session -- it lives in tmpfs, so a
        # reboot always restores the quiet default.
        loglevel = ffmpeg_diagnostic_loglevel()
        args = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", loglevel]
        if is_oe:
            args.extend([
                "-fflags", "+genpts+discardcorrupt",
                "-dts_delta_threshold", "1",
            ])
        else:
            args.extend([
                "-copyts", "-start_at_zero", "-copytb", "1",
                "-fflags", "+discardcorrupt",
            ])
        args.extend([
            "-thread_queue_size", "1024",
            "-probesize", "1000000", "-analyzeduration", "1000000",
            "-scan_all_pmts", "1", "-f", "mpegts", "-i", "pipe:0",
            "-map", "0:v:0", "-map", context["audio_stream"],
        ])
        if is_oe:
            args.extend(["-fps_mode", "passthrough"])
        else:
            args.extend(["-vsync", "0"])
        args.extend([
            "-c:v", "copy", "-bsf:v", "dump_extra",
            "-c:a", "copy",
            "-threads", "1",
        ])
        # See the AudioEngine note: FFmpeg 3.0 rejects the entire argument list
        # when it meets -max_muxing_queue_size.
        if context.get("supports_max_muxing_queue", True):
            args.extend(["-max_muxing_queue_size", "256"])
        args.extend([
            "-max_interleave_delta", "200000", "-flush_packets", "1",
            "-muxdelay", "0",
        ])
        if is_oe:
            args.extend([
                "-mpegts_copyts", "0", "-avoid_negative_ts", "make_zero",
            ])
        else:
            args.extend([
                "-mpegts_copyts", "1", "-avoid_negative_ts", "disabled",
            ])
        args.extend([
            "-mpegts_flags", "+resend_headers",
            "-mpegts_service_id", str(context["local_service_id"]),
            "-mpegts_transport_stream_id", str(context["local_tsid"]),
            "-mpegts_original_network_id", str(context["local_onid"]),
            "-pat_period", "0.1", "-sdt_period", "0.5",
            "-f", "mpegts", "pipe:1",
        ])
        return args

    def _start_delayed_transport(self, context):
        r = self.runtime
        helper_input, helper_matroska = self._start_live_relay_capture(context)
        self._start_helper(context, helper_input, helper_matroska)

        self.fixed_delay = float(context["subtitle_fixed_delay"])
        self.relay_delay = float(context["subtitle_relay_delay"])
        relay_args = [
            context["worker_python"], "-u", context["relay"],
            context["source_url"], "%.3f" % self.relay_delay,
            str(context["live_ts_udp_port"]), context["relay_state_file"],
        ]
        self.relay_process = r["spawn"](
            relay_args, stdout=subprocess.PIPE, latency_sensitive=True,
        )
        self.playback_process = r["spawn"](
            self._delayed_playback_args(context),
            stdin=self.relay_process.stdout, stdout=subprocess.PIPE,
            latency_sensitive=True,
        )
        self.relay_process.stdout.close()
        # The RAM relay already releases the live TS on a monotonic clock.
        # Do not apply a second byte-rate pacer after FFmpeg remuxing: VBR
        # estimation can under-feed DreamOS and permanently increase the A/V
        # delay after a decoder underrun. Forward remuxed TS immediately; the
        # preserved PCR/PTS and native receiver buffer own the 1.000x clock.
        http_args = [
            context["worker_python"], "-u", context["http_relay"],
            str(context["http_port"]), context["http_state_file"],
        ]
        self.http_process = r["spawn"](
            http_args, stdin=self.playback_process.stdout,
            latency_sensitive=True,
        )
        self.playback_process.stdout.close()
        r["log"](
            "Subtitle fixed A/V delay transport started: target=%.3fs "
            "RAM_relay=%.3fs native_buffer=%dms playback=1.000x "
            "video=copy audio=copy http_pacing=off" %
            (self.fixed_delay, self.relay_delay,
             int(context["subtitle_native_buffer_ms"]))
        )
        return True

    def start(self, context):
        delayed = (not context.get("is_oe_alliance") and
                   float(context.get("subtitle_fixed_delay", 0.0)) > 0.0)
        if delayed:
            return self._start_delayed_transport(context)

        if context.get("is_oe_alliance"):
            helper_input, helper_matroska = self._start_oe_capture(context)
        else:
            helper_input, helper_matroska = self._start_dreamos_passive_capture(context)
        self._start_helper(context, helper_input, helper_matroska)
        self.runtime["log"](
            "SubtitleEngine started: overlay-only; live DVB playback untouched"
        )
        return True

    def process_values(self):
        return self.values()
