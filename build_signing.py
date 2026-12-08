#!/usr/bin/env python3
"""Offline Ed25519 signing helpers shared by all release builders."""
import argparse
import base64
import hashlib
import json
import os
import pathlib
import re

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


ROOT = pathlib.Path(__file__).resolve().parent
VERSION = "5.9.17"
DEFAULT_KEY = pathlib.Path.home() / ".e2dub-signing" / "ed25519-private.key"
SIGNED_FILES = {
    "__init__.py", "platform_profile.py", "plugin.py", "e2dub_runtime.py", "integrity.py",
    "e2dub_engine_common.py",
    "e2dub_audio_engine.py", "e2dub_subtitle_engine.py",
    "e2dub_audio_helper.py", "e2dub_subtitle_helper.py",
    "e2dub_dvb_audio_tap.py",
    "e2dub_relay.py", "e2dub_http.py", "plugin.png",
    "FONT-NOTICE.txt", "OFL-Vazirmatn.txt",
}


def key_path():
    return pathlib.Path(os.environ.get("E2DUB_SIGNING_KEY", str(DEFAULT_KEY)))


def load_or_create_private_key(create=False):
    path = key_path()
    if not path.exists():
        if not create:
            raise RuntimeError(
                "Signing key is missing: %s (run build_signing.py --init-key)" % path
            )
        path.parent.mkdir(parents=True, exist_ok=True)
        private_key = Ed25519PrivateKey.generate()
        raw = private_key.private_bytes(
            serialization.Encoding.Raw,
            serialization.PrivateFormat.Raw,
            serialization.NoEncryption(),
        )
        descriptor = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(descriptor, raw)
        finally:
            os.close(descriptor)
        try:
            os.chmod(str(path), 0o600)
        except OSError:
            pass
    raw = path.read_bytes()
    if len(raw) != 32:
        raise RuntimeError("Signing key must be exactly 32 raw bytes: %s" % path)
    return Ed25519PrivateKey.from_private_bytes(raw)


def public_key_bytes(private_key):
    return private_key.public_key().public_bytes(
        serialization.Encoding.Raw,
        serialization.PublicFormat.Raw,
    )


def embedded_public_key():
    source = (ROOT / "src" / "E2Dub" / "integrity.py").read_text("utf-8")
    match = re.search(r'^PUBLIC_KEY_HEX = "([0-9a-f]{64})"$', source, re.M)
    if not match:
        raise RuntimeError("integrity.py does not contain one public key")
    return bytes.fromhex(match.group(1))


def private_key_for_build():
    private_key = load_or_create_private_key(False)
    actual = public_key_bytes(private_key)
    expected = embedded_public_key()
    if actual != expected:
        raise RuntimeError(
            "Signing key does not match integrity.py public key (actual=%s)" %
            actual.hex()
        )
    return private_key


def append_signed_manifest(entries, plugin_root, build_id):
    files = {}
    for name, data, _mode in entries:
        if data is None or not name.startswith(plugin_root):
            continue
        relative = name[len(plugin_root):]
        if relative in SIGNED_FILES:
            files[relative] = hashlib.sha256(data).hexdigest()
    missing = sorted(SIGNED_FILES - set(files))
    if missing:
        raise RuntimeError("Signed package files are missing: %s" % ", ".join(missing))
    manifest = {
        "build_id": build_id,
        "files": dict(sorted(files.items())),
        "publisher": "Routekernel",
        "signature_algorithm": "Ed25519",
        "version": VERSION,
    }
    raw = (json.dumps(
        manifest, ensure_ascii=True, separators=(",", ":"), sort_keys=True
    ) + "\n").encode("utf-8")
    signature = private_key_for_build().sign(raw)
    entries.append((plugin_root + "integrity_manifest.json", raw, 0o644))
    entries.append((plugin_root + "integrity_manifest.sig",
                    base64.b64encode(signature) + b"\n", 0o644))


def write_artifact_sidecars(path):
    path = pathlib.Path(path)
    data = path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    signature = private_key_for_build().sign(data)
    path.with_name(path.name + ".sha256").write_bytes(
        ("%s  %s\n" % (digest, path.name)).encode("ascii")
    )
    path.with_name(path.name + ".sig").write_bytes(
        base64.b64encode(signature) + b"\n"
    )
    return digest


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--init-key", action="store_true")
    parser.add_argument("--print-public", action="store_true")
    args = parser.parse_args()
    key = load_or_create_private_key(args.init_key)
    if args.print_public or args.init_key:
        print("key_path=" + str(key_path()))
        print("public_key=" + public_key_bytes(key).hex())


if __name__ == "__main__":
    main()
