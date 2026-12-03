import base64
import hashlib
import importlib.util
import json
import os
import tempfile
import unittest

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


ROOT = os.path.dirname(os.path.dirname(__file__))
INTEGRITY_PATH = os.path.join(ROOT, "src", "E2Dub", "integrity.py")
SPEC = importlib.util.spec_from_file_location("e2dub_integrity", INTEGRITY_PATH)
integrity = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(integrity)


class IntegrityTests(unittest.TestCase):
    def setUp(self):
        self.private_key = Ed25519PrivateKey.generate()
        public_key = self.private_key.public_key().public_bytes(
            serialization.Encoding.Raw,
            serialization.PublicFormat.Raw,
        )
        self.old_public_key = integrity.PUBLIC_KEY_HEX
        integrity.PUBLIC_KEY_HEX = public_key.hex()

    def tearDown(self):
        integrity.PUBLIC_KEY_HEX = self.old_public_key

    def _signed_tree(self, directory):
        plugin_path = os.path.join(directory, "plugin.py")
        with open(plugin_path, "wb") as handle:
            handle.write(b"official payload\n")
        manifest = {
            "build_id": "test-build",
            "files": {
                "plugin.py": hashlib.sha256(b"official payload\n").hexdigest(),
            },
            "publisher": "Routekernel",
            "signature_algorithm": "Ed25519",
            "version": "test",
        }
        raw = (json.dumps(
            manifest, separators=(",", ":"), sort_keys=True
        ) + "\n").encode("utf-8")
        with open(os.path.join(directory, integrity.MANIFEST_NAME), "wb") as handle:
            handle.write(raw)
        with open(os.path.join(directory, integrity.SIGNATURE_NAME), "wb") as handle:
            handle.write(base64.b64encode(self.private_key.sign(raw)) + b"\n")
        return plugin_path

    def test_pure_python_verifier_accepts_real_ed25519_signature(self):
        message = b"e2dub signed manifest"
        signature = self.private_key.sign(message)
        public_key = bytes.fromhex(integrity.PUBLIC_KEY_HEX)
        self.assertTrue(integrity.verify_ed25519(public_key, message, signature))
        self.assertFalse(integrity.verify_ed25519(
            public_key, message + b"modified", signature
        ))

    def test_installation_verifier_rejects_modified_file(self):
        with tempfile.TemporaryDirectory() as directory:
            plugin_path = self._signed_tree(directory)
            valid, detail, build_id = integrity.verify_installation(directory)
            self.assertTrue(valid, detail)
            self.assertEqual(build_id, "test-build")
            with open(plugin_path, "ab") as handle:
                handle.write(b"rebranded")
            valid, detail, _build_id = integrity.verify_installation(directory)
            self.assertFalse(valid)
            self.assertIn("modified file: plugin.py", detail)

    def test_installation_verifier_rejects_replaced_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            self._signed_tree(directory)
            path = os.path.join(directory, integrity.MANIFEST_NAME)
            with open(path, "ab") as handle:
                handle.write(b" ")
            valid, detail, _build_id = integrity.verify_installation(directory)
            self.assertFalse(valid)
            self.assertIn("signature is invalid", detail)


if __name__ == "__main__":
    unittest.main()
