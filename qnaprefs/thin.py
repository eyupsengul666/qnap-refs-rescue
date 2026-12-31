# SPDX-License-Identifier: GPL-2.0-or-later
"""dm-thin metadata: which pool block backs which part of a LUN.

The checksums do not notice a node that was never rewritten (a lost write), so
the structure is checked too: key order, parent keys, blocks used twice and the
number of mappings.
"""
import struct

from .crc import crc32c_raw
from .layers import Mapped, RescueError, understood

MAGIC = 27022010
SB_XOR = 160774
NODE_XOR = 121107
INTERNAL, LEAF = 1, 2
NEEDS_CHECK = 1
QNAP_FLAGS = 0xC0000000
VERSIONS = (1, 2, 4)  # 4 is QNAP's

metadata_code = understood("the thin pool metadata")


class ThinPool:
    @metadata_code
    def __init__(self, meta, data, chunk, note):
        self.meta = meta
        self.data = data
        sb = meta.read(0, 4096)
        if struct.unpack_from("<Q", sb, 32)[0] != MAGIC:
            raise RescueError("no thin pool superblock where LVM says it should be")
        self.block, self.mblock = (n * 512 for n in struct.unpack_from("<II", sb, 336))
        # QNAP uses 8 KiB metadata blocks, mainline uses 4 KiB.
        if self.mblock not in (4096, 8192) or not chunk or self.block != chunk:
            raise RescueError("unexpected thin pool block size")
        self._verify(meta.read(0, self.mblock), SB_XOR, "superblock")
        flags = struct.unpack_from("<I", sb, 4)[0]
        version = struct.unpack_from("<I", sb, 40)[0]
        incompatible = struct.unpack_from("<I", sb, 360)[0]
        if version not in VERSIONS or incompatible or flags & ~(QNAP_FLAGS | NEEDS_CHECK):
            raise RescueError(f"unsupported thin pool (version {version}, flags {flags:#x}, "
                              f"incompatible features {incompatible:#x})")
        if flags & NEEDS_CHECK:
            note("the thin pool is marked as needing a check")
        map_root, details_root = struct.unpack_from("<QQ", sb, 320)
        self.roots = {k: struct.unpack("<Q", v)[0] for k, v in self._items(map_root, 8)}
        self.mapped = {k: struct.unpack_from("<Q", v)[0] for k, v in self._items(details_root)}

    @staticmethod
    def _verify(buf, xor, what):
        if crc32c_raw(buf[4:]) ^ xor != struct.unpack_from("<I", buf)[0]:
            raise RescueError(f"thin pool metadata is damaged ({what})")

    def _node(self, n, leaf_size):
        """Return (is internal, keys, packed values, value size) of a btree node."""
        buf = self.meta.read(n * self.mblock, self.mblock)
        self._verify(buf, NODE_XOR, f"block {n}")
        flags, where, count, cap, size = struct.unpack_from("<IQIII", buf, 4)
        want = 8 if flags == INTERNAL else leaf_size
        if (where != n or flags not in (INTERNAL, LEAF) or count > cap or size < 8
                or want not in (None, size) or 32 + cap * (8 + size) > self.mblock):
            raise RescueError(f"thin pool btree node {n} makes no sense")
        keys = struct.unpack_from(f"<{count}Q", buf, 32)
        if any(a >= b for a, b in zip(keys, keys[1:])):
            raise RescueError(f"thin pool btree node {n} is not sorted")
        base = 32 + cap * 8
        return flags == INTERNAL, keys, buf[base:base + count * size], size

    def _leaves(self, n, leaf_size, low=0, high=None, depth=0):
        """Yield (keys, packed values, value size) of the leaves from left to right.

        The keys of a node lie between its key in the parent and the next key
        there. The first one may be larger than the parent's: removing an entry
        (a discard) does not update the parent.
        """
        if depth > 16:
            raise RescueError("thin pool btree is too deep")
        internal, keys, values, size = self._node(n, leaf_size)
        if keys and (keys[0] < low or high is not None and keys[-1] >= high):
            raise RescueError(f"thin pool btree node {n} does not belong to its parent")
        if internal:
            limits = keys[1:] + (high,)
            children = struct.unpack(f"<{len(keys)}Q", values)
            for key, limit, child in zip(keys, limits, children):
                yield from self._leaves(child, leaf_size, key, limit, depth + 1)
        else:
            yield keys, values, size

    def _items(self, root, leaf_size=None):
        for keys, values, size in self._leaves(root, leaf_size):
            for i, key in enumerate(keys):
                yield key, values[i * size:(i + 1) * size]

    def _runs(self, root):
        """Yield merged mappings: (first virtual block, blocks, first pool block).

        They come out in rising order, _node and _leaves have seen to that.
        """
        start = target = length = 0
        for keys, values, _ in self._leaves(root, 8):
            for vblock, v in zip(keys, struct.unpack(f"<{len(keys)}Q", values)):
                pblock = v >> 24  # the low 24 bits hold the mapping time
                if length and vblock == start + length and pblock == target + length:
                    length += 1
                    continue
                if length:
                    yield start, length, target
                start, target, length = vblock, pblock, 1
        if length:
            yield start, length, target

    @metadata_code
    def open(self, dev_id, size):
        if dev_id not in self.roots or dev_id not in self.mapped:
            raise RescueError(f"thin device {dev_id} is not in the pool")
        runs = list(self._runs(self.roots[dev_id]))
        if sum(n for _, n, _ in runs) != self.mapped[dev_id]:
            raise RescueError(f"thin device {dev_id}: the number of mapped blocks is wrong")
        end = 0
        for _, n, t in sorted(runs, key=lambda r: r[2]):
            if t < end:
                raise RescueError(f"thin device {dev_id} uses a pool block twice")
            end = t + n
        if end * self.block > self.data.size:
            raise RescueError("a thin mapping points outside the pool")
        b = self.block
        return Mapped(self.data, [(s * b, n * b, t * b) for s, n, t in runs], size)
