# -*- coding: utf-8 -*-
import math
import json
import os
import tempfile
from unittest.mock import patch
import unittest
from test_engine_redesign import load_file


class AdaptiveAudioTests(unittest.TestCase):
    def setUp(self):
        self.h = load_file('e2dub_audio_helper.py', 'adaptive_fixture')
        self.now = 100.0
        self.h.steady_time = lambda: self.now
        self.buffer = self.h.AudioBuffer()
        self.player = self.h.AdaptivePlayout(self.buffer)

    def pcm(self, seconds, frequency=223.0, level=12000):
        return self.player._bytes([int(level * math.sin(2 * math.pi * frequency * i / 24000))
                                   for i in range(int(seconds * 24000))])

    def drain(self):
        chunks = []
        while self.buffer.size():
            data, present = self.player.read(self.now)
            self.now += .02
            if present:
                chunks.append(data)
        return b''.join(chunks)

    def test_no_pressure_is_sample_identical(self):
        source = self.pcm(.5)
        self.buffer.append(source)
        self.assertEqual(self.drain(), source)
        self.assertEqual(self.player.metrics()['time_saved_ms'], 0)

    def test_intentional_av_reserve_is_not_compressed_or_trimmed(self):
        self.player.reserve_seconds = 3.5
        source = self.pcm(1.5) + b'\0' * 48000 + self.pcm(1.5)
        self.buffer.append(source)
        self.player.pressure = 4.0
        self.assertEqual(self.drain(), source)
        self.assertEqual(self.player.trimmed_samples, 0)
        self.assertEqual(self.player.compressed_samples, 0)

    def test_sync_reserve_still_allows_excess_backlog_to_be_compressed(self):
        self.player.reserve_seconds = 1.0
        self.buffer.append(self.pcm(5.0))
        self.player.pressure = 4.0
        self.drain()
        self.assertGreater(self.player.compressed_samples, 0)

    def test_large_scheduled_wait_fits_without_startup_sample_loss(self):
        buffer = self.h.AudioBuffer(maximum=18 * 48000)
        source = b'\x34\x12' * (12 * 24000)
        buffer.append(source)
        self.assertEqual(buffer.dropped_size(), 0)
        self.assertEqual(buffer.take(len(source)), source)

    def test_compression_shortens_duration_without_changing_pitch(self):
        source = self.pcm(5.0)
        self.buffer.append(source)
        self.player.speed = 1.1
        self.player.pressure = 3.0
        output = self.drain()
        self.assertLess(len(output), len(source) * .96)
        samples = self.player._samples(output)[2400:-2400]
        crossings = sum(1 for a, b in zip(samples, samples[1:]) if a <= 0 < b)
        frequency = crossings * 24000.0 / len(samples)
        self.assertAlmostEqual(frequency, 223.0, delta=2.0)
        self.assertLessEqual(max(abs(x) for x in samples), 12000)
        self.assertEqual(self.buffer.dropped_size(), 0)

    def test_short_pause_keeps_all_samples(self):
        source = b'\0' * (480 * 2 * 8) + self.pcm(.2)
        self.buffer.append(source)
        self.assertEqual(self.drain(), source)
        self.assertEqual(self.player.trimmed_samples, 0)

    def test_long_received_pause_is_trimmed_only_under_pressure(self):
        self.buffer.append(b'\0' * 48000 + self.pcm(1.5))
        self.player.pressure = 2.0
        frames = [self.player.read(100 + i * .02)[0] for i in range(10)]
        self.assertEqual(frames[:9], [b'\0' * 960] * 9)
        self.assertGreater(self.player.trimmed_samples, 0)
        self.assertEqual(self.buffer.dropped_size(), 0)

    def test_low_level_consonants_are_not_trimmed(self):
        self.buffer.append(self.pcm(2, level=120))
        self.player.pressure = 2.0
        self.drain()
        self.assertEqual(self.player.trimmed_samples, 0)

    def test_missing_network_audio_is_not_counted_as_removed_silence(self):
        self.player.pressure = 3.0
        for i in range(200):
            data, present = self.player.read(100 + i * .02)
            self.assertFalse(present)
            self.assertEqual(data, b'\0' * 960)
        self.assertEqual(self.player.trimmed_samples, 0)
        self.assertEqual(self.player.compressed_samples, 0)

    def test_jitter_grows_only_once_per_gap_and_is_bounded(self):
        self.buffer.append(self.pcm(.5))
        self.drain()
        before = self.player.jitter
        self.player.read(self.now)
        after = self.player.jitter
        self.assertGreater(after, before)
        for i in range(100):
            self.player.read(self.now + i * .02)
        self.assertEqual(self.player.jitter, after)
        self.assertLessEqual(after, .48)
        self.assertEqual(self.player.underruns, 1)

    def test_sustained_eight_percent_expansion_does_not_overflow(self):
        packet = self.pcm(.108)
        peaks = []
        for tick in range(6000):  # two minutes, 8% more translation than wall time
            self.now = 100 + tick * .02
            if tick % 5 == 0:
                self.buffer.append(packet)
            self.player.read(self.now)
            if tick % 1500 == 1499:
                peaks.append(self.buffer.size() / 48000.)
            self.assertLessEqual(self.player.speed, 1.120001)
        self.assertEqual(self.buffer.dropped_size(), 0)
        self.assertLess(peaks[-1], 2.5)
        self.assertLess(abs(peaks[-1] - peaks[-2]), .2)

    def test_sustained_expansion_preserves_video_reserve(self):
        self.player.reserve_seconds = 3.5
        self.buffer.append(self.pcm(3.5))
        packet = self.pcm(.108)
        for tick in range(6000):
            self.now = 100 + tick * .02
            if tick % 5 == 0:
                self.buffer.append(packet)
            self.player.read(self.now)
        self.assertEqual(self.buffer.dropped_size(), 0)
        self.assertGreater(self.buffer.size() / 48000., 5.0)
        self.assertLess(self.buffer.size() / 48000., 5.9)

    def test_reset_discards_overlap_from_previous_session(self):
        self.buffer.append(self.pcm(2))
        self.player.speed = 1.1
        self.player.read(self.now)
        self.assertIsNotNone(self.player._tail)
        self.buffer.clear()
        self.player.reset()
        self.buffer.append(b'\0' * 24000)
        self.assertEqual(self.drain(), b'\0' * 24000)

    def test_half_second_scheduler_pause_does_not_shorten_pcm_clock(self):
        helper = self.h
        clock = [100.0]
        helper.steady_time = lambda: clock[0]
        class Stop:
            paused = False
            def is_set(self):
                return clock[0] >= 101.04
            def wait(self, duration):
                clock[0] += duration
                if clock[0] >= 100.1 and not self.paused:
                    self.paused = True
                    clock[0] += .5
        class Socket:
            frames = []
            def setblocking(self, flag):
                pass
            def sendto(self, data, destination):
                self.frames.append((clock[0], data))
            def close(self):
                pass
        sink = Socket()
        helper.STOP = Stop()
        helper.PLAYBACK_DELAY_SECONDS = .5
        helper.AUDIO_SYNC_CORRECTION_SECONDS = 0
        helper.SOURCE_CAPTURE_ANCHOR[0] = 99.5
        helper.FIRST_TRANSLATED_SOURCE_ANCHOR[0] = 99.5
        helper.FIRST_TRANSLATED_AT[0] = 100.
        helper.TRANSLATED_OUTPUT_STARTED.set()
        with tempfile.TemporaryDirectory() as directory:
            helper.STATE_FILE = os.path.join(directory, 'state')
            with patch.object(helper.socket, 'socket', return_value=sink):
                with patch.object(helper.AdaptivePlayout, 'read', return_value=(b'\x12\x34' * 480, True)):
                    helper.pcm_writer()
        self.assertGreaterEqual(len(sink.frames), 50)
        self.assertLessEqual(len(sink.frames), 53)
        self.assertTrue(all(len(data) == 960 for _, data in sink.frames))
        self.assertGreaterEqual(helper.PLAYOUT_METRICS[0]['clock_late_max_ms'], 490)


