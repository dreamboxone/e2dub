import io
import os
import tarfile
import unittest

from test_plugin_smoke import load_plugin


ROOT = os.path.dirname(os.path.dirname(__file__))
IPK_NAME = "enigma2-plugin-extensions-e2dub_5.9.12-r1_all.ipk"


class UniversalOEAllianceTests(unittest.TestCase):
    def load_universal(self):
        plugin = load_plugin()
        plugin.PLATFORM_PROFILE = plugin.UNIVERSAL_OE_ALLIANCE_PROFILE
        return plugin

    def test_supported_models_are_the_union_of_vu_and_dreambox(self):
        plugin = self.load_universal()

        class BoxInfo(object):
            model = "dm900"

            @classmethod
            def getItem(cls, key):
                return cls.model if key == "machinebuild" else None

        plugin.BoxInfo = BoxInfo
        models = plugin.VUPLUS_4K_MACHINES + plugin.DREAMBOX_4K_MACHINES
        for model in models:
            BoxInfo.model = model
            self.assertTrue(plugin.is_supported_receiver(), model)
        BoxInfo.model = "vuduo2"
        self.assertFalse(plugin.is_supported_receiver())
        self.assertTrue(plugin.is_oe_alliance_profile())

    def test_common_ipk_metadata_and_payload(self):
        path = os.path.join(ROOT, "dist", IPK_NAME)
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
            self.assertIn(b"Package: enigma2-plugin-extensions-e2dub\n", control)
            self.assertIn(b"Version: 5.9.12-r1", control)
            self.assertIn(b"Architecture: all", control)
            self.assertIn(b"python3-core", control)
            self.assertIn(
                b"Replaces: enigma2-plugin-extensions-e2dub-vuplus4k, "
                b"enigma2-plugin-extensions-e2dub-dreambox4k",
                control,
            )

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
            for name in ("e2dub_audio_helper.py", "e2dub_subtitle_helper.py", "e2dub_relay.py", "e2dub_http.py"):
                self.assertTrue(data_tar.extractfile(prefix + name).read().startswith(
                    b"#!/usr/bin/python3\n"
                ))

        with open(os.path.join(ROOT, "oealliance", "postinst"),
                  "r", encoding="utf-8") as handle:
            postinst = handle.read()
        self.assertIn(
            "rm -f /tmp/enigma2-plugin-extensions-e2dub*.ipk", postinst
        )


if __name__ == "__main__":
    unittest.main()
