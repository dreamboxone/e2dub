#!/usr/bin/env python3
"""Remove cmap entries that point at an empty glyph in the bundled fonts.

Enigma2 falls back to another font only for a codepoint the selected font does
not claim at all.  A cmap entry pointing at a blank glyph therefore renders as
a hole that no fallback rescues.  76KacstFarsi declared U+06F9 (Persian nine)
with an empty glyph while not declaring U+06F0..U+06F8 at all, so nine of the
ten digits fell back and rendered and every nine silently vanished from the
subtitles.

Deleting the entry - rather than substituting the character in the text - lets
all ten digits fall back to the same font, so a number renders in one typeface
instead of a mix.  No outline is added, removed or altered.

Run from the repository root:  python tools/repair_font_holes.py [--apply]
"""
import argparse
import glob
import os
import sys

try:
    from fontTools.pens.boundsPen import BoundsPen
    from fontTools.ttLib import TTFont
except ImportError:                                    # pragma: no cover
    sys.exit("fontTools is required: python -m pip install fonttools")

FONT_DIR = os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "src", "E2Dub")

# Characters that are *meant* to draw nothing.  Their empty glyph is correct
# and their cmap entry must stay: dropping it would make the renderer fall
# back and possibly draw a visible box for an invisible control character.
INVISIBLE = {
    0x0020,   # space
    0x00A0,   # no-break space
    0x061C,   # Arabic letter mark
    0x0640,   # tatweel, a bare joining stroke in some faces
    0x200B, 0x200C, 0x200D, 0x200E, 0x200F,
    0x202A, 0x202B, 0x202C, 0x202D, 0x202E,
    0x2066, 0x2067, 0x2068, 0x2069,
    0xFEFF,   # zero-width no-break space / BOM
}

# Only the scripts these subtitles actually use.
def interesting(codepoint):
    return (0x0030 <= codepoint <= 0x0039 or      # ASCII digits
            0x0600 <= codepoint <= 0x06FF or      # Arabic
            0x0750 <= codepoint <= 0x077F or      # Arabic Supplement
            0xFB50 <= codepoint <= 0xFEFF)        # presentation forms


def holes(font):
    """Return [(codepoint, glyph name)] for visible characters that draw nothing."""
    lookup = {}
    for table in font["cmap"].tables:
        lookup.update(table.cmap)
    glyphs = font.getGlyphSet()
    found = []
    for codepoint, name in sorted(lookup.items()):
        if not interesting(codepoint) or codepoint in INVISIBLE:
            continue
        if name not in glyphs:
            continue
        pen = BoundsPen(glyphs)
        try:
            glyphs[name].draw(pen)
        except Exception:
            continue
        if pen.bounds is None:
            found.append((codepoint, name))
    return found


# Zero-width formatting characters.  ZWNJ is the Persian nim-fasele, which
# every other word in Persian relies on.  Several bundled fonts draw these as
# a visible bar or arrow - an editor aid that has no business on a subtitle -
# so "می‌گردونم" rendered as "می|گردونم".  They must occupy no space and put
# no ink on screen.
ZERO_WIDTH_CONTROLS = {
    0x200C: "zero-width non-joiner (nim-fasele)",
    0x200D: "zero-width joiner",
    0x200E: "left-to-right mark",
    0x200F: "right-to-left mark",
}


def visible_controls(font):
    """Return [(codepoint, glyph, why)] for controls that draw or take space."""
    lookup = {}
    for table in font["cmap"].tables:
        lookup.update(table.cmap)
    glyphs = font.getGlyphSet()
    metrics = font["hmtx"].metrics if "hmtx" in font else {}
    found = []
    for codepoint in sorted(ZERO_WIDTH_CONTROLS):
        name = lookup.get(codepoint)
        if name is None or name not in glyphs:
            continue
        pen = BoundsPen(glyphs)
        try:
            glyphs[name].draw(pen)
        except Exception:
            continue
        width = metrics.get(name, (0, 0))[0]
        if pen.bounds is not None:
            found.append((codepoint, name, "draws ink"))
        elif width:
            found.append((codepoint, name, "advances %d units" % width))
    return found


def blank_glyph(font, name):
    """Make one glyph draw nothing and advance nothing, in place."""
    if "glyf" in font:
        from fontTools.ttLib.tables._g_l_y_f import Glyph
        font["glyf"][name] = Glyph()
    elif "CFF " in font:
        cff = font["CFF "].cff
        charstrings = cff[cff.fontNames[0]].CharStrings
        charstring = charstrings[name]
        charstring.decompile()
        charstring.program = ["endchar"]
    else:
        return False
    if "hmtx" in font:
        font["hmtx"][name] = (0, 0)
    return True


def repair(path, apply_changes):
    font = TTFont(path, fontNumber=0)
    found = holes(font)
    controls = visible_controls(font)
    name = os.path.basename(path)
    if not found and not controls:
        print("  %-30s clean" % name)
        return 0
    print("  %-30s %d hole(s), %d visible control(s)"
          % (name, len(found), len(controls)))
    for codepoint, glyph in found:
        print("       hole    U+%04X  %s" % (codepoint, glyph))
    for codepoint, glyph, why in controls:
        print("       control U+%04X  %-14s %s  (%s)"
              % (codepoint, glyph, ZERO_WIDTH_CONTROLS[codepoint], why))
    if not apply_changes:
        return len(found) + len(controls)

    drop = set(codepoint for codepoint, _glyph in found)
    for table in font["cmap"].tables:
        for codepoint in list(table.cmap):
            if codepoint in drop:
                del table.cmap[codepoint]
    for _codepoint, glyph, _why in controls:
        blank_glyph(font, glyph)
    font.save(path)
    if found:
        print("       -> %d cmap entry(ies) removed; the renderer falls back"
              % len(found))
    if controls:
        print("       -> %d control glyph(s) blanked to zero width"
              % len(controls))
    return len(found) + len(controls)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true",
                        help="rewrite the fonts instead of only reporting")
    args = parser.parse_args()

    paths = sorted(glob.glob(os.path.join(FONT_DIR, "*.ttf")) +
                   glob.glob(os.path.join(FONT_DIR, "*.otf")))
    print("scanning %d bundled fonts in %s" % (len(paths), FONT_DIR))
    total = 0
    for path in paths:
        try:
            total += repair(path, args.apply)
        except Exception as error:
            print("  %-30s ERROR %s" % (os.path.basename(path), error))
    print()
    if not total:
        print("no holes found")
    elif args.apply:
        print("repaired %d hole(s)" % total)
    else:
        print("%d hole(s) found; re-run with --apply to fix" % total)
    return 0


if __name__ == "__main__":
    sys.exit(main())
