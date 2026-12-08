#!/usr/bin/env python3
"""Build-time-only hardening for sensitive E2Dub Python modules.

Development sources are never modified. Builders call ``harden_python_bytes``
only for package payload bytes. The generated loader is architecture-neutral
pure Python and decrypts/decompresses the module once at import/startup.
"""
from __future__ import print_function

import base64
import hashlib
import os
import re
import secrets
import zlib


# Keep only the trivial package/profile modules readable in public artifacts.
# plugin.py is intentionally protected because it currently contains both UI
# and substantial runtime/control logic.
HARDENED_FILES = frozenset((
    "e2dub_runtime.py",
    "integrity.py",
    "e2dub_engine_common.py",
    "e2dub_audio_engine.py",
    "e2dub_subtitle_engine.py",
    "e2dub_audio_helper.py",
    "e2dub_subtitle_helper.py",
    "e2dub_dvb_audio_tap.py",
    "e2dub_relay.py",
    "e2dub_http.py",
))

MARKER = "E2DUB-HARDENED-2"

# Kept in clear text inside every hardened artifact so authorship and licence
# survive extraction of the package.
COPYRIGHT_BANNER = (
    "# E2Dub - live AI dubbing and subtitle translation for Enigma2.",
    "# Copyright (c) 2026 Routekernel. All rights reserved.",
    "# Proprietary software licensed for private use on your own receivers.",
    "# Redistribution, modification, reverse engineering or republication under",
    "# another name is prohibited. See the LICENSE file shipped with this",
    "# package. Contact: https://t.me/Routekernel1",
)


def _split_header(data):
    """Return (shebang, coding_cookie, body) without altering source bytes."""
    lines = data.splitlines(True)
    shebang = b""
    coding = b""
    index = 0
    if lines and lines[0].startswith(b"#!"):
        shebang = lines[0]
        index = 1
    if index < len(lines) and re.search(br"coding[:=][ \t]*[-\w.]+", lines[index]):
        coding = lines[index]
        index += 1
    return shebang, coding, b"".join(lines[index:])


def _stream_xor(data, key, nonce):
    out = bytearray(len(data))
    offset = 0
    counter = 0
    while offset < len(data):
        block = hashlib.sha256(
            key + nonce + ("%08x" % counter).encode("ascii")
        ).digest()
        take = min(len(block), len(data) - offset)
        for pos in range(take):
            out[offset + pos] = data[offset + pos] ^ block[pos]
        offset += take
        counter += 1
    return bytes(out)


def _alias(seed, index):
    digest = hashlib.sha256(seed + bytes([index])).hexdigest()[:10]
    return "_" + digest


def harden_python_bytes(name, data):
    """Return package-only hardened bytes for a sensitive Python module."""
    if name not in HARDENED_FILES:
        return data
    if not isinstance(data, (bytes, bytearray)):
        raise TypeError("Python payload must be bytes")
    data = bytes(data)
    if MARKER.encode("ascii") in data:
        return data

    shebang, coding, _body = _split_header(data)
    # Compress the exact original source. This preserves Python 2/3 syntax and
    # all runtime behavior while removing readable source from the package.
    packed = zlib.compress(data, 9)
    key = secrets.token_bytes(32)
    nonce = secrets.token_bytes(16)
    mask = secrets.token_bytes(32)
    masked_key = bytes(a ^ b for a, b in zip(key, mask))
    encrypted = _stream_xor(packed, key, nonce)
    # A reversible permutation is deliberately layered over encryption so a
    # simple base64/zlib extraction is insufficient.
    shift = (nonce[0] % 23) + 7
    rotated = encrypted[shift:] + encrypted[:shift]
    transformed = rotated[::-1]

    seed = hashlib.sha256(name.encode("utf-8") + nonce).digest()
    n = [_alias(seed, i) for i in range(17)]
    # Dynamic import spellings are intentionally non-descriptive. This is not
    # presented as cryptographic secrecy; it raises reverse-engineering cost.
    payload_b64 = base64.b64encode(transformed).decode("ascii")
    mk_hex = masked_key.hex()
    mask_hex = mask.hex()
    nonce_hex = nonce.hex()
    digest_hex = hashlib.sha256(data).hexdigest()

    wrapper = []
    if shebang:
        wrapper.append(shebang.decode("ascii", "ignore").rstrip("\r\n"))
    if coding:
        wrapper.append(coding.decode("ascii", "ignore").rstrip("\r\n"))
    else:
        wrapper.append("# -*- coding: utf-8 -*-")
    wrapper.append("# %s" % MARKER)
    # The in-source banner is compressed into the encrypted payload and is not
    # readable in the package, so restate it in clear text on the wrapper.
    wrapper.extend(COPYRIGHT_BANNER)
    wrapper.extend([
        "%s=__import__('46esab'[::-1])" % n[0],
        "%s=__import__('bilz'[::-1])" % n[1],
        "%s=__import__('bilhsah'[::-1])" % n[2],
        "%s=__import__('iicsanib'[::-1])" % n[3],
        "%s=%s.unhexlify('%s')" % (n[4], n[3], mk_hex),
        "%s=%s.unhexlify('%s')" % (n[5], n[3], mask_hex),
        "%s=bytearray(len(%s))" % (n[6], n[4]),
        "for %s in range(len(%s)): %s[%s]=(ord(%s[%s]) if not isinstance(%s[%s],int) else %s[%s])^(ord(%s[%s]) if not isinstance(%s[%s],int) else %s[%s])" %
        (n[7], n[4], n[6], n[7],
         n[4], n[7], n[4], n[7], n[4], n[7],
         n[5], n[7], n[5], n[7], n[5], n[7]),
        "%s=%s.unhexlify(''.join('%%02x'%%%s for %s in %s))" %
        (n[8], n[3], n[9], n[9], n[6]),
        "%s=%s.unhexlify('%s')" % (n[10], n[3], nonce_hex),
        "%s=bytearray(%s.b64decode('%s'))[::-1]" % (n[11], n[0], payload_b64),
        "%s=((ord(%s[0]) if not isinstance(%s[0],int) else %s[0])%%23)+7" % (n[12], n[10], n[10], n[10]),
        "%s=%s[-%s:]+%s[:- %s]" % (n[11], n[11], n[12], n[11], n[12]),
        "%s=bytearray(len(%s));%s=0;%s=0" % (n[13], n[11], n[14], n[15]),
        "while %s<len(%s):" % (n[14], n[11]),
        " %s=bytearray(%s.sha256(%s+%s+('%%08x'%%%s).encode('ascii')).digest())" %
        (n[16], n[2], n[8], n[10], n[15]),
        " %s=min(len(%s),len(%s)-%s)" % (n[7], n[16], n[11], n[14]),
        " for %s in range(%s): %s[%s+%s]=%s[%s+%s]^%s[%s]" %
        (n[9], n[7], n[13], n[14], n[9], n[11], n[14], n[9], n[16], n[9]),
        " %s+=%s;%s+=1" % (n[14], n[7], n[15]),
        "%s=%s.unhexlify(''.join('%%02x'%%%s for %s in %s))" %
        (n[4], n[3], n[9], n[9], n[13]),
        "%s=%s.decompress(%s)" % (n[5], n[1], n[4]),
        "if %s.sha256(%s).hexdigest()!='%s': raise RuntimeError('E2Dub payload integrity failure')" %
        (n[2], n[5], digest_hex),
        "eval(compile(%s,__file__,'exec'),globals(),globals())" % n[5],
        "del %s" % ",".join(n),
        "",
    ])
    return ("\n".join(wrapper)).encode("utf-8")


