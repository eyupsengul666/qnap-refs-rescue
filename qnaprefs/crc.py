# SPDX-License-Identifier: GPL-2.0-or-later
"""Checksums. Uses build/libcrc.so when present, plain Python otherwise."""
import ctypes
import os

_LIB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    "build", "libcrc.so")


def _table(poly):
    table = []
    for i in range(256):
        for _ in range(8):
            i = (i >> 1) ^ (poly if i & 1 else 0)
        table.append(i)
    return table


_T64 = _table(0x9A6C9329AC4BC9B5)
_T32C = _table(0x82F63B78)


def py_crc64(data):
    r = 0xFFFFFFFFFFFFFFFF
    for b in data:
        r = _T64[(r ^ b) & 255] ^ (r >> 8)
    return r ^ 0xFFFFFFFFFFFFFFFF


def py_crc32c_raw(data):
    r = 0xFFFFFFFF
    for b in data:
        r = _T32C[(r ^ b) & 255] ^ (r >> 8)
    return r


try:
    _lib = ctypes.CDLL(_LIB)
    for _name, _type in (("crc64_refs", ctypes.c_uint64), ("crc32c_raw", ctypes.c_uint32)):
        getattr(_lib, _name).restype = _type
        getattr(_lib, _name).argtypes = [ctypes.c_char_p, ctypes.c_size_t]
    NATIVE = True
except (OSError, AttributeError):  # not built, or an outdated build
    NATIVE = False


def crc64(data):
    """CRC-64/NVME, the checksum ReFS uses for metadata and integrity streams."""
    return _lib.crc64_refs(bytes(data), len(data)) if NATIVE else py_crc64(data)


def crc32c_raw(data):
    """CRC-32C without the final inversion, as used by dm-thin."""
    return _lib.crc32c_raw(bytes(data), len(data)) if NATIVE else py_crc32c_raw(data)
