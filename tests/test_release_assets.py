import os
import re
import struct
import unittest


ROOT = os.path.dirname(os.path.dirname(__file__))


class ReleaseAssetTests(unittest.TestCase):
    def test_dreamos_package_is_architecture_independent(self):
        control_path = os.path.join(ROOT, "debian", "control")
        with open(control_path, "r", encoding="utf-8") as handle:
            control = handle.read()
        self.assertIn("Architecture: all", control)
        self.assertIn(
            "Depends: enigma2, ffmpeg, python-core, ca-certificates",
            control,
        )
        self.assertNotIn("Architecture: arm64", control)

        build_path = os.path.join(ROOT, "build_deb.py")
        with open(build_path, "r", encoding="utf-8") as handle:
            build = handle.read()
        self.assertIn(
            'PACKAGE_NAME = "enigma2-plugin-extensions-e2dub_5.9.17-r1_all.deb"',
            build,
        )
        self.assertNotIn("_5.9.17_arm64.deb", build)

    def test_plugin_logo_is_compact_png(self):
        path = os.path.join(ROOT, "src", "E2Dub", "plugin.png")
        with open(path, "rb") as handle:
            header = handle.read(24)
        self.assertEqual(header[:8], b"\x89PNG\r\n\x1a\n")
        width, height = struct.unpack(">II", header[16:24])
        self.assertEqual((width, height), (300, 110))

    def test_descriptor_references_packaged_logo(self):
        path = os.path.join(ROOT, "src", "E2Dub", "plugin.py")
        with open(path, "r", encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn('icon="plugin.png"', source)
        self.assertIn(
            'description="Live translation to Persian/Arabic audio/subtitle"',
            source,
        )

    def test_screen_omits_service_metadata_and_reserves_mode_row(self):
        path = os.path.join(ROOT, "src", "E2Dub", "plugin.py")
        with open(path, "r", encoding="utf-8") as handle:
            source = handle.read()
        self.assertNotIn('<widget name="service"', source)
        self.assertNotIn('<widget name="frequency"', source)
        self.assertNotIn('<widget name="satellite"', source)
        self.assertIn('<widget name="audio_mode"', source)
        self.assertIn('<widget name="subtitle_mode"', source)
        self.assertIn('<widget name="subtitle_size_title"', source)
        self.assertIn('<widget name="subtitle_size_value"', source)
        self.assertIn('<widget name="audio_sync_title"', source)
        self.assertIn('<widget name="audio_sync_value"', source)
        self.assertIn('<widget name="subtitle_sync_title"', source)
        self.assertIn('<widget name="subtitle_sync_value"', source)
        self.assertNotIn('<widget name="sync_title"', source)
        self.assertNotIn('<widget name="sync_value"', source)
        self.assertNotIn('<widget name="volume_hint"', source)

    def test_screen_displays_release_version(self):
        path = os.path.join(ROOT, "src", "E2Dub", "plugin.py")
        with open(path, "r", encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn('VERSION = "5.9.17"', source)
        self.assertIn('<widget name="version"', source)
        self.assertIn('Label(VERSION)', source)

    def test_informational_labels_have_no_opaque_rectangles(self):
        path = os.path.join(ROOT, "src", "E2Dub", "plugin.py")
        with open(path, "r", encoding="utf-8") as handle:
            source = handle.read()
        for name in ("volume_title", "volume_value", "help", "telegram",
                     "version"):
            widgets = [line for line in source.splitlines()
                       if '<widget name="%s"' % name in line]
            self.assertEqual(len(widgets), 2)
            for widget in widgets:
                self.assertIn('transparent="1"', widget)

    def test_real_subtitle_mode_has_key_overlay_font_and_state(self):
        path = os.path.join(ROOT, "src", "E2Dub", "plugin.py")
        with open(path, "r", encoding="utf-8") as handle:
            source = handle.read()
        self.assertNotIn('"yellow": self._toggle_output_mode', source)
        self.assertIn('"up": self._up', source)
        self.assertIn('"down": self._down', source)
        self.assertIn("class E2DubSubtitleOverlay", source)
        self.assertIn('FONT_NAME = FONT_OPTIONS[SUBTITLE_FONT_DEFAULT][1]',
                      source)
        self.assertIn('SUBTITLE_STATE_FILE = "/tmp/e2dub-subtitle-events"', source)
        self.assertNotIn('"blue": self._cycle_subtitle_color', source)
        self.assertIn('"ok": self._ok', source)
        self.assertIn('"red": self._safe_red_toggle', source)
        self.assertIn('backgroundColor="#FF000000" transparent="1"', source)
        self.assertIn('font="Regular;76"', source)
        self.assertIn('SUBTITLE_FONT_SIZE_ORDER =', source)
        self.assertIn('def apply_font_size(self):', source)
        self.assertIn('<widget name="color_yellow_border"', source)
        self.assertIn('<widget name="color_blue"', source)
        self.assertIn('<widget name="color_white"', source)
        self.assertIn('<widget name="color_black"', source)

    def test_synchronized_relay_is_packaged_and_executable(self):
        build_path = os.path.join(ROOT, "build_deb.py")
        with open(build_path, "r", encoding="utf-8") as handle:
            build = handle.read()
        self.assertIn('"e2dub_relay.py"', build)
        self.assertIn('"e2dub_http.py"', build)
        self.assertIn('"e2dub_relay.py", "e2dub_http.py"', build)

    def test_passive_dvb_subtitle_tap_is_packaged_signed_and_executable(self):
        with open(os.path.join(ROOT, "build_deb.py"), "r", encoding="utf-8") as handle:
            build = handle.read()
        with open(os.path.join(ROOT, "build_signing.py"), "r", encoding="utf-8") as handle:
            signing = handle.read()
        with open(os.path.join(ROOT, "debian", "postinst"), "r", encoding="utf-8") as handle:
            postinst = handle.read()
        with open(os.path.join(ROOT, "debian", "prerm"), "r", encoding="utf-8") as handle:
            prerm = handle.read()
        self.assertIn('"e2dub_dvb_audio_tap.py"', build)
        self.assertIn('"e2dub_dvb_audio_tap.py"', signing)
        self.assertIn('chmod 755 "$PLUGIN_DIR/e2dub_dvb_audio_tap.py"', postinst)
        self.assertIn("e2dub_dvb_audio_tap.py", prerm)

    def test_every_offered_font_is_valid_and_packaged(self):
        """The offered set is read from the plugin, not repeated here.

        76KacstFarsi was withdrawn: it had no GPOS table, an empty glyph for
        the Persian nine, and a visible bar for the nim-fasele.  A list
        hard-coded here would need editing again on the next such change.
        """
        with open(os.path.join(ROOT, "src", "E2Dub", "plugin.py"), "r",
                  encoding="utf-8") as handle:
            source = handle.read()
        block = source.split("FONT_OPTIONS = {", 1)[1].split("}", 1)[0]
        fonts = [name for _key, name in
                 re.findall(r'"(\d)":\s*\("([^"]+)"', block)]
        self.assertGreaterEqual(len(fonts), 5)
        self.assertNotIn("76KacstFarsi.ttf", fonts)
        with open(os.path.join(ROOT, "build_deb.py"), "r",
                  encoding="utf-8") as handle:
            build = handle.read()
        for name in fonts:
            path = os.path.join(ROOT, "src", "E2Dub", name)
            with open(path, "rb") as handle:
                self.assertIn(handle.read(4),
                              (b"\x00\x01\x00\x00", b"OTTO"))
            self.assertIn('"%s"' % name, build)

    def test_postinst_creates_log_and_schedules_restart(self):
        path = os.path.join(ROOT, "debian", "postinst")
        with open(path, "r", encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn(": > /tmp/e2dub.log", source)
        self.assertIn('chmod 755 "$PLUGIN_DIR/e2dub_http.py"', source)
        self.assertIn('"$PLUGIN_DIR/integrity.py" "$PLUGIN_DIR"', source)
        self.assertIn("dreamboxctl restart", source)
        self.assertIn("sleep 3", source)
        self.assertIn(
            "rm -f /tmp/enigma2-plugin-extensions-e2dub_*.deb", source
        )

    def test_api_key_lifecycle_is_safe(self):
        postinst_path = os.path.join(ROOT, "debian", "postinst")
        with open(postinst_path, "r", encoding="utf-8") as handle:
            postinst = handle.read()
        self.assertIn("KEY_FILE=/root/apikey.txt", postinst)
        self.assertIn('if [ ! -e "$KEY_FILE" ]', postinst)
        self.assertIn('chmod 600 "$KEY_FILE"', postinst)
        self.assertIn('chown root:root "$KEY_FILE"', postinst)

        postrm_path = os.path.join(ROOT, "debian", "postrm")
        with open(postrm_path, "r", encoding="utf-8") as handle:
            postrm = handle.read()
        self.assertIn('remove|purge)', postrm)
        self.assertIn("rm -f /root/apikey.txt", postrm)

    def test_prerm_restores_original_service_after_releasing_streamproxy(self):
        path = os.path.join(ROOT, "debian", "prerm")
        with open(path, "r", encoding="utf-8") as handle:
            source = handle.read()
        # Workers must be stopped before the original service is restored,
        # otherwise they still hold streamproxy when DreamOS tunes back.
        # The shutdown scans /proc instead of using pkill so it works on
        # images without procps, and escalates to SIGKILL.
        self.assertLess(source.index("e2dub_signal_workers TERM"),
                        source.index("dreamboxctl play"))
        self.assertLess(source.index("e2dub_signal_workers KILL"),
                        source.index("dreamboxctl play"))
        self.assertIn("e2dub_http.py", source)
        self.assertIn("/tmp/e2dub-audio-http-state", source)
        self.assertIn("/tmp/e2dub-subtitle-helper-state", source)
        self.assertIn("/tmp/e2dub-original-ref", source)
        self.assertIn('dreamboxctl play -r "$ORIGINAL_REF"', source)


if __name__ == "__main__":
    unittest.main()
