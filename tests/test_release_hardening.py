import importlib.util
import os
import tempfile
import unittest


ROOT = os.path.dirname(os.path.dirname(__file__))
HARDENER_PATH = os.path.join(ROOT, "release_hardening.py")
SPEC = importlib.util.spec_from_file_location("e2dub_release_hardening", HARDENER_PATH)
hardening = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(hardening)


class ReleaseHardeningTests(unittest.TestCase):
    def test_only_trivial_python_modules_remain_readable(self):
        expected = {
            "e2dub_runtime.py", "integrity.py", "e2dub_engine_common.py",
            "e2dub_audio_engine.py", "e2dub_subtitle_engine.py",
            "e2dub_audio_helper.py", "e2dub_subtitle_helper.py",
            "e2dub_dvb_audio_tap.py", "e2dub_relay.py", "e2dub_http.py",
        }
        self.assertEqual(set(hardening.HARDENED_FILES), expected)
        self.assertNotIn("__init__.py", hardening.HARDENED_FILES)
        self.assertNotIn("platform_profile.py", hardening.HARDENED_FILES)

    def test_development_sources_are_not_modified_or_hardened(self):
        source_root = os.path.join(ROOT, "src", "E2Dub")
        for name in hardening.HARDENED_FILES:
            source_name = "plugin.py" if name == "e2dub_runtime.py" else name
            with open(os.path.join(source_root, source_name), "rb") as handle:
                data = handle.read()
            self.assertNotIn(hardening.MARKER.encode("ascii"), data)
            self.assertGreater(len(data), 100)
        self.assertFalse(os.path.exists(os.path.join(source_root, "e2dub_runtime.py")))

    def test_hardened_payload_is_not_plain_source(self):
        source_path = os.path.join(ROOT, "src", "E2Dub", "e2dub_subtitle_helper.py")
        with open(source_path, "rb") as handle:
            source = handle.read()
        payload = hardening.harden_python_bytes("e2dub_subtitle_helper.py", source)
        self.assertIn(hardening.MARKER.encode("ascii"), payload)
        self.assertNotEqual(payload, source)
        for marker in (
                b"gemini-3.5-live-translate-preview",
                b"SUBTITLE_CUE_MAX_CHARS",
                b"automaticActivityDetection",
                b"publish_subtitle_chunk"):
            self.assertNotIn(marker, payload)

    def test_loader_executes_payload_once_at_import(self):
        source = (
            b"# -*- coding: utf-8 -*-\n"
            b"VALUE = 41\n"
            b"def answer():\n"
            b"    return VALUE + 1\n"
        )
        old = hardening.HARDENED_FILES
        try:
            # The public API protects only selected names. Use a real selected
            # filename while testing a tiny synthetic source.
            payload = hardening.harden_python_bytes("e2dub_engine_common.py", source)
        finally:
            self.assertIs(hardening.HARDENED_FILES, old)
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "payload.py")
            with open(path, "wb") as handle:
                handle.write(payload)
            spec = importlib.util.spec_from_file_location("e2dub_hardened_smoke", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            self.assertEqual(module.answer(), 42)


    def test_bootstrap_is_small_and_does_not_import_runtime_at_module_scope(self):
        payload = hardening.plugin_bootstrap_bytes()
        text = payload.decode("utf-8")
        self.assertLess(len(payload), 2500)
        self.assertNotIn(hardening.MARKER, text)
        self.assertNotIn("e2dub_audio_engine", text)
        self.assertNotIn("e2dub_subtitle_engine", text)
        self.assertNotIn("gemini", text.lower())
        self.assertIn("def _runtime_module", text)
        self.assertIn("def main", text)
        self.assertIn("sys.modules.get", text)

    def test_bootstrap_idle_lifecycle_never_loads_runtime(self):
        import sys
        import types
        plugins_pkg = types.ModuleType("Plugins")
        plugin_mod = types.ModuleType("Plugins.Plugin")
        class Descriptor(object):
            WHERE_PLUGINMENU = 1
            WHERE_SESSIONSTART = 2
            WHERE_AUTOSTART = 3
            def __init__(self, **kwargs):
                self.kwargs = kwargs
        plugin_mod.PluginDescriptor = Descriptor
        old_plugins = sys.modules.get("Plugins")
        old_plugin = sys.modules.get("Plugins.Plugin")
        old_runtime = sys.modules.pop("e2dub_runtime", None)
        sys.modules["Plugins"] = plugins_pkg
        sys.modules["Plugins.Plugin"] = plugin_mod
        namespace = {"__name__": "E2Dub.plugin", "__package__": "E2Dub"}
        try:
            exec(compile(hardening.plugin_bootstrap_bytes(), "plugin.py", "exec"), namespace, namespace)
            self.assertNotIn("E2Dub.e2dub_runtime", sys.modules)
            self.assertNotIn("e2dub_runtime", sys.modules)
            namespace["lifecycle"](0)
            namespace["lifecycle"](1)
            namespace["Plugins"]()
            self.assertNotIn("E2Dub.e2dub_runtime", sys.modules)
            self.assertNotIn("e2dub_runtime", sys.modules)
        finally:
            if old_plugins is None:
                sys.modules.pop("Plugins", None)
            else:
                sys.modules["Plugins"] = old_plugins
            if old_plugin is None:
                sys.modules.pop("Plugins.Plugin", None)
            else:
                sys.modules["Plugins.Plugin"] = old_plugin
            if old_runtime is not None:
                sys.modules["e2dub_runtime"] = old_runtime

    def test_runtime_plugin_is_hardened_from_development_plugin_source(self):
        source_path = os.path.join(ROOT, "src", "E2Dub", "plugin.py")
        with open(source_path, "rb") as handle:
            source = handle.read()
        payload = hardening.hardened_runtime_plugin_bytes(source)
        self.assertIn(hardening.MARKER.encode("ascii"), payload)
        self.assertNotIn(b"class E2DubController", payload)
        self.assertNotIn(b"SUBTITLE_AV_DELAY_DEFAULT", payload)

    def test_generated_loader_is_python2_and_python3_byte_compatible(self):
        source = b"VALUE = 7\n"
        payload = hardening.harden_python_bytes("integrity.py", source)
        text = payload.decode("utf-8")
        # Python 2 indexes str as one-character strings, while Python 3
        # indexes bytes as integers. The loader must normalize both forms.
        self.assertIn("ord(", text)
        self.assertIn("isinstance(", text)
        self.assertIn(",int)", text)
        self.assertIn("eval(compile(", text)
        self.assertNotIn("exec(compile(", text)
        # The first key-unmask XOR must not directly XOR raw bytes/str items.
        xor_lines = [line for line in text.splitlines() if "^" in line]
        self.assertTrue(any("ord(" in line for line in xor_lines))

    def test_public_builders_harden_package_bytes_only(self):
        for name in ("build_deb.py", "build_oealliance_ipk.py"):
            with open(os.path.join(ROOT, name), "r", encoding="utf-8") as handle:
                source = handle.read()
            self.assertIn("harden_python_bytes", source)
        with open(os.path.join(ROOT, "build_deb.py"), "r", encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn('payload = path.read_bytes()', source)
        self.assertIn('payload = harden_python_bytes(name, payload)', source)


if __name__ == "__main__":
    unittest.main()
