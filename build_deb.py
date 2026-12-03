#!/usr/bin/env python3
import gzip
import hashlib
import io
import os
import pathlib
import shutil
import stat
import struct
import tarfile
import time
import zlib

from build_signing import append_signed_manifest, write_artifact_sidecars
from release_hardening import (
    harden_python_bytes, hardened_runtime_plugin_bytes,
    plugin_bootstrap_bytes, public_readme_bytes, license_bytes,
)


ROOT = pathlib.Path(__file__).resolve().parent
OUTPUTS = pathlib.Path(os.environ.get("E2DUB_OUTPUT_DIR", str(ROOT / "dist")))
PACKAGE_NAME = "enigma2-plugin-extensions-e2dub_5.9.12-r1_all.deb"


def add_bytes(tar, name, data, mode=0o644):
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mode = mode
    info.mtime = 0
    info.uid = 0
    info.gid = 0
    info.uname = "root"
    info.gname = "root"
    tar.addfile(info, io.BytesIO(data))


def add_directory(tar, name, mode=0o755):
    info = tarfile.TarInfo(name.rstrip("/") + "/")
    info.type = tarfile.DIRTYPE
    info.size = 0
    info.mode = mode
    info.mtime = 0
    info.uid = 0
    info.gid = 0
    info.uname = "root"
    info.gname = "root"
    tar.addfile(info)


def make_volume_png(level):
    """Create an exact 430x26 RGB bar without build-time image dependencies."""
    width, height = 430, 26
    level = max(0, min(20, int(level)))
    fill_width = int(round(426 * level / 20.0))
    background = (0x26, 0x36, 0x40)
    border = (0x3F, 0x59, 0x68)
    fill = (0x24, 0xD1, 0x8B)
    rows = []
    for y in range(height):
        row = bytearray()
        for x in range(width):
            color = background
            if x in (1, width - 2) or y in (1, height - 2):
                color = border
            if level and 2 <= x < 2 + fill_width and 2 <= y < height - 2:
                color = fill
            row.extend(color)
        rows.append(b"\x00" + bytes(row))

    def chunk(name, data):
        return (struct.pack(">I", len(data)) + name + data +
                struct.pack(">I", zlib.crc32(name + data) & 0xffffffff))

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) +
            chunk(b"IDAT", zlib.compress(b"".join(rows), 9)) +
            chunk(b"IEND", b""))


def make_tar_gz(entries):
    raw = io.BytesIO()
    with gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as gz:
        with tarfile.open(fileobj=gz, mode="w", format=tarfile.GNU_FORMAT) as tar:
            for name, data, mode in entries:
                if data is None:
                    add_directory(tar, name, mode)
                else:
                    add_bytes(tar, name, data, mode)
    return raw.getvalue()


def ar_header(name, size):
    fields = (
        (name + "/").ljust(16)
        + "0".ljust(12)
        + "0".ljust(6)
        + "0".ljust(6)
        + "100644".ljust(8)
        + str(size).ljust(10)
        + "`\n"
    )
    return fields.encode("ascii")


def build():
    control_entries = []
    for name in ("control", "postinst", "prerm", "postrm"):
        path = ROOT / "debian" / name
        mode = 0o755 if name != "control" else 0o644
        control_entries.append(("./" + name, path.read_bytes(), mode))
    control_tar = make_tar_gz(control_entries)

    plugin_root = "./usr/lib/enigma2/python/Plugins/Extensions/E2Dub/"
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
        ("./usr/share/doc/enigma2-plugin-extensions-e2dub/", None, 0o755),
    ]
    for name in (
            "__init__.py", "platform_profile.py", "plugin.py", "integrity.py",
            "e2dub_engine_common.py",
            "e2dub_audio_engine.py", "e2dub_subtitle_engine.py",
            "e2dub_audio_helper.py", "e2dub_subtitle_helper.py",
            "e2dub_dvb_audio_tap.py",
            "e2dub_relay.py", "e2dub_http.py", "plugin.png",
            "Sahel-VF.otf",
            "Adobe-arabic-shin.ttf", "VIP-Rawy-Bold.ttf",
            "Arabic-UIDisplay-Bold.otf", "ae_AlMateen.ttf",
            "Vazirmatn-SemiBold.ttf", "OFL-Vazirmatn.txt",
            "FONT-NOTICE.txt"):
        path = ROOT / "src" / "E2Dub" / name
        mode = 0o755 if name.startswith("e2dub_") else 0o644
        payload = path.read_bytes()
        if name == "plugin.py":
            data_entries.append((plugin_root + "plugin.py", plugin_bootstrap_bytes(), 0o644))
            data_entries.append((plugin_root + "e2dub_runtime.py", hardened_runtime_plugin_bytes(payload), 0o644))
            continue
        if name.endswith(".py"):
            payload = harden_python_bytes(name, payload)
        data_entries.append((plugin_root + name, payload, mode))
    for level in range(21):
        name = "volume_%02d.png" % level
        data_entries.append((plugin_root + name, make_volume_png(level), 0o644))
    append_signed_manifest(data_entries, plugin_root, "5.9.12-r1-dreamos")
    data_entries.append(
        (
            "./usr/share/doc/enigma2-plugin-extensions-e2dub/README.me",
            public_readme_bytes(),
            0o644,
        )
    )
    data_entries.append(
        (
            "./usr/share/doc/enigma2-plugin-extensions-e2dub/LICENSE",
            license_bytes(),
            0o644,
        )
    )
    data_tar = make_tar_gz(data_entries)

    OUTPUTS.mkdir(parents=True, exist_ok=True)
    output = OUTPUTS / PACKAGE_NAME
    temporary = output.with_suffix(output.suffix + ".tmp")
    members = [
        ("debian-binary", b"2.0\n"),
        ("control.tar.gz", control_tar),
        ("data.tar.gz", data_tar),
    ]
    with temporary.open("wb") as deb:
        deb.write(b"!<arch>\n")
        for name, data in members:
            deb.write(ar_header(name, len(data)))
            deb.write(data)
            if len(data) & 1:
                deb.write(b"\n")
    temporary.replace(output)
    digest = write_artifact_sidecars(output)
    print(str(output))
    print("sha256=" + digest)


if __name__ == "__main__":
    build()
