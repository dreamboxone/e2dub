# E2Dub - live AI dubbing and subtitle translation for Enigma2.
# Copyright (c) 2026 Routekernel. All rights reserved.
"""Every bundled font must be able to draw what the subtitles contain.

Three viewer reports came from one font.  76KacstFarsi declared U+06F9 with an
empty glyph, so every Persian nine vanished from numbers; it drew the
zero-width non-joiner as a visible bar, so "mi-gardunam" showed a "|" in the
middle; and it carries no GPOS table at all, so a tanween landed on the letter
before the one it belongs to.
"""
import glob
import os
import re
import unittest

try:
    from fontTools.pens.boundsPen import BoundsPen
    from fontTools.ttLib import TTFont
    HAVE_FONTTOOLS = True
except ImportError:                                     # pragma: no cover
    HAVE_FONTTOOLS = False

ROOT = os.path.dirname(os.path.dirname(__file__))
FONT_DIR = os.path.join(ROOT, "src", "E2Dub")

# Characters that are meant to be invisible; an empty glyph is correct.
INVISIBLE = {
    0x0020, 0x00A0, 0x061C, 0x0640,
    0x200B, 0x200C, 0x200D, 0x200E, 0x200F,
    0x202A, 0x202B, 0x202C, 0x202D, 0x202E,
    0x2066, 0x2067, 0x2068, 0x2069, 0xFEFF,
}
ZERO_WIDTH_CONTROLS = (0x200C, 0x200D, 0x200E, 0x200F)


def selectable_fonts():
    """Return the font files the settings screen actually offers."""
    with open(os.path.join(FONT_DIR, "plugin.py"), "r",
              encoding="utf-8") as handle:
        source = handle.read()
    block = source.split("FONT_OPTIONS = {", 1)[1].split("}", 1)[0]
    return dict(re.findall(r'"(\d)":\s*\("([^"]+)"', block))


def load(path):
    font = TTFont(path, fontNumber=0)
    lookup = {}
    for table in font["cmap"].tables:
        lookup.update(table.cmap)
    return font, lookup


def bounds(font, name):
    glyphs = font.getGlyphSet()
    if name not in glyphs:
        return None
    pen = BoundsPen(glyphs)
    try:
        glyphs[name].draw(pen)
    except Exception:
        return None
    return pen.bounds


@unittest.skipUnless(HAVE_FONTTOOLS, "fontTools is required")
class GlyphCoverageTests(unittest.TestCase):
    def test_no_font_declares_a_character_it_cannot_draw(self):
        """A cmap entry with an empty glyph is a hole no fallback can fill."""
        offenders = []
        for path in sorted(glob.glob(os.path.join(FONT_DIR, "*.ttf")) +
                           glob.glob(os.path.join(FONT_DIR, "*.otf"))):
            font, lookup = load(path)
            for codepoint, name in sorted(lookup.items()):
                if codepoint in INVISIBLE:
                    continue
                if not (0x0030 <= codepoint <= 0x0039 or
                        0x0600 <= codepoint <= 0x06FF or
                        0x0750 <= codepoint <= 0x077F or
                        0xFB50 <= codepoint <= 0xFEFF):
                    continue
                if name not in font.getGlyphSet():
                    continue
                if bounds(font, name) is None:
                    offenders.append("%s U+%04X (%s)" % (
                        os.path.basename(path), codepoint, name))
        self.assertEqual(offenders, [],
                         "characters that render as a hole:\n  " +
                         "\n  ".join(offenders))

    def test_zero_width_controls_are_invisible_and_take_no_space(self):
        """The Persian nim-fasele must not print as a bar."""
        offenders = []
        for path in sorted(glob.glob(os.path.join(FONT_DIR, "*.ttf")) +
                           glob.glob(os.path.join(FONT_DIR, "*.otf"))):
            font, lookup = load(path)
            metrics = font["hmtx"].metrics if "hmtx" in font else {}
            for codepoint in ZERO_WIDTH_CONTROLS:
                name = lookup.get(codepoint)
                if name is None:
                    continue
                if bounds(font, name) is not None:
                    offenders.append("%s U+%04X draws ink" % (
                        os.path.basename(path), codepoint))
                elif metrics.get(name, (0, 0))[0]:
                    offenders.append("%s U+%04X advances %d units" % (
                        os.path.basename(path), codepoint,
                        metrics[name][0]))
        self.assertEqual(offenders, [],
                         "visible formatting characters:\n  " +
                         "\n  ".join(offenders))

    def test_every_selectable_font_covers_persian_digits(self):
        """A digit form is fine to lack, but not to declare and not draw."""
        for key, filename in sorted(selectable_fonts().items()):
            path = os.path.join(FONT_DIR, filename)
            self.assertTrue(os.path.exists(path),
                            "Font %s (%s) is missing" % (key, filename))
            font, lookup = load(path)
            drawable = 0
            for base in (0x0030, 0x0660, 0x06F0):
                if all(cp in lookup and bounds(font, lookup[cp]) is not None
                       for cp in range(base, base + 10)):
                    drawable += 1
            self.assertGreater(
                drawable, 0,
                "Font %s (%s) can draw no complete set of digits"
                % (key, filename))


