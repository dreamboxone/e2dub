# -*- coding: utf-8 -*-
"""Regressions for TV reading time, complete captions and bursty PCM."""
import json
import errno
import os
import tempfile
import threading
import unittest
from unittest.mock import patch

from test_engine_redesign import load_file
from test_plugin_smoke import load_plugin, FakeSession


class CaptionContinuityTests(unittest.TestCase):
    def setUp(self):
        self.plugin = load_plugin()
        self.plugin.config.plugins.e2dub.outputMode.value = 'subtitles'
        self.plugin.config.plugins.e2dub.subtitle.syncCorrection.value = '0.00'
        self.session = FakeSession()
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.plugin.SUBTITLE_STATE_FILE = os.path.join(self.directory.name, 'events')
        self.now = 100.0
        self.plugin.steady_time = lambda: self.now
        self.overlay = self.plugin.E2DubSubtitleOverlay(self.session)

    def publish(self, events, epoch='test'):
        with open(self.plugin.SUBTITLE_STATE_FILE, 'w') as handle:
            json.dump({'epoch': epoch, 'events': events}, handle)
        self.overlay._refresh()

    def event(self, number, text, available=100.0, revision=1):
        return dict(turn_id=number, revision=revision, text=text,
                    available_monotonic=available, final=True)

    def test_two_lines_keep_reading_time_under_arrival_pressure(self):
        text = 'این جمله برای خواندن به زمان کافی نیاز دارد\nبیننده باید بتواند هر دو خط را بخواند.'
        events = [self.event(1, text)]
        self.publish(events)
        for tick in range(1, 41):
            self.now = 100 + tick / 10.0
            if tick <= 6:
                events.append(self.event(tick + 1, 'خبر بعدی', self.now))
            self.publish(events)
            self.assertEqual(self.overlay.displayed_text(), text)
            self.assertTrue(self.overlay['subtitle_line2'].visible)
        self.now = 106.1
        self.publish(events)
        self.assertEqual(self.overlay.displayed_text(), 'خبر بعدی')

    def test_long_last_caption_survives_three_seconds_and_expires(self):
        text = 'خواندن این جمله زمان لازم دارد و نباید زود حذف شود.\nبیننده هنوز در حال خواندن خط دوم است.'
        self.publish([self.event(1, text)])
        self.now = 103.1
        self.overlay._refresh()
        self.assertTrue(self.overlay['subtitle'].visible)
        os.unlink(self.plugin.SUBTITLE_STATE_FILE)
        self.now = 106.2
        self.overlay._refresh()
        self.assertFalse(self.overlay['subtitle'].visible)
        self.assertFalse(self.overlay['subtitle_line2'].visible)

    def test_new_epoch_without_text_hides_both_old_lines(self):
        self.publish([self.event(1, 'خط اول\nخط دوم')])
        self.publish([], epoch='next-session')
        self.assertEqual(self.overlay.displayed_text(), '')
        self.assertFalse(self.overlay['subtitle_line2'].visible)

    def test_full_queue_keeps_all_six_captions_in_order(self):
        events = [self.event(i, 'جمله %d' % i) for i in range(1, 7)]
        self.publish(events)
        shown = [self.overlay.displayed_text()]
        for i in range(1, 6):
            self.now = 100.0 + 2.1 * i
            self.overlay._refresh()
            shown.append(self.overlay.displayed_text())
        self.assertEqual(shown[:3], [
            'جمله 1\nجمله 2', 'جمله 3\nجمله 4', 'جمله 5\nجمله 6'
        ])

    def test_older_revision_cannot_reappear_after_next_caption(self):
        self.publish([self.event(1, 'اول')])
        self.now = 102.1
        self.publish([self.event(2, 'دوم', self.now)])
        self.now = 104.3
        self.publish([self.event(1, 'اول ویرایش شده', self.now, 2)])
        self.assertEqual(self.overlay.displayed_text(), 'دوم')

    def test_clear_removes_both_lines_background_and_pending(self):
        self.publish([self.event(1, 'اول\nدوم'), self.event(2, 'بعدی')])
        controller = self.plugin.get_controller(self.session)
        controller.subtitle_dialog = self.overlay
        controller._clear_stale_subtitle()
        self.assertEqual(self.overlay.displayed_text(), '')
        self.assertFalse(self.overlay['subtitle_line2'].visible)
        self.assertFalse(self.overlay['subtitle_background'].visible)
        self.assertEqual(self.overlay._pending_turns, {})


