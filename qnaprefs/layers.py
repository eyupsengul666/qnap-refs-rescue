# SPDX-License-Identifier: GPL-2.0-or-later
"""Read-only block layers.

Every layer offers ``size``, ``read(off, n)`` and ``resolve(off, n)``. The last
one translates a range to offsets on the physical device, which is what ends up
in the extent map.
"""
import bisect
import functools
import os
import struct
import zlib
from collections import namedtuple


class RescueError(Exception):
    """Something we do not understand. Stop instead of guessing."""


class ReadError(RescueError):
    """The device did not deliver the data."""


# What parsing code raises when it is fed nonsense.
MALFORMED = (ValueError, LookupError, TypeError, AttributeError, RecursionError, struct.error)


def understood(what):
    """Decorator: malformed input raises RescueError instead of a Python error."""
    def decorate(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            try:
                return fn(*args, **kwargs)
            except MALFORMED as e:
                raise RescueError(f"cannot make sense of {what} ({type(e).__name__}: {e})") from e
        return wrapper
    return decorate


class Device:
    def __init__(self, path):
        self.path = path
        self.fd = os.open(path, os.O_RDONLY | getattr(os, "O_CLOEXEC", 0))
        self.size = os.lseek(self.fd, 0, os.SEEK_END)

    def _check(self, off, n):
        if off < 0 or n < 0 or off + n > self.size:
            raise ReadError(f"byte {off} is past the end of {self.path}")

    def read(self, off, n):
        self._check(off, n)
        parts = []
        while n:
            try:
                chunk = os.pread(self.fd, n, off)
            except OSError as e:
                raise ReadError(f"read error on {self.path} at byte {off}: {e.strerror}") from e
            if not chunk:
                raise ReadError(f"short read on {self.path} at byte {off}")
            parts.append(chunk)
            off += len(chunk)
            n -= len(chunk)
        return b"".join(parts)

    def resolve(self, off, n):
        self._check(off, n)
        yield off, n

    def close(self):
        os.close(self.fd)


class Mapped:
    """Piecewise linear mapping on top of another layer.

    ``segments`` is a sorted list of (start, length, parent offset). A gap
    between them is an unprovisioned range and reads as zeros.
    """

    def __init__(self, parent, segments, size):
        self.parent = parent
        self.size = size
        self.segments = segments
        self._starts = [s[0] for s in segments]

    def _pieces(self, off, n):
        if off < 0 or off + n > self.size:
            raise RescueError(f"offset {off} is outside the mapped volume")
        i = bisect.bisect_right(self._starts, off) - 1
        while n:
            if i >= 0 and off < self.segments[i][0] + self.segments[i][1]:
                start, length, target = self.segments[i]
                take = min(n, start + length - off)
                yield target + off - start, take
            else:
                nxt = self._starts[i + 1] if i + 1 < len(self._starts) else off + n
                take = min(n, nxt - off)
                yield None, take
            off += take
            n -= take
            if i + 1 < len(self._starts) and off >= self._starts[i + 1]:
                i += 1

    def read(self, off, n):
        return b"".join(
            bytes(k) if p is None else self.parent.read(p, k)
            for p, k in self._pieces(off, n))

    def resolve(self, off, n):
        for p, k in self._pieces(off, n):
            if p is None:
                yield None, k
            else:
                yield from self.parent.resolve(p, k)


def window(parent, off, size):
    return Mapped(parent, [(0, size, off)], size)


def probe(dev, off, n):
    """Read a place where a signature might be. Unreadable counts as "not there"."""
    try:
        return dev.read(off, n)
    except ReadError:
        return bytes(n)


# --- md raid -----------------------------------------------------------------

MD_MAGIC = 0xA92B4EFC
MD_BITMAP, MD_BAD_BLOCKS = 1, 8
MD_SPARE, MD_FAULTY, MD_JOURNAL = 0xFFFF, 0xFFFE, 0xFFFD    # roles that are not a slot

MdMember = namedtuple("MdMember", "level offset events updated bad_blocks faulty")


def md_superblock(dev, note):
    """Return an MdMember for a v1.x md member, or None."""
    old = (dev.size & ~0xFFFF) - 0x10000
    if old >= 0 and struct.unpack("<II", probe(dev, old, 8)) == (MD_MAGIC, 0):
        raise RescueError("this is a member of an old (0.90) md array. Assemble it read-only "
                          "with mdadm and pass the /dev/md device instead.")
    end = (dev.size // 512 - 16) & ~7
    for sector in (end, 0, 8):  # 1.0, 1.1, 1.2
        if sector < 0 or sector * 512 + 4096 > dev.size:
            continue
        try:
            sb = bytearray(dev.read(sector * 512, 4096))
        except ReadError as e:
            note(f"an md superblock may be unreadable, {e}")
            continue
        if struct.unpack_from("<II", sb) != (MD_MAGIC, 1):
            continue
        features = struct.unpack_from("<I", sb, 8)[0]
        level = struct.unpack_from("<i", sb, 72)[0]
        offset = struct.unpack_from("<Q", sb, 128)[0] * 512
        updated, events = struct.unpack_from("<QQ", sb, 192)
        want, slots = struct.unpack_from("<II", sb, 216)
        number = struct.unpack_from("<I", sb, 160)[0]
        role = MD_SPARE
        if number < min(slots, (len(sb) - 256) // 2):
            role = struct.unpack_from("<H", sb, 256 + 2 * number)[0]
        sb[216:220] = bytes(4)
        used = min(256 + 2 * slots, len(sb))
        sb[used:] = bytes(len(sb) - used)
        total = sum(struct.unpack("<1024I", sb))
        if ((total & 0xFFFFFFFF) + (total >> 32)) & 0xFFFFFFFF != want:
            raise RescueError("the md superblock has a wrong checksum")
        if features & ~(MD_BITMAP | MD_BAD_BLOCKS):
            raise RescueError("this md member was being rebuilt or reshaped, or uses an "
                              f"unsupported feature ({features:#x}). Try the other disk.")
        if role in (MD_SPARE, MD_JOURNAL):
            raise RescueError("this disk was a spare or a journal in its md array and holds no "
                              "copy of the data. Try the other disk.")
        return MdMember(level, offset, events, updated & 0xFFFFFFFFFF,
                        bool(features & MD_BAD_BLOCKS), role == MD_FAULTY)
    return None


# --- GPT ---------------------------------------------------------------------

def _gpt_table(dev, lba):
    """The partition entries of the header at ``lba``, or None if it is damaged."""
    if lba < 1 or (lba + 1) * 512 > dev.size:
        return None
    hdr = bytearray(probe(dev, lba * 512, 512))
    size, want = struct.unpack_from("<II", hdr, 12)
    hdr[16:20] = bytes(4)
    if hdr[:8] != b"EFI PART" or not 92 <= size <= 512 or zlib.crc32(hdr[:size]) != want:
        return None
    start, count, entry, want = struct.unpack_from("<QIII", hdr, 72)
    if entry < 128 or count * entry > 1 << 20 or start * 512 + count * entry > dev.size:
        return None
    table = probe(dev, start * 512, count * entry)
    if zlib.crc32(table) != want:
        return None
    return [table[i:i + entry] for i in range(0, len(table), entry)]


def gpt_partitions(dev, note):
    """Return [(number, offset, size)]. Empty when there is no GPT."""
    if dev.size < 34 * 512:
        return []
    table = _gpt_table(dev, 1)
    if table is None:
        table = _gpt_table(dev, dev.size // 512 - 1)
        if table is not None:
            note("the primary GPT is damaged or missing, using the backup")
        elif probe(dev, 512, 8) == b"EFI PART":
            raise RescueError("the GPT is damaged and there is no usable backup")
        else:
            return []
    parts = []
    for num, e in enumerate(table, 1):
        first, last = struct.unpack_from("<QQ", e, 32)
        if not any(e[:16]):
            continue
        if last < first or (last + 1) * 512 > dev.size:
            note(f"partition {num} reaches past the end of the device, skipped")
            continue
        parts.append((num, first * 512, (last - first + 1) * 512))
    return parts
