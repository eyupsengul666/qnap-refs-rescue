# SPDX-License-Identifier: GPL-2.0-or-later
"""Builds a small sparse image with the same layers as a QNAP data partition.

The image holds an LVM volume group, a tier-thin-pool, one LUN with a GPT and a
ReFS volume. It is built from docs/format-notes.md, so it checks that the code
is consistent with the notes. It cannot prove that the notes are right.

The hooks of Image change the content before checksums are calculated. That gives
structures that are wrong but carry a valid checksum.
"""
import os
import random
import struct
import sys
import zlib

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from qnaprefs.crc import crc32c_raw, crc64  # noqa: E402
from qnaprefs.lvm import MDA_MAGIC, lvm_crc  # noqa: E402
from qnaprefs.thin import NODE_XOR, QNAP_FLAGS, SB_XOR  # noqa: E402

K, M = 1024, 1024 * 1024
CL = 64 * K
NONE = 0xFFFFFFFFFFFFFFFF
CONTAINERS = 10
VID = [3, 5, 4, 6, 7, 8, 9, 10, 11, 12]   # virtual id of each physical container
EXTENT = 4 * M
POOL_BLOCK = 512 * K
PART = 16 * M
LUN = 4
MBLOCK = 8 * K


def lcn(cluster):
    """Physical cluster to virtual LCN."""
    return VID[cluster // 1024] << 11 | cluster % 1024


def ref(addr, data):
    return struct.pack("<4QHBBIQ", addr, 0, 0, 0, 0, 2, 8, 8, crc64(data))


def node(entries, level=0, size=None):
    """A btree node. Entries are raw byte strings."""
    body, index = b"", []
    for e in entries:
        index.append(0x28 + len(body))
        body += e + bytes(-len(e) % 8)
    end = 0x28 + len(body)
    size = size or end + 4 * len(index)
    start = size - 4 * len(index)
    assert start >= end
    hdr = struct.pack("<IIIBBHIIQQ", 0x28, end, start - end, level, 0, 0, start,
                      len(index), size, 0)[:0x28]
    return hdr + body + bytes(start - end) + struct.pack(f"<{len(index)}I", *index)


def row(key, value, flags=0):
    voff = 16 + len(key) + (-len(key) % 8)
    return struct.pack("<IHHHHHH", voff + len(value), 16, len(key), flags, voff, len(value),
                       0) + key + bytes(voff - 16 - len(key)) + value


def page(addr, entries, level=0):
    head = b"MSB+" + bytes(0x1C) + struct.pack("<Q", addr) + bytes(0x28)
    return head + struct.pack("<Q", 8) + node(entries, level, CL - 0x58)


class Refs:
    """``hook(page name, entries)`` may return other entries for a page."""

    def __init__(self, hole=False, hook=None):
        self.hole = hole
        self.hook = hook or (lambda name, entries: entries)
        self.clusters = {}
        self.next = 2048          # metadata goes to container 2, data to 4 and up
        self.next_data = 4096
        self.where = {}           # name -> cluster, for tests that damage things
        self.content = {}

    def meta(self, name, entries, level=0, physical=False):
        n = self.next
        self.next += 1
        addr = n if physical else lcn(n)
        self.clusters[n] = page(addr, self.hook(name, entries), level)
        self.where[name] = n
        return ref(addr, self.clusters[n])

    def tree(self, name, entries, physical=False):
        """Two leaves below one inner page."""
        half = (len(entries) + 1) // 2
        leaves = [self.meta(f"{name}/{i}", part, 0, physical)
                  for i, part in enumerate((entries[:half], entries[half:]))]
        return self.meta(name, [row(struct.pack("<Q", i), r) for i, r in enumerate(leaves)],
                         1, physical)

    def file(self, path, data, checksums=True, hole=False):
        rng = random.Random(path)
        count = (len(data) + CL - 1) // CL
        padded = data + bytes(count * CL - len(data))
        recs, vcn = [], 0
        while vcn < count:
            run = min(count - vcn, rng.randint(1, 13))
            run = min(run, 1024 - self.next_data % 1024)
            sums = b""
            for i in range(run):
                block = padded[(vcn + i) * CL:(vcn + i + 1) * CL]
                self.clusters[self.next_data + i] = block
                for q in range(4):
                    sums += struct.pack("<Q", crc64(block[q * 16 * K:(q + 1) * 16 * K]))
            self.where.setdefault(f"data:{path}", self.next_data)
            if not checksums:
                sums = b""
            slack = bytes(32) if checksums and vcn == 0 else b""   # shortened extent
            recs.append(struct.pack("<QHHQI", lcn(self.next_data),
                                    0x150 if checksums else 0x50,
                                    24 + len(sums) + len(slack), vcn, run) + sums + slack)
            vcn += run
            self.next_data += run + rng.randint(0, 3)
        if hole:
            del recs[1]
        if checksums:
            inner = self.tree(f"extents:{path}", recs)
            body = node([row(b"", inner)], 2)
        else:
            body = node(recs)
        stream = bytearray(0x88)
        struct.pack_into("<I", stream, 0, 0x88)
        struct.pack_into("<QQQ", stream, 0x30, count * CL, len(data), len(data))
        key = bytearray(40)
        key[12] = 0x80
        rec = bytearray(0xA8)
        struct.pack_into("<I", rec, 0, 0xA8)
        struct.pack_into("<Q", rec, 0x30, (1700000000 + 11644473600) * 10000000)
        struct.pack_into("<QQ", rec, 0x58, len(data), count * CL)
        self.content[path] = data
        streams = [row(bytes(key), bytes(stream) + body)] if count else []
        return bytes(rec) + node(streams)

    def build(self):
        rng = random.Random(1)
        u16 = lambda s: s.encode("utf-16le")  # noqa: E731
        file_row = lambda name, rec: row(b"\x30\0\x01\0" + u16(name), rec)  # noqa: E731
        dir_row = lambda name, oid: row(  # noqa: E731
            b"\x30\0\x02\0" + u16(name), struct.pack("<QQ", 0, oid) + bytes(56))
        self_row = row(struct.pack("<I", 0x10), bytes(64))

        big = rng.randbytes(60 * CL + 12345)
        small = b"<BackupMeta/>" * 20
        job = [self_row,
               file_row("full.vbk", self.file("/Backups/Job-Ağ/full.vbk", big)),
               file_row("job.vbm", self.file("/Backups/Job-Ağ/job.vbm", small, False)),
               file_row("empty.txt", self.file("/Backups/Job-Ağ/empty.txt", b""))]
        other = [self_row,
                 file_row("second.vib", self.file("/Backups/Job/second.vib", rng.randbytes(9 * CL))),
                 file_row("sparse.bin", self.file("/Backups/Job/sparse.bin",
                                                  rng.randbytes(40 * CL), hole=self.hole))]
        dirs = {0x600: self.meta("dir:/", [self_row, dir_row("Backups", 0x701)]),
                0x701: self.meta("dir:/Backups", [self_row, dir_row("Job", 0x702),
                                                  dir_row("Job-Ağ", 0x703)]),
                0x702: self.meta("dir:/Backups/Job", other),
                0x703: self.tree("dir:/Backups/Job-Ağ", job)}
        objects = [row(struct.pack("<QQ", 0, oid), bytes(0x20) + r + bytes(32))
                   for oid, r in dirs.items()]
        table = [row(struct.pack("<QQ", VID[i], 0),
                     struct.pack("<QQ", VID[i], 0) + bytes(128) + struct.pack("<QQ", i * 1024, 1024))
                 for i in range(CONTAINERS)]
        plain = lambda name, phys=False: self.meta(name, [self_row], 0, phys)  # noqa: E731
        roots = [self.meta("objects", objects), plain("medium"), plain("container alloc"),
                 plain("schema"), struct.pack("<4QQQ", NONE, NONE, NONE, NONE, 0, 0),
                 self.meta("objects2", objects), plain("refcount"),
                 self.tree("containers", table, True), self.tree("containers2", table, True),
                 plain("schema2"), plain("index"), plain("integrity"), plain("small", True)]

        for n, clock in ((1500, 41), (1600, 42)):
            cp = bytearray(CL)
            cp[:4] = b"CHKP"
            struct.pack_into("<HH", cp, 0x54, 3, 7)
            struct.pack_into("<II", cp, 0x58, 0xD0, 0x68)
            struct.pack_into("<Q", cp, 0x60, clock)
            struct.pack_into("<I", cp, 0x90, len(roots))
            for i, r in enumerate(roots):
                struct.pack_into("<I", cp, 0x94 + 4 * i, 0x138 + 0x68 * i)
                cp[0x138 + 0x68 * i:0x168 + 0x68 * i] = r
            self.clusters[n] = self._sign(cp, n, 0xD0)
            self.where[f"checkpoint{clock}"] = n
        sb = bytearray(CL)
        sb[:4] = b"SUPB"
        struct.pack_into("<IIII", sb, 0x70, 0xC0, 2, 0xD0, 0x68)
        struct.pack_into("<QQ", sb, 0xC0, 1500, 1600)
        for name, n in (("", 30), ("2", CONTAINERS * 1024 - 2), ("3", CONTAINERS * 1024 - 3)):
            self.clusters[n] = self._sign(bytearray(sb), n, 0xD0)
            self.where["superblock" + name] = n
        vbr = bytearray(CL)
        vbr[3:7] = b"ReFS"
        vbr[0x10:0x14] = b"FSRS"
        struct.pack_into("<QII", vbr, 0x18, CONTAINERS * 1024 * 128, 512, 128)
        vbr[0x28:0x2A] = b"\x03\x0e"
        struct.pack_into("<Q", vbr, 0x40, 64 * M)
        self.clusters[0] = bytes(vbr)
        backup = vbr[:512]
        backup[0x29] = 4          # on the real disk the backup had another minor version
        self.clusters[CONTAINERS * 1024 - 1] = bytes(CL - 512) + bytes(backup)
        return self

    @staticmethod
    def _sign(buf, n, at):
        buf[at:at + 0x68] = bytes(0x68)
        buf[at:at + 0x30] = ref(n, bytes(buf))
        return bytes(buf)


LV = """{name} {{
id = "x"
status = ["READ", "WRITE"]
segment_count = 1

segment1 {{
start_extent = 0
extent_count = {count}

{body}
}}
}}
"""


def lvm_text(lun_extents, pool_extents, tiers=1):
    linear = 'type = "striped"\nstripe_count = 1\n\nstripes = [\n"pv0", %d\n]'
    lvs = [("tp1", pool_extents, 'type = "tier-thin-pool"\nmetadata = "tp1_tmeta"\ntier_count = 2\n'
            '\ntiers = [\n"tp1_tier_0", 0,\n"tp1_tier_1", 0\n]\nchunk_size = 1024'),
           ("lv1", lun_extents, f'type = "thick"\nthin_pool = "tp1"\ndevice_id = {LUN}'),
           ("tp1_tmeta", 2, linear % 0),
           ("tp1_tier_0", pool_extents if tiers == 2 else 1,
            linear % 2 if tiers == 2 else 'type = "zero"'),
           ("tp1_tier_1", pool_extents, 'type = "flashcache"\norigin = "tp1_tier_1_fcorig"\n'
                                        'cachegroup = "CG0"\nload_dirty = 1'),
           ("tp1_tier_1_fcorig", pool_extents, linear % 2)]
    return ('vg1 {\nid = "y"\nseqno = 7\nextent_size = 8192\nphysical_volumes {\n\npv0 {\n'
            'id = "AAAAAA-AAAA-AAAA-AAAA-AAAA-AAAA-AAAAAA"\ndevice = "/dev/md1"\n'
            f'status = ["ALLOCATABLE"]\npe_start = 4096\npe_count = {pool_extents + 2}\n}}\n}}\n\n'
            'logical_volumes {\n\n'
            + "\n".join(LV.format(name=n, count=c, body=b) for n, c, b in lvs)
            + '}\n}\n# Generated by a test\ncontents = "Text Format Volume Group"\nversion = 1\n')


def signed(block, xor):
    """Put the dm-thin checksum on a metadata block."""
    return struct.pack("<I", crc32c_raw(bytes(block[4:])) ^ xor) + bytes(block[4:])


def thin_node(n, keys, vals, internal, size=8):
    cap = (MBLOCK - 32) // (8 + size) // 3 * 3
    buf = bytearray(MBLOCK)
    struct.pack_into("<IQIII", buf, 4, 1 if internal else 2, n, len(keys), cap, size)
    struct.pack_into(f"<{len(keys)}Q", buf, 32, *keys)
    for i, v in enumerate(vals):
        struct.pack_into("<Q", buf, 32 + cap * 8 + i * size, v)
    return signed(buf, NODE_XOR)


def gpt(lun_size, part_size):
    """(offset, data) of the primary and the backup GPT."""
    sectors = lun_size // 512
    table = bytearray(128 * 128)
    table[:16] = b"\xa2" * 16
    struct.pack_into("<QQ", table, 32, PART // 512, (PART + part_size) // 512 - 1)
    for lba, table_lba in ((1, 2), (sectors - 1, sectors - 33)):
        hdr = bytearray(512)
        hdr[:8] = b"EFI PART"
        struct.pack_into("<I", hdr, 12, 92)
        struct.pack_into("<QIII", hdr, 72, table_lba, 128, 128, zlib.crc32(table))
        struct.pack_into("<I", hdr, 16, zlib.crc32(hdr[:92]))
        yield lba * 512, bytes(hdr)
        yield table_lba * 512, bytes(table)


def md_super(level, data_offset, features=0, role=1):
    sb = bytearray(4096)
    struct.pack_into("<I", sb, 160, 2)                 # this is disk number 2
    struct.pack_into("<3H", sb, 256, 0, 0xFFFE, role)
    struct.pack_into("<III", sb, 0, 0xA92B4EFC, 1, features)
    struct.pack_into("<i", sb, 72, level)
    struct.pack_into("<Q", sb, 128, data_offset // 512)
    struct.pack_into("<QQ", sb, 192, 1700000000, 77)
    struct.pack_into("<I", sb, 220, 128)
    total = sum(struct.unpack("<1024I", sb))
    struct.pack_into("<I", sb, 216, (total & 0xFFFFFFFF) + (total >> 32))
    return bytes(sb)


def metadata_area(text, at, size, flags=0):
    """[(offset, data)] of an LVM metadata area that wraps around its end."""
    raw = text.encode() + b"\0"
    start = size - 1000
    hdr = struct.pack("<I16sIQQ", 0, MDA_MAGIC, 1, at, size)
    hdr += struct.pack("<QQII", start, len(raw), lvm_crc(raw), flags)
    return [(at, hdr), (at + start, raw[:1000]), (at + 512, raw[1000:])]


class Image:
    """Writes the image. ``offset`` turns a ReFS cluster into a device offset."""

    def __init__(self, path, tiers=1, data_offset=0, level=None, md_features=0, hole=False,
                 refs=None, thin=None, text=None, unmapped=(), old_text=None, discarded=(),
                 md_role=1, deep=False):
        """
        level      make it an md member: superblock 1.2, or 1.0 without a data offset
        hole       remove an extent from sparse.bin
        refs       hook for ReFS pages, see Refs
        thin       hook(keys, values) that may edit the thin mappings in place
        text       hook(text) for the LVM metadata
        unmapped   names of clusters whose pool block is not mapped
        discarded  indexes of mappings to remove after the btree keys were chosen,
                   as a discard does
        old_text   (text, flags) for an additional, first LVM metadata area
        md_role    role of this disk in the md superblock
        deep       put one more level into the thin mapping tree
        """
        self.refs = Refs(hole, refs).build()
        self.path = path
        self.base = data_offset
        part_size = CONTAINERS * 64 * M
        lun = {}

        def put(off, data):
            while data:
                block, at = divmod(off, POOL_BLOCK)
                take = min(len(data), POOL_BLOCK - at)
                lun.setdefault(block, {})[at] = data[:take]
                off += take
                data = data[take:]

        self.lun_size = PART + part_size + 16 * M
        for off, data in gpt(self.lun_size, part_size):
            put(off, data)
        for n, data in self.refs.clusters.items():
            put(PART + n * CL, data)

        order = list(range(len(lun) + 20))
        random.Random(2).shuffle(order)          # scatter the LUN over the pool
        self.blocks = {v: order[i] for i, v in enumerate(sorted(lun))}
        pool_extents = (len(order) * POOL_BLOCK + EXTENT - 1) // EXTENT
        self.pool = 2 * M + 2 * EXTENT

        gone = {(PART + self.refs.where[name] * CL) // POOL_BLOCK for name in unmapped}
        keys = sorted(set(self.blocks) - gone)
        vals = [self.blocks[k] << 24 | 5 for k in keys]
        mapped = len(keys)
        if thin:
            thin(keys, vals)
        half = len(keys) // 2
        parents = [keys[0], keys[half]]
        leaves = [(keys[:half], vals[:half]), (keys[half:], vals[half:])]
        for i in sorted(discarded, reverse=True):
            side, at = divmod(i, half) if i < 2 * half else (1, i - half)
            leaves[side] = tuple(x[:at] + x[at + 1:] for x in leaves[side])
            mapped -= 1
        sb = bytearray(MBLOCK)
        struct.pack_into("<I", sb, 4, QNAP_FLAGS)
        struct.pack_into("<QII", sb, 32, 27022010, 4, 0)
        struct.pack_into("<QQII", sb, 320, 1, 5, 1024, 16)
        tmeta = [signed(sb, SB_XOR), thin_node(1, [LUN], [2], False),
                 thin_node(2, parents, [3, 4], True),
                 thin_node(3, *leaves[0], False),
                 thin_node(4, *leaves[1], False),
                 thin_node(5, [LUN], [mapped], False, 44)]
        if deep:
            tmeta[2] = thin_node(2, parents, [6, 4], True)
            tmeta.append(thin_node(6, parents[:1], [3], True))

        self.text = lvm_text(self.lun_size // EXTENT, pool_extents, tiers)
        if text:
            self.text = text(self.text)
        areas = [(64 * K, 1 * M)]
        writes = metadata_area(self.text, *areas[0])
        if old_text:
            areas.insert(0, (64 * K + 1 * M, 512 * K))
            writes += metadata_area(old_text[0], *areas[0], old_text[1])
        label = struct.pack("<I", 32) + b"LVM2 001" + b"A" * 32 + struct.pack("<Q", 0)
        label += struct.pack("<4Q", 2 * M, 0, 0, 0)
        label += b"".join(struct.pack("<QQ", *a) for a in areas) + bytes(16)
        label += bytes(492 - len(label))
        writes.append((512, b"LABELONE" + struct.pack("<QI", 1, lvm_crc(label)) + label))
        writes += [(2 * M + i * MBLOCK, b) for i, b in enumerate(tmeta)]
        for v, chunks in lun.items():
            writes += [(self.pool + self.blocks[v] * POOL_BLOCK + off, data)
                       for off, data in chunks.items()]

        self.size = data_offset + self.pool + pool_extents * EXTENT + 64 * K
        with open(path, "wb") as f:
            f.truncate(self.size)
            for off, data in writes:
                f.seek(data_offset + off)
                f.write(data)
            if level is not None:
                f.seek(4096 if data_offset else ((self.size // 512 - 16) & ~7) * 512)
                f.write(md_super(level, data_offset, md_features, md_role))

    def offset(self, cluster):
        block, at = divmod(PART + cluster * CL, POOL_BLOCK)
        return self.base + self.pool + self.blocks[block] * POOL_BLOCK + at

    def damage(self, name, at=0x1234, data=b"\xde\xad\xbe\xef"):
        """Overwrite a few bytes of a named cluster."""
        self.poke(self.offset(self.refs.where[name]) + at, data)

    def resign(self, block, at, data):
        """Change thin pool metadata and give it a valid checksum again."""
        off = self.base + 2 * M + block * MBLOCK
        with open(self.path, "rb") as f:
            f.seek(off)
            buf = bytearray(f.read(MBLOCK))
        buf[at:at + len(data)] = data
        self.poke(off, signed(buf, NODE_XOR if block else SB_XOR))

    def poke(self, off, data):
        os.chmod(self.path, 0o644)
        with open(self.path, "r+b") as f:
            f.seek(off)
            f.write(data)


if __name__ == "__main__":
    Image(sys.argv[1])