class CompleteTranslationTests(unittest.TestCase):
    def test_short_text_without_turn_complete_eventually_becomes_visible(self):
        helper = load_file('e2dub_subtitle_helper.py', 'idle_captions')
        now = [100.0]
        helper.steady_time = lambda: now[0]
        published = []
        helper.set_subtitle = lambda text, *a, **k: published.append((text, k['final']))
        flow = {}
        helper.publish_subtitle_chunk(flow, 'بله')
        now[0] = 101.9
        helper.flush_subtitle_cues(flow)
        self.assertFalse(any(final for _, final in published))
        now[0] = 102.1
        helper.flush_subtitle_cues(flow)
        self.assertEqual([text for text, final in published if final], ['بله'])
        now[0] = 103.0
        helper.flush_subtitle_cues(flow)
        self.assertEqual(sum(final for _, final in published), 1)
        helper.publish_subtitle_chunk(flow, 'بله متوجه شدم')
        now[0] = 105.1
        helper.flush_subtitle_cues(flow)
        self.assertEqual([text for text, final in published if final], ['بله', 'متوجه شدم'])

    def test_turn_complete_keeps_every_sentence_in_one_server_message(self):
        helper = load_file('e2dub_subtitle_helper.py', 'complete_captions')
        published = []
        helper.set_subtitle = lambda text, *a, **k: published.append((text, k))
        messages = [{'serverContent': {
            'outputTranscription': {'text': 'جمله اول. جمله دوم. جمله سوم. پایان'},
            'turnComplete': True}}]

        class Server:
            def recv_message(self):
                if not messages:
                    raise IOError('end of fixture')
                return 1, json.dumps(messages.pop(0)).encode()

        helper.receiver(Server(), threading.Event(), threading.Event(), [], {}, {})
        self.assertEqual([text for text, meta in published if meta['final']],
                         ['جمله اول.', 'جمله دوم.', 'جمله سوم.', 'پایان'])
        self.assertEqual([meta['turn_id'] for _, meta in published], [1, 2, 3, 4])

    def test_long_turn_is_fully_drained_without_clipped_tail(self):
        helper = load_file('e2dub_subtitle_helper.py', 'long_captions')
        published = []
        helper.set_subtitle = lambda text, *a, **k: published.append(text)
        text = ' '.join(['این یک جمله بسیار بلند است'] * 15)
        flow = {'subtitle_current': text}
        helper.finish_subtitle_turn(flow)
        self.assertEqual(''.join(''.join(published).split()), ''.join(text.split()))
        self.assertTrue(all(len(c.split('\n')) <= 2 for c in published))

    def test_interruption_cannot_overwrite_a_committed_cue_id(self):
        helper = load_file('e2dub_subtitle_helper.py', 'interrupt_captions')
        published = []
        helper.set_subtitle = lambda text, *a, **k: published.append((text, k['turn_id']))
        flow = {}
        helper.publish_subtitle_chunk(flow, 'اول. دوم. سوم.')
        helper.finish_subtitle_turn(flow)
        helper.publish_subtitle_chunk(flow, 'بخش ناتمام')
        helper.finish_subtitle_turn(flow, interrupted=True)
        helper.publish_subtitle_chunk(flow, 'بعد از وقفه.')
        self.assertEqual([text for text, _ in published], ['اول.', 'دوم.', 'سوم.', 'بعد از وقفه.'])
        self.assertEqual(len({number for _, number in published}), len(published))


