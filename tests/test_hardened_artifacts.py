import io
import os
import tarfile
import unittest


ROOT = os.path.dirname(os.path.dirname(__file__))
PLUGIN_PREFIX = "./usr/lib/enigma2/python/Plugins/Extensions/E2Dub/"
SENSITIVE = (
    "e2dub_runtime.py", "integrity.py", "e2dub_engine_common.py",
    "e2dub_audio_engine.py", "e2dub_subtitle_engine.py",
    "e2dub_audio_helper.py", "e2dub_subtitle_helper.py",
    "e2dub_dvb_audio_tap.py", "e2dub_relay.py", "e2dub_http.py",
)
PLAIN_MARKERS = (
    b"gemini-3.5-live-translate-preview",
    b"SUBTITLE_CUE_MAX_CHARS",
    b"class SubtitleEngine",
    b"def publish_subtitle_chunk",
    b"automaticActivityDetection",
)


def ar_members(path):
    with open(path, "rb") as handle:
        archive = handle.read()
    if not archive.startswith(b"!<arch>\n"):
        raise AssertionError("not an ar package")
    offset = 8
    members = {}
    while offset < len(archive):
        header = archive[offset:offset + 60]
        if len(header) < 60:
            break
        name = header[:16].decode("ascii").strip().rstrip("/")
        size = int(header[48:58].decode("ascii").strip())
        offset += 60
        members[name] = archive[offset:offset + size]
        offset += size + (size & 1)
    return members


def payload_files(path):
    members = ar_members(path)
    with tarfile.open(fileobj=io.BytesIO(members["data.tar.gz"]), mode="r:gz") as tar:
        result = {}
        for member in tar.getmembers():
            if member.isfile():
                result[member.name] = tar.extractfile(member).read()
        return result


class HardenedArtifactTests(unittest.TestCase):
    def _assert_hardened(self, package):
        files = payload_files(package)
        for name in SENSITIVE:
            data = files[PLUGIN_PREFIX + name]
            self.assertIn(b"E2DUB-HARDENED-2", data, name)
            for marker in PLAIN_MARKERS:
                self.assertNotIn(marker, data, "%s leaks %r" % (name, marker))
        bootstrap = files[PLUGIN_PREFIX + "plugin.py"]
        self.assertNotIn(b"E2DUB-HARDENED-2", bootstrap)
        self.assertIn(b"def _runtime_module", bootstrap)
        self.assertNotIn(b"class E2DubController", bootstrap)
        for marker in PLAIN_MARKERS:
            self.assertNotIn(marker, bootstrap)
        self.assertNotIn(b"E2DUB-HARDENED-2", files[PLUGIN_PREFIX + "__init__.py"])
        self.assertNotIn(b"E2DUB-HARDENED-2", files[PLUGIN_PREFIX + "platform_profile.py"])
        doc = files["./usr/share/doc/enigma2-plugin-extensions-e2dub/README.me"]
        self.assertNotIn(b"gemini-3.5-live-translate-preview", doc)
        self.assertNotIn(b"RAM relay", doc)

    def test_public_deb_contains_only_hardened_sensitive_sources(self):
        self._assert_hardened(os.path.join(
            ROOT, "dist", "enigma2-plugin-extensions-e2dub_5.9.12-r1_all.deb"
        ))

    def test_public_ipk_contains_only_hardened_sensitive_sources(self):
        self._assert_hardened(os.path.join(
            ROOT, "dist", "enigma2-plugin-extensions-e2dub_5.9.12-r1_all.ipk"
        ))


if __name__ == "__main__":
    unittest.main()