def is_hardened(data):
    return MARKER.encode("ascii") in data


def _extract_literal(source, prefix):
    for line in source.decode("utf-8").splitlines():
        if prefix in line:
            return line
    return None


def plugin_bootstrap_bytes():
    """Return a tiny Enigma2 entry point that avoids protected runtime imports at discovery time."""
    source = r"""# -*- coding: utf-8 -*-
# E2Dub - live AI dubbing and subtitle translation for Enigma2.
# Copyright (c) 2026 Routekernel. All rights reserved.
# Proprietary software licensed for private use on your own receivers.
# Redistribution, modification, reverse engineering or republication under
# another name is prohibited. See the LICENSE file shipped with this
# package. Contact: https://t.me/Routekernel1
from __future__ import print_function

import sys
from Plugins.Plugin import PluginDescriptor


def _runtime_module():
    try:
        from . import e2dub_runtime as runtime
    except (ImportError, ValueError):
        import e2dub_runtime as runtime
    return runtime


def main(session, **kwargs):
    return _runtime_module().main(session, **kwargs)


def lifecycle(reason, **kwargs):
    if reason == 0:
        return
    names = []
    package = globals().get("__package__")
    if package:
        names.append(package + ".e2dub_runtime")
    names.append("e2dub_runtime")
    for name in names:
        runtime = sys.modules.get(name)
        if runtime is not None:
            return runtime.lifecycle(reason, **kwargs)
    return None


def Plugins(**kwargs):
    descriptors = [
        PluginDescriptor(
            name="e2dub",
            description="Live translation to Persian/Arabic audio/subtitle",
            where=PluginDescriptor.WHERE_PLUGINMENU,
            icon="plugin.png",
            fnc=main,
        )
    ]
    lifecycle_where = []
    for name in ("WHERE_SESSIONSTART", "WHERE_AUTOSTART"):
        value = getattr(PluginDescriptor, name, None)
        if value is not None and value not in lifecycle_where:
            lifecycle_where.append(value)
    if lifecycle_where:
        descriptors.append(
            PluginDescriptor(where=lifecycle_where, fnc=lifecycle)
        )
    return descriptors
"""
    return source.encode("utf-8")


def hardened_runtime_plugin_bytes(data):
    """Harden development plugin.py as the package-only lazy runtime module."""
    return harden_python_bytes("e2dub_runtime.py", data)


def license_bytes():
    """Return the LICENSE shipped next to the public README in each package."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "LICENSE")
    with open(path, "rb") as handle:
        return handle.read()


def public_readme_bytes():
    """Minimal package documentation; detailed development notes stay local."""
    return (u"""# E2Dub 5.9.17-r1\n\nE2Dub provides live AI subtitle or audio translation for supported 4K Enigma2 receivers.\n\nPublic packages:\n- DEB: DreamOS / supported DEB-based 4K Enigma2 systems\n- IPK: supported OE-Alliance 4K Enigma2 systems\n\nAPI key:\n- DreamOS/DEB: /root/apikey.txt\n- OE-Alliance/IPK: /home/root/apikey.txt\n\nRuntime log:\n- /tmp/e2dub.log\n\nThe package verifies publisher integrity at installation/runtime. Internal implementation details are intentionally not included in public package documentation.\n\nPublisher: Routekernel

Copyright (c) 2026 Routekernel. All rights reserved.
Proprietary software. Redistribution, modification, reverse engineering or
republication under another name is prohibited. See the LICENSE file in this
directory. Contact: https://t.me/Routekernel1\n""").encode("utf-8")
