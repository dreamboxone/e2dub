# E2Dub - live AI dubbing and subtitle translation for Enigma2.
# Copyright (c) 2026 Routekernel. All rights reserved.
"""A two-line Persian subtitle must render in the order it was written.

Enigma2 converts RTL text to visual order with fribidi before it lays out
lines.  A single label handed "line one\\nline two" therefore came back with
the two lines swapped, and viewers read the end of a sentence above its
beginning.  The sentence below is the one a viewer reported.

The fix is structural rather than a workaround for one bidi implementation:
each wrapped line goes to its own single-line label, so there is no newline
inside any string the renderer ever sees and no line order for it to reverse.
"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_plugin_smoke import FakeSession, load_plugin  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(__file__))

# "In this matter I spoke a lot with the hospital director and it has been
# resolved anyway" - reported as rendering with its halves the wrong way up.
REPORTED = (
    u"در این مورد خی"
    u"لی با رییس بیم"
    u"ارستان صحبت ک"
    u"ردم و این مورد "
    u"به هر حال حل شد"
    u"ه است"
)


def show(plugin, overlay, clock, text, turn=1):
    state = {
        "epoch": "order-1",
        "events": [{
            "turn_id": turn, "revision": 1, "text": text,
            "available_monotonic": clock[0], "final": True,
        }],
    }
    with open(plugin.SUBTITLE_STATE_FILE, "w", encoding="ascii") as handle:
        json.dump(state, handle, ensure_ascii=True)
    overlay._refresh()


class TwoLabelRenderingTests(unittest.TestCase):
    def setUp(self):
        self.plugin = load_plugin()
        self.plugin.config.plugins.e2dub.outputMode.value = "subtitles"
        self.plugin.config.plugins.e2dub.subtitle.syncCorrection.value = "0.00"
        self.directory = tempfile.TemporaryDirectory()
        self.plugin.SUBTITLE_STATE_FILE = os.path.join(
            self.directory.name, "subtitle")
        self.clock = [100.0]
        self._steady = self.plugin.steady_time
        self.plugin.steady_time = lambda: self.clock[0]
        self.overlay = self.plugin.E2DubSubtitleOverlay(FakeSession())

    def tearDown(self):
        self.plugin.steady_time = self._steady
        self.directory.cleanup()

    def test_the_reported_sentence_keeps_its_halves_in_order(self):
        head, tail = REPORTED.split(u" بیم", 1)
        tail = u"بیم" + tail
        show(self.plugin, self.overlay, self.clock, head + "\n" + tail)
        self.assertEqual(self.overlay["subtitle"].text, head,
                         "the first half must be on the first line")
        self.assertEqual(self.overlay["subtitle_line2"].text, tail,
                         "the second half must be on the second line")

    def test_no_label_is_ever_given_a_newline(self):
        """The renderer must never get a string it can reorder across lines."""
        show(self.plugin, self.overlay, self.clock, u"الف\n"
             u"ب")
        for widget in ("subtitle", "subtitle_line2"):
            self.assertNotIn("\n", self.overlay[widget].text or "",
                             "%s received a multi-line string" % widget)

    def test_a_single_line_cue_leaves_the_second_label_empty_and_hidden(self):
        show(self.plugin, self.overlay, self.clock, u"یک خط")
        self.assertEqual(self.overlay["subtitle"].text, u"یک خط")
        self.assertEqual(self.overlay["subtitle_line2"].text, "")
        self.assertTrue(self.overlay["subtitle"].visible)
        self.assertFalse(self.overlay["subtitle_line2"].visible,
                         "an empty line must not cover picture")

    def test_both_lines_are_shown_for_a_two_line_cue(self):
        show(self.plugin, self.overlay, self.clock, u"الف\nب")
        self.assertTrue(self.overlay["subtitle"].visible)
        self.assertTrue(self.overlay["subtitle_line2"].visible)

    def test_displayed_text_round_trips(self):
        text = u"الف\nب"
        show(self.plugin, self.overlay, self.clock, text)
        self.assertEqual(self.overlay.displayed_text(), text)

    def test_persian_digits_and_commas_stay_on_their_own_line(self):
        """Digits are weak bidi types and commas are neutral.

        These are the characters a bidi pass is most likely to move, so a
        sentence full of them is the hardest case for the renderer.  With one
        label per line there is nothing for it to move them across.
        """
        head = u"در سال ۲۰۲۴، بیش از ۱۵۰ بیمار"
        tail = u"بستری شدند، و ۹۸ درصد بهبود یافتند"
        show(self.plugin, self.overlay, self.clock, head + "\n" + tail)
        self.assertEqual(self.overlay["subtitle"].text, head)
        self.assertEqual(self.overlay["subtitle_line2"].text, tail)
        self.assertNotIn(u"۹۸", self.overlay["subtitle"].text,
                         "a digit from line two leaked onto line one")
        self.assertNotIn(u"۲۰۲۴", self.overlay["subtitle_line2"].text,
                         "a digit from line one leaked onto line two")

    def test_latin_digits_mixed_into_persian_stay_put(self):
        """ASCII digits resolve differently from Persian ones under bidi."""
        head = u"قیمت 1,250 تومان بود، اما"
        tail = u"در 2024 به 3,400 رسید"
        show(self.plugin, self.overlay, self.clock, head + "\n" + tail)
        self.assertEqual(self.overlay["subtitle"].text, head)
        self.assertEqual(self.overlay["subtitle_line2"].text, tail)

    def test_a_line_ending_in_a_comma_keeps_it(self):
        """A trailing neutral is the classic character to jump lines."""
        head = u"اول، دوم، سوم،"
        tail = u"چهارم و ۵ پنجم"
        show(self.plugin, self.overlay, self.clock, head + "\n" + tail)
        self.assertTrue(self.overlay["subtitle"].text.endswith(u"،"),
                        "the trailing comma left line one")
        self.assertEqual(self.overlay["subtitle_line2"].text, tail)

    def test_a_shorter_cue_clears_the_stale_second_line(self):
        """A one-line cue after a two-line one must not leave the old tail."""
        show(self.plugin, self.overlay, self.clock,
             u"الف\nبزرگ", turn=1)
        self.assertTrue(self.overlay["subtitle_line2"].text)
        self.clock[0] += 5.0
        show(self.plugin, self.overlay, self.clock, u"تنها",
             turn=2)
        self.assertEqual(self.overlay["subtitle_line2"].text, "")
        self.assertFalse(self.overlay["subtitle_line2"].visible)

    def test_hiding_clears_both_lines(self):
        show(self.plugin, self.overlay, self.clock, u"الف\nب")
        self.clock[0] += self.plugin.SUBTITLE_DISPLAY_SECONDS + 1.0
        self.overlay._refresh()
        self.assertFalse(self.overlay["subtitle"].visible)
        self.assertFalse(self.overlay["subtitle_line2"].visible)


class SkinTests(unittest.TestCase):
    """Both skins must carry two stacked, non-wrapping single-line labels."""

    def _skins(self):
        with open(os.path.join(ROOT, "src", "E2Dub", "plugin.py"),
                  "r", encoding="utf-8") as handle:
            source = handle.read()
        return source

    def test_every_subtitle_skin_declares_both_lines(self):
        source = self._skins()
        self.assertEqual(source.count('name="subtitle_line2"'), 2,
                         "the rich and compat overlays both need line two")

    def test_neither_line_may_wrap(self):
        source = self._skins()
        for widget in ('name="subtitle"', 'name="subtitle_line2"'):
            start = 0
            while True:
                start = source.find(widget, start)
                if start < 0:
                    break
                end = source.find("/>", start)
                self.assertIn('noWrap="1"', source[start:end],
                              "%s may not wrap: enigma2 breaks RTL lines in "
                              "visual order" % widget)
                start = end

    def test_the_lines_are_stacked_not_overlapping(self):
        source = self._skins()
        self.assertIn('name="subtitle" position="0,0" size="1100,130"', source)
        self.assertIn('name="subtitle_line2" position="0,130" size="1100,130"',
                      source)

    def test_sizing_splits_the_window_between_the_lines(self):
        source = self._skins()
        self.assertIn("line_height = int(height / SUBTITLE_OVERLAY_MAX_LINES)",
                      source)
        self.assertIn('self["subtitle_line2"].instance.move(ePoint(0, '
                      'line_height))', source)


if __name__ == "__main__":
    unittest.main()