@unittest.skipUnless(HAVE_FONTTOOLS, "fontTools is required")
class DiacriticPlacementTests(unittest.TestCase):
    """Marks need anchor data; without it a tanween lands on the wrong letter."""

    def _mark_lookups(self, font):
        if "GPOS" not in font:
            return None
        found = {4: 0, 5: 0, 6: 0}
        for lookup in font["GPOS"].table.LookupList.Lookup:
            kind = lookup.LookupType
            if kind == 9:                      # Extension wraps the real type
                for sub in lookup.SubTable:
                    real = getattr(sub, "ExtensionLookupType", None)
                    if real in found:
                        found[real] += 1
            elif kind in found:
                found[kind] += 1
        return found

    def test_the_default_font_can_place_diacritics(self):
        with open(os.path.join(FONT_DIR, "plugin.py"), "r",
                  encoding="utf-8") as handle:
            source = handle.read()
        default = re.search(r'SUBTITLE_FONT_DEFAULT = "(\d)"', source)
        self.assertIsNotNone(default, "no declared default font")
        filename = selectable_fonts()[default.group(1)]
        font, _lookup = load(os.path.join(FONT_DIR, filename))
        marks = self._mark_lookups(font)
        self.assertIsNotNone(
            marks, "the default font (%s) has no GPOS table, so every "
                   "diacritic is misplaced" % filename)
        self.assertGreater(
            marks[4], 0,
            "%s cannot attach a mark to a base letter" % filename)
        self.assertGreater(
            marks[5], 0,
            "%s cannot attach a mark to a ligature, which is what "
            "'mesalan' needs" % filename)


class PackagingTests(unittest.TestCase):
    def test_every_selectable_font_is_shipped(self):
        for builder in ("build_deb.py", "build_oealliance_ipk.py"):
            with open(os.path.join(ROOT, builder), "r",
                      encoding="utf-8") as handle:
                source = handle.read()
            for key, filename in sorted(selectable_fonts().items()):
                self.assertIn(filename, source,
                              "%s does not package Font %s (%s)"
                              % (builder, key, filename))

    def test_the_open_font_licence_travels_with_its_font(self):
        fonts = selectable_fonts().values()
        if "Vazirmatn-SemiBold.ttf" not in fonts:
            self.skipTest("Vazirmatn is not offered")
        for builder in ("build_deb.py", "build_oealliance_ipk.py"):
            with open(os.path.join(ROOT, builder), "r",
                      encoding="utf-8") as handle:
                self.assertIn("OFL-Vazirmatn.txt", handle.read(),
                              "%s ships the font without its licence"
                              % builder)

    def test_the_notice_lists_every_offered_font(self):
        with open(os.path.join(FONT_DIR, "FONT-NOTICE.txt"), "r",
                  encoding="utf-8") as handle:
            notice = handle.read()
        for key, filename in sorted(selectable_fonts().items()):
            self.assertIn(filename, notice,
                          "FONT-NOTICE.txt omits Font %s (%s)"
                          % (key, filename))

    def test_the_withdrawn_font_is_gone_everywhere(self):
        """Font 1 caused three separate viewer-visible faults."""
        self.assertFalse(
            os.path.exists(os.path.join(FONT_DIR, "76KacstFarsi.ttf")),
            "the withdrawn font file is still in the tree")
        for name in ("build_deb.py", "build_oealliance_ipk.py"):
            with open(os.path.join(ROOT, name), "r",
                      encoding="utf-8") as handle:
                self.assertNotIn("76KacstFarsi", handle.read(),
                                 "%s still packages it" % name)
        self.assertNotIn("76KacstFarsi.ttf", set(selectable_fonts().values()))

    def test_a_saved_choice_of_the_withdrawn_font_falls_back(self):
        with open(os.path.join(FONT_DIR, "plugin.py"), "r",
                  encoding="utf-8") as handle:
            source = handle.read()
        body = source.split("def subtitle_font(self):", 1)[1]
        body = body.split("def ", 1)[0]
        self.assertIn("SUBTITLE_FONT_DEFAULT", body,
                      "an old configuration naming Font 1 must fall back")
        self.assertNotIn('else "1"', body)

    def test_the_menu_numbers_the_faces_without_a_gap(self):
        with open(os.path.join(FONT_DIR, "plugin.py"), "r",
                  encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn('"Font %d" % (index + 1)', source,
                      "removing a key must not leave the menu starting at 2")
        self.assertNotIn('"Font %s" % key', source)

    def test_the_notice_records_the_modifications(self):
        """Editing a bundled font must be documented, not silent."""
        with open(os.path.join(FONT_DIR, "FONT-NOTICE.txt"), "r",
                  encoding="utf-8") as handle:
            notice = handle.read()
        self.assertIn("repair_font_holes.py", notice)
        self.assertIn("U+06F9", notice)
        self.assertIn("U+200C", notice)


if __name__ == "__main__":
    unittest.main()