class AudioContinuityTests(unittest.TestCase):
    def setUp(self):
        self.helper = load_file('e2dub_audio_helper.py', 'audio_continuity')
        self.now = 100.0
        self.helper.steady_time = lambda: self.now
        self.buffer = self.helper.AudioBuffer()

    def test_three_second_burst_preserves_every_pcm_sample_in_order(self):
        pcm = b''.join(bytes([i % 250 + 1, i % 250 + 1]) * 480 for i in range(150))
        self.buffer.append(pcm)
        played = b''.join(self.buffer.take_for_playback(960, 100 + i * .02)[0]
                          for i in range(150))
        self.assertEqual(played, pcm)
        self.assertEqual(self.buffer.dropped_size(), 0)

    def test_short_chunk_waits_for_jitter_then_plays_without_loss(self):
        self.buffer.append(b'\x12\x34' * 480)
        self.assertFalse(self.buffer.take_for_playback(960, 100.1)[1])
        frame, present = self.buffer.take_for_playback(960, 100.25)
        self.assertTrue(present)
        self.assertEqual(frame, b'\x12\x34' * 480)

    def test_jitter_gate_bridges_a_late_following_packet(self):
        first = b'\x12\x34' * 2400
        second = b'\x56\x78' * 7200
        self.buffer.append(first)
        self.assertFalse(self.buffer.take_for_playback(960, 100.1)[1])
        self.now = 100.2
        self.buffer.append(second)
        played = []
        for i in range(20):
            frame, present = self.buffer.take_for_playback(960, 100.2 + .02 * i)
            self.assertTrue(present)
            played.append(frame)
        self.assertEqual(b''.join(played), first + second)

    def test_silence_continues_while_waiting_for_translation(self):
        for i in range(20):
            self.assertEqual(self.buffer.take_for_playback(960, 100 + .02 * i),
                             (b'\0' * 960, False))


class LifecycleTests(unittest.TestCase):
    def test_shutdown_does_not_wait_for_sender_lock(self):
        for mode in ('audio', 'subtitle'):
            mod = load_file('e2dub_%s_helper.py' % mode, 'shutdown_' + mode)
            ws = mod.WebSocket('fixture')
            class Socket:
                closed = False
                def shutdown(self, how):
                    pass
                def close(self):
                    self.closed = True
            sock = Socket()
            ws.sock = sock
            ws.write_lock.acquire()
            worker = threading.Thread(target=ws.close)
            worker.daemon = True
            worker.start()
            worker.join(.5)
            try:
                self.assertFalse(worker.is_alive(), mode)
                self.assertTrue(sock.closed, mode)
                self.assertIsNone(ws.sock, mode)
            finally:
                ws.write_lock.release()
                worker.join(.5)

    def test_interrupted_input_read_retries_before_eof(self):
        for mode in ('audio', 'subtitle'):
            mod = load_file('e2dub_%s_helper.py' % mode, 'interrupted_' + mode)
            mod.MATROSKA_PCM_MODE = False
            if mode == 'subtitle':
                mod.STREAM_ACCEPTING_INPUT.set()
            with patch.object(mod.os, 'read', side_effect=[
                    OSError(errno.EINTR, 'fixture'), b'\0' * 3200, b'']) as read:
                with patch.object(mod, 'set_input_state'):
                    mod.stdin_reader()
            self.assertEqual(read.call_count, 3, mode)
            self.assertFalse(mod.INPUT_QUEUE.empty(), mode)

    def test_partially_started_worker_is_still_owned_and_stopped(self):
        plugin = load_plugin()
        plugin.PLATFORM_PROFILE = plugin.UNIVERSAL_OE_ALLIANCE_PROFILE
        controller = plugin.E2DubController(FakeSession())

        class Worker:
            stopped = False
            def poll(self):
                return 0 if self.stopped else None
            def terminate(self):
                self.stopped = True

        worker = Worker()
        controller.audio_engine.capture_process = worker
        controller._remove_state_files = lambda *a, **k: None
        controller._cleanup_processes()
        self.assertTrue(worker.stopped)
        self.assertIsNone(controller.audio_engine.capture_process)

    def test_low_subtitle_delay_uses_local_transport_with_zero_ram_delay(self):
        mod = load_file('e2dub_subtitle_engine.py', 'low_delay_engine')
        engine = mod.SubtitleEngine({'log': lambda _: None})
        with patch.object(engine, '_start_delayed_transport', return_value=True) as start:
            self.assertTrue(engine.start({'is_oe_alliance': False,
                                          'subtitle_fixed_delay': .6,
                                          'subtitle_relay_delay': 0.0}))
            start.assert_called_once()
        plugin = load_plugin()
        plugin.config.plugins.e2dub.outputMode.value = 'subtitles'
        plugin.config.plugins.e2dub.subtitle.avDelay.value = '.60'
        controller = plugin.E2DubController(FakeSession())
        for delay in ('0.60', '0.70', '0.80', '1.20'):
            plugin.config.plugins.e2dub.subtitle.avDelay.value = delay
            self.assertAlmostEqual(controller._subtitle_relay_delay() +
                                   controller._stream_buffer_duration_ms() / 1000., float(delay))


if __name__ == '__main__':
    unittest.main()
