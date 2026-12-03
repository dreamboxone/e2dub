# E2Dub - live AI dubbing and subtitle translation for Enigma2.
"""Reconnects must resume Gemini without replaying stale television audio."""
import importlib.util
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(__file__))
HELPER = os.path.join(ROOT, "src", "E2Dub", "e2dub_subtitle_helper.py")


def load_helper():
    spec = importlib.util.spec_from_file_location("subhelper_reconnect", HELPER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


helper = load_helper()


class ReconnectPolicyTests(unittest.TestCase):
    def test_setup_requests_and_accepts_session_resumption(self):
        cold = helper.setup_message("official")["setup"]
        resumed = helper.setup_message(
            "official", session_handle="server-token"
        )["setup"]
        self.assertEqual(cold["sessionResumption"], {"handle": None})
        self.assertEqual(resumed["sessionResumption"],
                         {"handle": "server-token"})

    def test_transport_loss_reconnects_quickly(self):
        self.assertTrue(helper.should_fast_reconnect(IOError("connection lost")))
        self.assertTrue(helper.should_fast_reconnect(helper.GoAwayError("move")))
        self.assertFalse(helper.should_fast_reconnect(
            helper.WebSocketUpgradeError(403, "forbidden")
        ))

    def test_goaway_uses_the_advertised_window(self):
        self.assertEqual(helper.goaway_reconnect_delay("50s"), 42.0)
        self.assertEqual(helper.goaway_reconnect_delay("5s"), 0.0)
        self.assertEqual(helper.goaway_reconnect_delay("unknown"), 0.0)

    def test_disconnected_audio_is_dropped_instead_of_replayed(self):
        source = open(HELPER, "r", encoding="utf-8").read()
        reader = source.split("def stdin_reader():", 1)[1]
        reader = reader.split("def setup_message", 1)[0]
        self.assertIn("INPUT_DISCONNECTED_DROPS[0] += 1", reader)
        self.assertNotIn("RECONNECT_BACKLOG", source)
        self.assertNotIn("from_backlog", source)
        self.assertNotIn("reconnect_replayed", source)

    def test_reconnect_preserves_overlay_epoch_and_uses_unique_cue_ids(self):
        source = open(HELPER, "r", encoding="utf-8").read()
        connect = source.split("def connect_and_stream", 1)[1]
        connect = connect.split("def stop_handler", 1)[0]
        self.assertIn("if attempt <= 1:", connect)
        self.assertIn('set_subtitle("", 0)', connect)
        self.assertIn('"subtitle_cue_id": attempt * 100000 + 1', connect)

    def test_main_passes_the_server_handle_on_fast_reconnect(self):
        source = open(HELPER, "r", encoding="utf-8").read()
        self.assertIn("resume = bool(fast_reconnect and SESSION_HANDLE[0])",
                      source)
        self.assertIn("session_handle=SESSION_HANDLE[0] if resume else None",
                      source)


if __name__ == "__main__":
    unittest.main()
