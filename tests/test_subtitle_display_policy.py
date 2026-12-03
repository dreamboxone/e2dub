# E2Dub - live AI dubbing and subtitle translation for Enigma2.
# Copyright (c) 2026 Routekernel. All rights reserved.
"""Display policy for live Persian/Arabic subtitles.

Two viewer-visible faults drove these rules.  The picture alternately slowed
and caught up because the native reservoir was smaller than FFmpeg's interleave
burst, and whole sentences vanished because the pending queue was too shallow
for Gemini's short, closely spaced turns.
"""
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(__file__))
PLUGIN = os.path.join(ROOT, "src", "E2Dub", "plugin.py")


def source():
    with open(PLUGIN, "r", encoding="utf-8") as handle:
        return handle.read()


def constant(name):
    match = re.search(r"^%s = ([0-9.]+)$" % name, source(), re.M)
    assert match, "%s is not a module-level constant" % name
    return float(match.group(1))


class NativeReservoirTests(unittest.TestCase):
    def test_audio_reservoir_absorbs_longer_dreamos_delivery_stalls(self):
        """Audio mode needs more headroom for its live AAC remux.

        Measured on a Dreambox One: at 400 ms the native video clock wandered
        between 98.2% and 101.8% of the PCR, a +/-0.58 s swing the viewer sees
        as the picture slowing then racing.  A later live run at 750 ms still
        showed one-to-two-second joint A/V stalls, so audio now reserves 1.5 s.
        Subtitle mode keeps its independently measured 750 ms policy.
        """
        self.assertEqual(constant("SUBTITLE_STREAM_BUFFER_DURATION_MS"), 750)
        self.assertEqual(constant("LOCAL_STREAM_BUFFER_DURATION_MS"), 1500)

    def test_reservoir_is_taken_out_of_the_ram_ring_not_added_to_it(self):
        """Enlarging the reservoir must not enlarge the selected A/V delay."""
        body = source().split("def _subtitle_relay_delay(self):", 1)[1]
        body = body.split("\n    def ", 1)[0]
        self.assertIn("min(", body)
        self.assertIn("SUBTITLE_STREAM_BUFFER_DURATION_MS", body)
        self.assertIn("self.subtitle_fixed_delay() - native", body)


class PendingCueTests(unittest.TestCase):
    def test_queue_is_deep_enough_for_closely_spaced_turns(self):
        """Turns arrive ~1.1 s apart but each needs 1.25-2.60 s of reading."""
        self.assertGreaterEqual(constant("SUBTITLE_PENDING_TURNS_MAX"), 6)

    def test_late_cue_is_shown_late_rather_than_dropped(self):
        self.assertGreaterEqual(
            constant("SUBTITLE_MAX_EVENT_LATENESS_SECONDS"), 4.0
        )

    def test_filling_queue_does_not_discard_all_but_the_last_cue(self):
        """Discarding cues destroys sentences; it may not be a routine path."""
        body = source().split("due_candidates.sort(", 1)[1]
        body = body.split("if can_switch:", 1)[0]
        self.assertIn("turn_id, item = due_candidates[0]", body)
        self.assertNotIn("due_candidates[-1]", body)
        self.assertNotIn("len(due_candidates) > 2", body)

    def test_window_sizes_are_named_constants(self):
        body = source()
        self.assertIn(
            "while len(pending_keys) > SUBTITLE_PENDING_TURNS_MAX", body
        )
        self.assertIn(
            "if len(self._seen_revisions) > SUBTITLE_SEEN_REVISIONS_MAX", body
        )
        self.assertNotIn("while len(pending_keys) > 3", body)


class MenuRowTableTests(unittest.TestCase):
    """Left/right must not drift apart as separate hand-written chains."""

    def test_every_row_constant_has_one_table_entry(self):
        body = source()
        rows = re.findall(r"^MENU_ROW_([A-Z_]+) = \d+$", body, re.M)
        rows = [name for name in rows if name != "COUNT"]
        self.assertEqual(len(rows), 10)
        table = body.split("def _row_actions(self):", 1)[1]
        table = table.split("def _activate_row", 1)[0]
        for name in rows:
            self.assertIn("MENU_ROW_%s: (" % name, table)

    def test_row_count_matches_the_defined_rows(self):
        self.assertEqual(constant("MENU_ROW_COUNT"), 10)
        body = source()
        self.assertIn("% MENU_ROW_COUNT", body)

    def test_focus_colours_are_named(self):
        body = source()
        screen = body.split("class E2DubScreen(Screen):", 1)[1]
        for literal in ("0x00FFFF00", "0x00D7E1E7", "0x0042E6A4",
                        "0x008296A2"):
            self.assertNotIn(
                literal, screen,
                "%s should use the MENU_* colour constants" % literal,
            )


class SharedTeardownHelperTests(unittest.TestCase):
    def test_timer_stops_go_through_one_helper(self):
        body = source()
        self.assertIn("def _stop_timers(self, *timers):", body)
        self.assertIn("def _stop_all_timers(self):", body)
        self.assertNotIn("for timer in (", body)

    def test_state_file_removal_goes_through_one_helper(self):
        body = source()
        self.assertIn(
            "def _remove_state_files(self, include_original_ref=False):", body
        )
        # Exactly one place may enumerate the state files.
        self.assertEqual(
            body.count("AUDIO_STATE_FILE, SUBTITLE_HELPER_STATE_FILE"), 1
        )

    def test_original_reference_survives_a_pipeline_start(self):
        """_start_pipeline writes it moments earlier; deleting it breaks stop."""
        body = source().split("def _start_pipeline(self, ref):", 1)[1]
        body = body.split("\n    def ", 1)[0]
        self.assertIn("self._remove_state_files()", body)
        self.assertNotIn("include_original_ref=True", body)

    def test_shutdown_removes_the_original_reference(self):
        body = source().split("def shutdown_now(self", 1)[1]
        body = body.split("\n    def ", 1)[0]
        self.assertIn("include_original_ref=True", body)


if __name__ == "__main__":
    unittest.main()
