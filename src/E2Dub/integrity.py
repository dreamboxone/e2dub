#!/usr/bin/python
# -*- coding: utf-8 -*-
# E2Dub - live AI dubbing and subtitle translation for Enigma2.
# Copyright (c) 2026 Routekernel. All rights reserved.
# Proprietary software. Redistribution, modification or republication
# under another name is prohibited. See LICENSE. https://t.me/Routekernel1
from __future__ import print_function

import base64
import hashlib
import json
import os
import sys


# Replaced only when the publisher intentionally rotates the offline key.
PUBLIC_KEY_HEX = "23bf54c9d41a4ad3eb9bb5193c1249e5d1eeb832894141c5e476a32af684e0f1"
MANIFEST_NAME = "integrity_manifest.json"
SIGNATURE_NAME = "integrity_manifest.sig"
Q = 2 ** 255 - 19
L = 2 ** 252 + 27742317777372353535851937790883648493
D = (-121665 * pow(121666, Q - 2, Q)) % Q
I = pow(2, (Q - 1) // 4, Q)


def _bytes_from_values(values):
    if sys.version_info[0] >= 3:
        return bytes(bytearray(values))
    return "".join(chr(value) for value in values)


def _decode_int(value):
    result = 0
    for index, item in enumerate(bytearray(value)):
        result |= int(item) << (8 * index)
    return result


def _encode_int(value):
    return _bytes_from_values((value >> (8 * index)) & 0xff
                              for index in range(32))


def _inverse(value):
    return pow(value, Q - 2, Q)


def _xrecover(y):
    xx = (y * y - 1) * _inverse(D * y * y + 1) % Q
    x = pow(xx, (Q + 3) // 8, Q)
    if (x * x - xx) % Q != 0:
        x = x * I % Q
    if x & 1:
        x = Q - x
    return x


BASE_Y = 4 * _inverse(5) % Q
BASE_X = _xrecover(BASE_Y)
BASE = (BASE_X, BASE_Y, 1, BASE_X * BASE_Y % Q)
IDENTITY = (0, 1, 1, 0)

try:
    TEXT_TYPE = unicode
except NameError:
    TEXT_TYPE = str


def _point_add(first, second):
    x1, y1, z1, t1 = first
    x2, y2, z2, t2 = second
    a = (y1 - x1) * (y2 - x2) % Q
    b = (y1 + x1) * (y2 + x2) % Q
    c = 2 * D * t1 * t2 % Q
    d_value = 2 * z1 * z2 % Q
    e = b - a
    f = d_value - c
    g = d_value + c
    h = b + a
    return (e * f % Q, g * h % Q, f * g % Q, e * h % Q)


def _point_double(point):
    x, y, z, _t = point
    a = x * x % Q
    b = y * y % Q
    c = 2 * z * z % Q
    d_value = -a % Q
    e = ((x + y) * (x + y) - a - b) % Q
    g = (d_value + b) % Q
    f = (g - c) % Q
    h = (d_value - b) % Q
    return (e * f % Q, g * h % Q, f * g % Q, e * h % Q)


def _scalar_mult(point, scalar):
    result = IDENTITY
    addend = point
    while scalar:
        if scalar & 1:
            result = _point_add(result, addend)
        addend = _point_double(addend)
        scalar >>= 1
    return result


def _decode_point(value):
    if len(value) != 32:
        raise ValueError("invalid Ed25519 point length")
    encoded = _decode_int(value)
    y = encoded & ((1 << 255) - 1)
    if y >= Q:
        raise ValueError("invalid Ed25519 y coordinate")
    x = _xrecover(y)
    if (x & 1) != (encoded >> 255):
        x = Q - x
    if (-x * x + y * y - 1 - D * x * x * y * y) % Q != 0:
        raise ValueError("point is not on Ed25519 curve")
    return (x, y, 1, x * y % Q)


def _encode_point(point):
    x, y, z, _t = point
    inverse = _inverse(z)
    x = x * inverse % Q
    y = y * inverse % Q
    return _encode_int(y | ((x & 1) << 255))


def verify_ed25519(public_key, message, signature):
    """Verify one Ed25519 signature without receiver-side dependencies."""
    try:
        if len(public_key) != 32 or len(signature) != 64:
            return False
        encoded_r = signature[:32]
        scalar_s = _decode_int(signature[32:])
        if scalar_s >= L:
            return False
        public_point = _decode_point(public_key)
        r_point = _decode_point(encoded_r)
        challenge = _decode_int(hashlib.sha512(
            encoded_r + public_key + message
        ).digest()) % L
        left = _scalar_mult(BASE, scalar_s)
        right = _point_add(r_point, _scalar_mult(public_point, challenge))
        return _encode_point(left) == _encode_point(right)
    except Exception:
        return False


def _constant_equal(first, second):
    if len(first) != len(second):
        return False
    difference = 0
    for left, right in zip(bytearray(first), bytearray(second)):
        difference |= left ^ right
    return difference == 0


def verify_installation(plugin_dir):
    """Verify publisher signature and immutable installed files."""
    try:
        manifest_path = os.path.join(plugin_dir, MANIFEST_NAME)
        signature_path = os.path.join(plugin_dir, SIGNATURE_NAME)
        with open(manifest_path, "rb") as handle:
            manifest_raw = handle.read(131073)
        if not manifest_raw or len(manifest_raw) > 131072:
            return False, "integrity manifest is missing or oversized", "unknown"
        with open(signature_path, "rb") as handle:
            signature_text = handle.read(257).strip()
        signature = base64.b64decode(signature_text)
        public_key = bytes(bytearray.fromhex(PUBLIC_KEY_HEX)) if sys.version_info[0] >= 3 else _bytes_from_values(
            int(PUBLIC_KEY_HEX[index:index + 2], 16)
            for index in range(0, len(PUBLIC_KEY_HEX), 2)
        )
        if not verify_ed25519(public_key, manifest_raw, signature):
            return False, "publisher signature is invalid", "unknown"
        manifest = json.loads(manifest_raw.decode("utf-8"))
        build_id = str(manifest.get("build_id") or "unknown")
        files = manifest.get("files")
        if not isinstance(files, dict) or not files or len(files) > 64:
            return False, "integrity file list is invalid", build_id
        plugin_real = os.path.realpath(plugin_dir)
        for name in sorted(files):
            if (not isinstance(name, TEXT_TYPE) or not name or
                    os.path.basename(name) != name or name in (".", "..")):
                return False, "integrity file name is invalid", build_id
            path = os.path.realpath(os.path.join(plugin_real, name))
            if os.path.dirname(path) != plugin_real:
                return False, "integrity path escaped plugin directory", build_id
            digest = hashlib.sha256()
            with open(path, "rb") as handle:
                while True:
                    chunk = handle.read(65536)
                    if not chunk:
                        break
                    digest.update(chunk)
            expected = str(files[name]).lower().encode("ascii")
            actual = digest.hexdigest().lower().encode("ascii")
            if not _constant_equal(actual, expected):
                return False, "modified file: %s" % name, build_id
        return True, "official publisher signature is valid", build_id
    except Exception as error:
        return False, "integrity verification failed: %s" % error, "unknown"


def main(arguments):
    plugin_dir = arguments[1] if len(arguments) > 1 else os.path.dirname(
        os.path.abspath(__file__)
    )
    valid, detail, build_id = verify_installation(plugin_dir)
    print("e2dub integrity: %s build=%s detail=%s" %
          ("valid" if valid else "INVALID", build_id, detail))
    return 0 if valid else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