class StartupDelayTests(unittest.TestCase):
    def setUp(self):
        self.relay = load_file('e2dub_relay.py', 'adaptive_delay_fixture')

    def test_late_audio_selects_one_shared_delay_then_freezes(self):
        delay = self.relay.StartupDelay(4.0, 100.0)
        self.assertIsNone(delay.update(104, {}))
        self.assertAlmostEqual(delay.update(105, dict(
            source_capture_anchor=100.1, audio_arrived_monotonic=104.7)), 10.7)
        self.assertAlmostEqual(delay.update(200, {}), 10.7)

    def test_real_helper_state_carries_startup_timing_to_relay(self):
        helper = load_file('e2dub_audio_helper.py', 'startup_state_fixture')
        with tempfile.TemporaryDirectory() as directory:
            helper.STATE_FILE = os.path.join(directory, 'state')
            helper.set_state('audio_buffering', source_capture_anchor=100.2,
                             audio_arrived_monotonic=104.7)
            with open(helper.STATE_FILE) as handle:
                state = json.load(handle)
            self.assertAlmostEqual(self.relay.StartupDelay(4, 100).update(105, state), 10.7)

    def test_stale_state_cannot_choose_delay_and_wait_is_bounded(self):
        delay = self.relay.StartupDelay(4.0, 100.0)
        self.assertIsNone(delay.update(104, dict(
            source_capture_anchor=90.0, audio_arrived_monotonic=103.0)))
        self.assertIsNone(delay.update(108, {}))
        self.assertIsNone(delay.update(111, {}))
        self.assertEqual(delay.update(112, {}), 12.0)

    def test_delay_shift_preserves_every_transport_packet(self):
        buffer = self.relay.DelayBuffer(4)
        buffer.append(100, b'first')
        buffer.append(101, b'second')
        self.assertEqual(buffer.pop_due(104 - (6 - 4)), [])
        self.assertEqual(buffer.pop_due(106 - (6 - 4)), [b'first'])
        self.assertEqual(buffer.pop_due(107 - (6 - 4)), [b'second'])


if __name__ == '__main__':
    unittest.main()
