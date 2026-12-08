import io
import os
import tarfile
import unittest

from test_plugin_smoke import load_plugin


ROOT = os.path.dirname(os.path.dirname(__file__))


class Dreambox4KOEAllianceTests(unittest.TestCase):
    def load_dreambox_plugin(self):
        plugin = load_plugin()
        plugin.PLATFORM_PROFILE = plugin.UNIVERSAL_OE_ALLIANCE_PROFILE
        return plugin

    def test_dm900_and_dm920_are_supported_exclusively(self):
        plugin = self.load_dreambox_plugin()

        class BoxInfo(object):
            model = "dm900"

            @classmethod
            def getItem(cls, key):
                return cls.model if key == "machinebuild" else "dreambox"

        plugin.BoxInfo = BoxInfo
        for model in plugin.DREAMBOX_4K_MACHINES:
            BoxInfo.model = model
            self.assertTrue(plugin.is_supported_receiver(), model)
        BoxInfo.model = "dreamone"
        self.assertFalse(plugin.is_supported_receiver())
        self.assertIn("DM900/DM920", plugin.unsupported_receiver_message())

    def test_common_built_ipk_supports_dreambox_and_has_no_native_binary(self):
        path = os.path.join(
            ROOT, "dist",
            "enigma2-plugin-extensions-e2dub_5.9.17-r1_all.ipk",
        )
        with open(path, "rb") as handle:
            archive = handle.read()
        self.assertTrue(archive.startswith(b"!<arch>\n"))
        offset = 8
        members = {}
        while offset < len(archive):
            header = archive[offset:offset + 60]
            self.assertEqual(header[58:60], b"`\n")
            name = header[:16].decode("ascii").strip().rstrip("/")
            size = int(header[48:58].decode("ascii").strip())
            offset += 60
            members[name] = archive[offset:offset + size]
            offset += size + (size & 1)

        with tarfile.open(fileobj=io.BytesIO(members["control.tar.gz"]),
                          mode="r:gz") as control_tar:
            control = control_tar.extractfile("./control").read()
            self.assertIn(b"Architecture: all", control)
            self.assertIn(b"Version: 5.9.17-r1", control)

        prefix = "./usr/lib/enigma2/python/Plugins/Extensions/E2Dub/"
        with tarfile.open(fileobj=io.BytesIO(members["data.tar.gz"]),
                          mode="r:gz") as data_tar:
            names = data_tar.getnames()
            profile = data_tar.extractfile(
                prefix + "platform_profile.py"
            ).read()
            self.assertIn(b'PLATFORM_PROFILE = "oealliance-universal"', profile)
            self.assertFalse(any(name.endswith((".so", ".a", ".o"))
                                 for name in names))


if __name__ == "__main__":
    unittest.main()
