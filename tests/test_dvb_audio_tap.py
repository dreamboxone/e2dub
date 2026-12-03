# -*- coding: utf-8 -*-
import importlib.util
import os
import struct
import unittest

ROOT = os.path.dirname(os.path.dirname(__file__))
PATH = os.path.join(ROOT, "src", "E2Dub", "e2dub_dvb_audio_tap.py")

spec = importlib.util.spec_from_file_location("e2dub_dvb_audio_tap_test", PATH)
tap = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tap)


class DvbAudioTapTests(unittest.TestCase):
    def test_pes_filter_layout_matches_linux_uapi(self):
        payload = tap._pes_params(0x123, tap.DMX_OUT_TSDEMUX_TAP)
        self.assertEqual(len(payload), 20)
        pid, input_type, output_type, pes_type, flags = struct.unpack("=H2xIIII", payload)
        self.assertEqual(pid, 0x123)
        self.assertEqual(input_type, 0)
        self.assertEqual(output_type, 3)
        self.assertEqual(pes_type, 20)
        self.assertEqual(flags, 4)
        self.assertEqual(tap.DMX_SET_PES_FILTER, 0x40146F2C)

    def _packet(self, pid):
        packet = bytearray(188)
        packet[0] = 0x47
        packet[1] = (pid >> 8) & 0x1F
        packet[2] = pid & 0xFF
        packet[3] = 0x10
        return bytes(packet)

    def test_mini_ts_pid_probe_recognizes_pat_pmt_and_audio(self):
        data = self._packet(0) + self._packet(0x100) + self._packet(0x123)
        self.assertEqual(tap._packet_pids(data), set([0, 0x100, 0x123]))
        self.assertTrue(tap._looks_like_ts(data, 0x123))
        self.assertTrue(tap._looks_like_ts(data, 0x100))
        self.assertFalse(tap._looks_like_ts(data, 0x124))

    def test_passive_bundle_filters_pat_pmt_and_audio(self):
        with open(PATH, "r", encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn('(0, int(pmt_pid), int(audio_pid))', source)
        self.assertIn('--pmt-pid', source)
        self.assertIn('PAT=0x0 PMT=0x%X AUDIO=0x%X', source)


    def test_service_ts_uses_ordered_dvr_pid_bundle_for_audio_mode(self):
        old_candidates = tap._candidate_demuxes
        old_open = tap._open_dvr_pids
        calls = []
        try:
            tap._candidate_demuxes = lambda explicit=None: ["/dev/dvb/adapter0/demux0"]
            def fake_open(pids, path, label):
                calls.append((list(pids), path, label))
                return ({0: 10}, 11, [self._packet(0)], "ts-tap-service:/dev/dvb/adapter0/dvr0")
            tap._open_dvr_pids = fake_open
            filters, read_fd, path, first, mode = tap.open_service_ts(
                0x123, 0x100, 0x200, 0x200
            )
        finally:
            tap._candidate_demuxes = old_candidates
            tap._open_dvr_pids = old_open
        self.assertEqual(path, "/dev/dvb/adapter0/demux0")
        self.assertEqual(read_fd, 11)
        self.assertTrue(first)
        self.assertEqual(calls[0][0], [0, 0x100, 0x200, 0x123])
        self.assertEqual(calls[0][2], "ts-tap-service")

    def test_service_ts_source_has_no_streamproxy_dependency(self):
        with open(PATH, "r", encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn("def open_service_ts", source)
        self.assertIn("DMX_OUT_TS_TAP", source)
        self.assertIn("packet order is preserved", source)
        self.assertNotIn("127.0.0.1:8001", source)

    def test_passive_tap_has_no_streamproxy_or_playback_api(self):
        with open(PATH, "r", encoding="utf-8") as handle:
            source = handle.read()
        self.assertNotIn("127.0.0.1:8001", source)
        self.assertNotIn("playService", source)
        self.assertNotIn("_infobar_timeshift", source)
        self.assertIn("DMX_OUT_TSDEMUX_TAP", source)
        self.assertIn("DMX_OUT_TS_TAP", source)


if __name__ == "__main__":
    unittest.main()
