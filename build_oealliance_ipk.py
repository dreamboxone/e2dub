#!/usr/bin/env python3
"""Build one OE-Alliance IPK for supported 32-bit and 64-bit receivers."""
import hashlib
import os
import pathlib

from build_deb import ar_header, make_tar_gz, make_volume_png
from build_signing import append_signed_manifest, write_artifact_sidecars
from release_hardening import (
    harden_python_bytes, hardened_runtime_plugin_bytes,
    plugin_bootstrap_bytes, public_readme_bytes, license_bytes,
)


PYTHON_FILES = (
    "__init__.py", "plugin.py", "integrity.py",
    "e2dub_engine_common.py",
    "e2dub_audio_engine.py", "e2dub_subtitle_engine.py",
    "e2dub_audio_helper.py", "e2dub_subtitle_helper.py",
    "e2dub_dvb_audio_tap.py",
    "e2dub_relay.py", "e2dub_http.py",
)
ASSET_FILES = (
    "plugin.png", "Sahel-VF.otf",
    "Adobe-arabic-shin.ttf", "VIP-Rawy-Bold.ttf",
    "Arabic-UIDisplay-Bold.otf", "ae_AlMateen.ttf",
    "Vazirmatn-SemiBold.ttf", "OFL-Vazirmatn.txt", "FONT-NOTICE.txt",
)


def python3_source(path):
    data = pathlib.Path(path).read_bytes()
    if data.startswith(b"#!/usr/bin/python\n"):
        data = b"#!/usr/bin/python3\n" + data.split(b"\n", 1)[1]
    return data



NL = bytes(bytearray([10]))
ROOT = pathlib.Path(__file__).resolve().parent
OUTPUTS = pathlib.Path(os.environ.get("E2DUB_OUTPUT_DIR", str(ROOT / "dist")))
PACKAGE_NAME = "enigma2-plugin-extensions-e2dub_5.9.17-r1_all.ipk"
PROFILE = b"".join((
    b"# -*- coding: utf-8 -*-" + NL,
    b"# E2Dub - Copyright (c) 2026 Routekernel. All rights reserved." + NL,
    b"# Proprietary software. See the LICENSE file in this package." + NL,
    b'PLATFORM_PROFILE = "oealliance-universal"' + NL,
))


def build():
    control_entries = []
    for name in ("control", "postinst", "prerm", "postrm"):
        path = ROOT / "oealliance" / name
        mode = 0o644 if name == "control" else 0o755
        control_entries.append(("./" + name, path.read_bytes(), mode))
    control_tar = make_tar_gz(control_entries)

    plugin_root = "./usr/lib/enigma2/python/Plugins/Extensions/E2Dub/"
    doc_root = "./usr/share/doc/enigma2-plugin-extensions-e2dub/"
    data_entries = [
        ("./usr/", None, 0o755),
        ("./usr/lib/", None, 0o755),
        ("./usr/lib/enigma2/", None, 0o755),
        ("./usr/lib/enigma2/python/", None, 0o755),
        ("./usr/lib/enigma2/python/Plugins/", None, 0o755),
        ("./usr/lib/enigma2/python/Plugins/Extensions/", None, 0o755),
        (plugin_root, None, 0o755),
        ("./usr/share/", None, 0o755),
        ("./usr/share/doc/", None, 0o755),
        (doc_root, None, 0o755),
    ]
    source_root = ROOT / "src" / "E2Dub"
    for name in PYTHON_FILES:
        mode = 0o755 if name.startswith("e2dub_") else 0o644
        payload = python3_source(source_root / name)
        if name == "plugin.py":
            data_entries.append((plugin_root + "plugin.py", plugin_bootstrap_bytes(), 0o644))
            data_entries.append((plugin_root + "e2dub_runtime.py", hardened_runtime_plugin_bytes(payload), 0o644))
            continue
        payload = harden_python_bytes(name, payload)
        data_entries.append((plugin_root + name, payload, mode))
    data_entries.append((plugin_root + "platform_profile.py", PROFILE, 0o644))
    for name in ASSET_FILES:
        data_entries.append(
            (plugin_root + name, (source_root / name).read_bytes(), 0o644)
        )
    for level in range(21):
        data_entries.append(
            (plugin_root + "volume_%02d.png" % level,
             make_volume_png(level), 0o644)
        )
    append_signed_manifest(
        data_entries, plugin_root, "5.9.17-r1-oealliance-universal"
    )
    data_entries.append(
        (doc_root + "README.me", public_readme_bytes(), 0o644)
    )
    data_entries.append(
        (doc_root + "LICENSE", license_bytes(), 0o644)
    )
    data_tar = make_tar_gz(data_entries)

    OUTPUTS.mkdir(parents=True, exist_ok=True)
    output = OUTPUTS / PACKAGE_NAME
    temporary = output.with_suffix(output.suffix + ".tmp")
    members = (
        ("debian-binary", b"2.0\n"),
        ("control.tar.gz", control_tar),
        ("data.tar.gz", data_tar),
    )
    with temporary.open("wb") as archive:
        archive.write(b"!<arch>\n")
        for name, data in members:
            archive.write(ar_header(name, len(data)))
            archive.write(data)
            if len(data) & 1:
                archive.write(b"\n")
    temporary.replace(output)
    digest = write_artifact_sidecars(output)
    print(str(output))
    print("sha256=" + digest)


if __name__ == "__main__":
    build()
