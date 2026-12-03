import os
import unittest


ROOT = os.path.dirname(os.path.dirname(__file__))
PLUGIN = os.path.join(ROOT, "src", "E2Dub", "plugin.py")


class DreamOSCompatibilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source_dir = os.path.join(ROOT, "src", "E2Dub")
        parts = []
        for name in (
                "plugin.py", "e2dub_engine_common.py",
                "e2dub_audio_engine.py", "e2dub_subtitle_engine.py",
                "e2dub_audio_helper.py", "e2dub_subtitle_helper.py",
                "e2dub_dvb_audio_tap.py", "e2dub_relay.py"):
            with open(os.path.join(source_dir, name), "r", encoding="utf-8") as handle:
                parts.append(handle.read())
        cls.source = "\n".join(parts)
        with open(os.path.join(source_dir, "e2dub_http.py"),
                  "r", encoding="utf-8") as handle:
            cls.http_source = handle.read()

    def test_dreamos_timer_signal_is_supported(self):
        self.assertIn('getattr(timer, "timeout", None)', self.source)
        self.assertIn("timeout.connect(callback)", self.source)

    def test_timer_connections_are_retained(self):
        self.assertIn("self.switch_timer_conn =", self.source)
        self.assertIn("self.restart_timer_conn =", self.source)
        self.assertIn("self.poll_timer_conn =", self.source)
        self.assertIn("self.menu_close_timer_conn =", self.source)
        self.assertIn("self.volume_apply_timer_conn =", self.source)

    def test_old_crashing_direct_calls_are_absent(self):
        self.assertNotIn("self.switch_timer.callback", self.source)
        self.assertNotIn("self.restart_timer.callback", self.source)
        self.assertNotIn("self.poll_timer.callback", self.source)

    def test_plugin_entrypoint_contains_exception_boundary(self):
        self.assertIn("Rich UI could not open", self.source)
        self.assertIn("Compatibility UI could not open", self.source)

    def test_enigma_callbacks_use_exception_boundaries(self):
        self.assertIn('"ok": self._ok', self.source)
        self.assertIn('"red": self._safe_red_toggle', self.source)
        self.assertNotIn('"green": self.', self.source)
        self.assertIn("self._safe_play_local", self.source)
        self.assertIn("self._safe_poll_processes", self.source)
        self.assertIn("def _emergency_recover", self.source)

    def test_pipeline_lives_outside_the_screen(self):
        self.assertIn("class E2DubController(object):", self.source)
        self.assertIn("if self.controller.start():\n                self._close_to_tv()", self.source)
        self.assertNotIn("def _on_close(self):\n        if self.active:\n            self.stop()", self.source)

    def test_local_playback_waits_for_translated_audio(self):
        self.assertIn('state = helper_state.get("state", "")', self.source)
        self.assertIn(
            'if self.output_mode() == "audio" and state != "audio":',
            self.source,
        )
        self.assertIn("self.switch_timer.start(100, False)", self.source)
        self.assertNotIn("self.switch_timer.start(7000, True)", self.source)

    def test_stable_mux_settings_are_present(self):
        self.assertIn('"-muxdelay", "0"', self.source)
        self.assertIn('"-mpegts_copyts", "1"', self.source)
        self.assertIn('"-avoid_negative_ts", "disabled"', self.source)
        self.assertNotIn('"-muxpreload"', self.source)
        self.assertIn('"-f", "mpegts", "pipe:1"', self.source)
        self.assertNotIn('"-listen", "1", self._local_output()', self.source)
        self.assertIn("HTTP_RELAY", self.source)
        self.assertIn("HTTP_STATE_FILE", self.source)
        self.assertIn("Content-Type: video/MP2T", self.http_source)
        self.assertIn("MAX_PENDING_BYTES = 2 * 1024 * 1024", self.http_source)
        self.assertIn(
            "dropped += (-dropped) % TS_PACKET_BYTES", self.http_source
        )
        self.assertIn("tcp_port_is_listening(UDP_PORT)", self.source)
        self.assertIn('state.upper() == "0A"', self.source)
        self.assertIn(
            "Local translated HTTP listener did not become ready",
            self.source,
        )
        self.assertNotIn("LAPTOP_IP", self.source)
        self.assertNotIn("LAPTOP_PORT", self.source)
        self.assertNotIn('"-f", "tee"', self.source)

    def test_subtitle_passive_capture_includes_pat_pmt_and_audio_metadata(self):
        self.assertIn("def _current_pmt_pid(self):", self.source)
        self.assertIn("iServiceInformation.sPMTPID", self.source)
        self.assertIn('"--pmt-pid"', self.source)
        self.assertIn('PAT, PMT', self.source)

    def test_active_audio_pid_and_hevc_probe_fallback_are_present(self):
        self.assertIn("def _current_audio_pid(self):", self.source)
        self.assertIn("tracks.getCurrentTrack()", self.source)
        self.assertIn("track_info.getPID()", self.source)
        self.assertIn('audio_stream = "0:i:0x%X"', self.source)
        self.assertIn('"-scan_all_pmts", "1"', self.source)
        self.assertNotIn('"-fflags", "nobuffer"', self.source)

    def test_video_continuity_settings_are_present(self):
        self.assertIn('"-copyts", "-start_at_zero"', self.source)
        self.assertNotIn('"-re", "-f", "mpegts", "-i", "pipe:0"', self.source)
        self.assertIn('"-copytb", "1"', self.source)
        self.assertIn('"-vsync", "0"', self.source)
        self.assertIn('"-bsf:v", "dump_extra"', self.source)
        self.assertIn('"-max_interleave_delta", "200000"', self.source)
        self.assertIn('"-flush_packets", "1"', self.source)
        self.assertIn('"-pat_period", "0.1"', self.source)
        self.assertIn('"-sdt_period", "0.5"', self.source)
        self.assertIn("buffer_size=524288", self.source)
        self.assertIn('"-thread_queue_size", "1024"', self.source)
        self.assertIn('"-thread_queue_size", "256"', self.source)
        self.assertIn('"-probesize", "1000000"', self.source)
        self.assertIn('"-analyzeduration", "1000000"', self.source)
        self.assertNotIn('"-use_wallclock_as_timestamps", "1"', self.source)
        self.assertIn("overrun_nonfatal=1", self.source)
        self.assertIn("aresample=48000:async=1:first_pts=0", self.source)
        self.assertIn("asetpts=N/SR/TB", self.source)
        self.assertNotIn("aresample=48000:async=250", self.source)
        self.assertNotIn("mkfifo", self.source)
        self.assertNotIn("FIFO_FILE", self.source)
        self.assertIn('"-max_muxing_queue_size", "256"', self.source)
        self.assertIn('"-threads", "1"', self.source)
        self.assertIn('"-vn", "-sn", "-dn"', self.source)
        self.assertIn("pan=stereo|c0=c0|c1=c0", self.source)

    def test_subtitle_av_delay_uses_ram_transport_without_timeshift(self):
        self.assertIn('SUBTITLE_AV_DELAY_DEFAULT = "5.00"', self.source)
        # Gemini needs ~2.7-4 s to produce finished text, so the viewer
        # delay must be able to exceed that; fine 0.1 s steps are kept
        # only below 2 s where lip-sync tuning is delicate.
        self.assertIn('for tenths in range(6, 21)', self.source)
        self.assertIn('for quarters in range(9, 27)', self.source)
        start = self.source.split("def _start_pipeline(self, ref):", 1)[1].split("def _local_output", 1)[0]
        self.assertNotIn("_prepare_native_timeshift", start)
        self.assertNotIn("_activate_native_timeshift_sync", start)
        self.assertIn('self._stop_conflicting_timeshift("translated audio playback")', start)
        self.assertIn('LOCAL_URL = "http://127.0.0.1:%d/e2dub.ts" % UDP_PORT', self.source)

    def test_audio_and_positive_subtitle_sync_use_bounded_ram_relay(self):
        self.assertIn('RELAY = os.path.join(PLUGIN_DIR, "e2dub_relay.py")', self.source)
        self.assertIn('class AudioEngine(EngineProcesses):', self.source)
        self.assertIn('context["relay"]', self.source)
        self.assertIn('self.relay_process = r["spawn"]', self.source)
        self.assertIn('class SubtitleEngine(EngineProcesses):', self.source)
        subtitle = self.source.split('class SubtitleEngine(EngineProcesses):', 1)[1]
        self.assertIn('self.relay_process = r["spawn"]', subtitle)
        self.assertIn('self.playback_process = r["spawn"]', subtitle)
        self.assertIn('self.http_process = r["spawn"]', subtitle)
        self.assertIn("Subtitle Gemini capture uses pre-delay live TS tap", subtitle)
        self.assertIn("playback=1.000x", subtitle)

    def test_audio_playback_uses_dvb_ts_with_native_dreamos_buffering(self):
        self.assertNotIn("eServiceReference(4097", self.source)
        self.assertIn("local_ref = eServiceReference(LOCAL_DVB_REFERENCE)", self.source)
        self.assertIn('local_ref.type = getattr(eServiceReference, "idDVB", 1)', self.source)
        self.assertIn("local_ref.setPath(LOCAL_URL)", self.source)
        self.assertIn('LOCAL_DVB_REFERENCE = "1:0:1:1:1:1:0:0:0:0:"', self.source)
        self.assertIn("LOCAL_STREAM_BUFFER_DURATION_MS = 1500", self.source)
        self.assertIn("streamed.setBufferDuration(", self.source)
        self.assertIn("streamed.getBufferCharge()", self.source)
        self.assertIn("fixed RAM relay is the only synchronization authority", self.source)

    def test_subtitle_and_audio_transport_buffer_policies_are_independent(self):
        self.assertIn("def _stream_buffer_duration_ms(self):", self.source)
        self.assertIn("_uses_delayed_subtitle_transport", self.source)
        self.assertIn("_subtitle_relay_delay", self.source)
        source_dir = os.path.join(ROOT, "src", "E2Dub")
        with open(os.path.join(source_dir, "e2dub_audio_engine.py"), "r", encoding="utf-8") as handle:
            audio_engine = handle.read()
        with open(os.path.join(source_dir, "e2dub_subtitle_engine.py"), "r", encoding="utf-8") as handle:
            subtitle_engine = handle.read()
        self.assertNotIn('http_args.append("paced")', audio_engine)
        self.assertNotIn('http_args.append("paced")', subtitle_engine)
        self.assertIn("LOCAL_STREAM_BUFFER_DURATION_MS = 1500", self.source)
        self.assertIn("SUBTITLE_STREAM_BUFFER_DURATION_MS = 750", self.source)
        self.assertIn('SUBTITLE_AV_DELAY_DEFAULT = "5.00"', self.source)
        self.assertIn("return max(0.0, self.subtitle_fixed_delay() - native)", self.source)

    def test_health_logging_is_proc_based_and_cleanup_does_not_block_gui(self):
        self.assertIn("def read_process_metrics(processes):", self.source)
        self.assertIn('"/proc/%d/stat" % pid', self.source)
        self.assertIn('"Health: pipeline_cpu=', self.source)
        self.assertIn("media_clock=%.1f%%", self.source)
        self.assertIn('"Stopped cleanly (reason=%s)"', self.source)
        cleanup = self.source.split("def _cleanup_processes(self):", 1)[1]
        cleanup = cleanup.split("def _error", 1)[0]
        self.assertNotIn("time.sleep", cleanup)
        self.assertNotIn("deadline =", cleanup)

    def test_log_and_failed_connection_resources_are_bounded(self):
        self.assertIn("LOG_MAX_BYTES = 1024 * 1024", self.source)
        self.assertIn("def _enforce_log_limit(self):", self.source)
        self.assertIn("os.ftruncate(descriptor, 0)", self.source)
        self.assertEqual(self.source.count('"-loglevel", "fatal"'), 3)
        # Playback log level is no longer a literal: it defaults to "fatal" and
        # only rises for a single diagnostic session when the tmpfs marker file
        # exists, so routine playback still cannot flood the capped log.
        self.assertIn("def ffmpeg_diagnostic_loglevel():", self.source)
        self.assertIn('FFMPEG_DEBUG_MARKER = "/tmp/e2dub-ffmpeg-debug"',
                      self.source)
        self.assertIn('return "fatal"', self.source)
        self.assertNotIn('"-loglevel", "warning"', self.source)
        # Ordinary Gemini outages now recover inside the active engine.  The
        # legacy path that tore down the delayed A/V timeline must stay gone.
        self.assertNotIn("def _restore_live_channel_for_connection_loss", self.source)
        self.assertIn("def _monitor_gemini_connection(self):", self.source)
        self.assertIn("def _enter_audio_fallback", self.source)
        self.assertIn("def _poll_connection_probe(self):", self.source)
        self.assertIn("def _monitor_http_client(self):", self.source)

    def test_receiver_shutdown_has_immediate_lifecycle_cleanup(self):
        self.assertIn("def lifecycle(reason, **kwargs):", self.source)
        self.assertIn('"WHERE_SESSIONSTART", "WHERE_AUTOSTART"', self.source)
        shutdown = self.source.split("def shutdown_now(self,", 1)[1]
        shutdown = shutdown.split("def _cleanup_processes", 1)[0]
        self.assertIn("self._kill_processes_now()", shutdown)
        self.assertIn("signal.SIGKILL", shutdown)
        self.assertNotIn("time.sleep", shutdown)
        self.assertNotIn("self.session.nav.playService", shutdown)
        self.assertNotIn("self._notify", shutdown)

    def test_original_audio_stable_mix_and_channel_name_are_present(self):
        self.assertIn("asplit=2[original_base][original_full]", self.source)
        self.assertIn("[original_full]anull[fallback]", self.source)
        self.assertIn("title=E2Dub Translation", self.source)
        self.assertIn("title=Original Audio", self.source)
        self.assertIn("def _select_local_audio_track", self.source)
        self.assertIn("video timeline unchanged", self.source)

    def test_original_volume_is_main_screen_control_and_never_restarts_video(self):
        self.assertIn('<widget name="volume_bar"', self.source)
        self.assertIn('<widget name="volume_value"', self.source)
        self.assertIn("MultiPixmap()", self.source)
        self.assertIn("setPixmapNum(int((value + 4) / 5))", self.source)
        self.assertIn('"left": self._left', self.source)
        self.assertIn('"right": self._right', self.source)
        # Left/right are dispatched through a single row table, so the volume
        # row must name both handlers there rather than in an if-chain.
        volume_row = self.source.split("MENU_ROW_ORIGINAL_VOLUME: (", 1)[1]
        volume_row = volume_row.split("),", 1)[0]
        self.assertIn("self._volume_down", volume_row)
        self.assertIn("self._volume_up", volume_row)
        self.assertIn('Label("Original Volume")', self.source)
        self.assertIn(
            '"Audio mode only"',
            self.source,
        )
        setter = self.source.split("def set_original_volume(self, value):", 1)[1]
        setter = setter.split("def _active_helper_state_file", 1)[0]
        self.assertNotIn("volume_apply_timer.start", setter)
        self.assertNotIn("playService", setter)
        self.assertIn("next audio start", setter)
        self.assertNotIn("class E2DubSettings", self.source)

    def test_positive_subtitle_sync_does_not_enter_native_timeshift(self):
        start = self.source.split("def _start_pipeline(self, ref):", 1)[1]
        start = start.split("def _local_output(self):", 1)[0]
        play = self.source.split("def _play_local(self):", 1)[1]
        play = play.split("def _read_helper_state(self):", 1)[0]
        self.assertNotIn("_prepare_native_timeshift", start)
        self.assertNotIn("_prepare_native_timeshift", play)
        self.assertNotIn("_activate_native_timeshift_sync", play)
        self.assertIn("_uses_delayed_subtitle_transport", self.source)
        self.assertIn("_subtitle_relay_delay", self.source)
        self.assertIn('self._stop_conflicting_timeshift("subtitle A/V delay")', start)
        self.assertNotIn("time.sleep", self.source)

    def test_main_screen_contains_project_identity(self):
        self.assertIn('Label("t.me/Routekernel1")', self.source)
        self.assertIn('Label(VERSION)', self.source)
        self.assertNotIn("Gemini Live Translation\" % VERSION", self.source)

    def test_start_closes_plugin_browser_to_tv(self):
        self.assertIn("def _close_to_tv(self):", self.source)
        self.assertIn('(\"PluginBrowser\", \"Menu\", \"MainMenu\")', self.source)
        self.assertIn("self._close_to_tv()", self.source)
        self.assertIn("dialog.close()", self.source)
        self.assertNotIn("stack.pop()", self.source)
        body = self.source.split("def _close_parent_menu(self):", 1)[1]
        body = body.split("def _emergency_recover", 1)[0]
        self.assertNotIn("deleteDialog", body)

    def test_original_service_is_published_for_package_lifecycle(self):
        self.assertIn('ORIGINAL_REF_FILE = "/tmp/e2dub-original-ref"', self.source)
        self.assertIn("os.rename(temporary, ORIGINAL_REF_FILE)", self.source)

    def test_connecting_does_not_hide_channel_changes(self):
        body = self.source.split("def _detect_channel_change(self):", 1)[1]
        body = body.split("def _restart_after_channel_change", 1)[0]
        self.assertNotIn("or self.switching", body)

    def test_channel_change_refreshes_pid_and_retries_transient_streamproxy(self):
        self.assertIn("self.original_audio_pid = None", self.source)
        self.assertIn("self.restart_timer.start(2500, True)", self.source)
        self.assertIn("MAX_PIPELINE_RETRIES = 3", self.source)
        self.assertIn("Transient startup failure; retry", self.source)
        self.assertIn('"-channel_layout", "mono"', self.source)
        self.assertIn("self.switch_timer.stop()", self.source)
        self.assertIn("continuing with delayed original audio", self.source)

    def test_retry_status_is_truthful(self):
        self.assertNotIn("Gemini is busy - retrying", self.source)
        self.assertIn('detail = helper_state.get("detail")', self.source)
        self.assertIn('return "Check Internet Connection."', self.source)
        self.assertNotIn('"Gemini retry: %s"', self.source)

    def test_card_channel_failure_keeps_channel_monitor_armed(self):
        self.assertIn("self.enabled = True", self.source)
        self.assertIn("def _schedule_background_recovery", self.source)
        self.assertIn("self.poll_timer.start(2000, False)", self.source)
        self.assertIn("self.restart_timer.start(10000, True)", self.source)
        failed = self.source.split("def _pipeline_failed(self, message):", 1)[1]
        failed = failed.split("def _schedule_background_recovery", 1)[0]
        self.assertNotIn("self.stop(show_message=True)", failed)

    def test_python2_ui_text_is_normalized_at_every_dynamic_boundary(self):
        self.assertIn("def native_ui_text(value):", self.source)
        self.assertIn("text = native_ui_text(text)", self.source)
        self.assertIn("Label(native_ui_text(self.controller.status))", self.source)
        self.assertIn("setText(native_ui_text(text))", self.source)
        self.assertIn("if self.controller.enabled:", self.source)

    def test_internal_retries_do_not_rearm_user_start_notifications(self):
        body = self.source.split("def _start_pipeline(self, ref):", 1)[1]
        body = body.split("def _local_output", 1)[0]
        self.assertNotIn("self._start_notice_pending = True", body)

    def test_startup_uses_one_wait_message_for_both_output_modes(self):
        self.assertIn(
            '"Preparing translation..."',
            self.source,
        )
        self.assertIn("self._show_startup_wait()", self.source)
        self.assertIn("self._close_startup_wait()", self.source)
        self.assertIn("timeout=30", self.source)
        self.assertNotIn('self._notify("e2dub is starting")', self.source)
        self.assertNotIn('self._notify("Please wait for translation"', self.source)
        self.assertNotIn('self._notify("e2dub translation is ready")', self.source)
        self.assertNotIn('self._notify("e2dub subtitles are ready")', self.source)
        self.assertNotIn('self._notify("e2dub is stopped")', self.source)

    def test_no_signal_and_pcm_gates_precede_gemini_translation(self):
        self.assertIn('set_state("waiting_input")', self.source)
        self.assertIn("INPUT_READY.wait(0.25)", self.source)
        self.assertIn("pcm_has_meaningful_signal(raw)", self.source)
        self.assertIn("INPUT_SIGNAL_CONFIRM_FRAMES", self.source)
        self.assertIn("SOURCE_AUDIO_START_TIMEOUT_SECONDS", self.source)
        self.assertIn("_monitor_source_audio", self.source)
