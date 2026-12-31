# SPDX-License-Identifier: GPL-2.0-or-later
"""Layers, parser, map and command line, without FUSE."""
import os
import random
import re
import struct
import unittest
from unittest import mock

from helpers import BIG, EMPTY, META, SECOND, SPARSE, Base, field, on_page, run, sha, swap
from mkimage import CL, EXTENT, K, M, PART, gpt, lcn, lvm_text, md_super, node, page, ref, row

from qnaprefs import cli, crc, lvm, mapfile, refs
from qnaprefs.layers import Device, Mapped, RescueError, gpt_partitions
from qnaprefs.refs import Extent, Ref

JOB = "dir:/Backups/Job"
BIG_EXTENTS = f"extents:{BIG}/0"


def u16(text):
    return text.encode("utf-16le")


def between_leaves(keys, vals):
    """Thin hook: the last key of the first leaf belongs into the second one."""
    half = len(keys) // 2
    keys[half - 1] = keys[half] + 1


class Checksums(unittest.TestCase):
    def test_known_vectors(self):
        self.assertEqual(crc.py_crc64(b"123456789"), 0xAE8B14860A799888)
        self.assertEqual(crc.py_crc32c_raw(b"123456789") ^ 0xFFFFFFFF, 0xE3069283)

    def test_native_matches_python(self):
        self.assertTrue(crc.NATIVE, "run make first")
        for n in (0, 1, 7, 8, 9, 63, 4096, 5001):
            data = os.urandom(n)
            self.assertEqual(crc.crc64(data), crc.py_crc64(data))
            self.assertEqual(crc.crc32c_raw(data), crc.py_crc32c_raw(data))


class Layers(unittest.TestCase):
    class Memory:
        def __init__(self, data):
            self.data, self.size = data, len(data)

        def read(self, off, n):
            return self.data[off:off + n]

        def resolve(self, off, n):
            yield off, n

    def test_mapped_matches_a_plain_copy(self):
        src = self.Memory(bytes(range(1, 201)))
        m = Mapped(src, [(10, 20, 100), (30, 5, 0), (50, 10, 180)], 80)
        want = bytearray(80)
        want[10:30] = src.data[100:120]
        want[30:35] = src.data[:5]
        want[50:60] = src.data[180:190]
        for off in range(80):
            for n in range(81 - off):
                self.assertEqual(m.read(off, n), want[off:off + n])
                got = b"".join(bytes(k) if p is None else src.read(p, k)
                               for p, k in m.resolve(off, n))
                self.assertEqual(got, want[off:off + n])
        with self.assertRaises(RescueError):
            m.read(79, 2)

    def test_unaligned_layers_are_refused(self):
        """A cluster or its checksums in two pieces cannot be put into the map."""
        src = self.Memory(bytes(4 * CL))
        halves = Mapped(src, [(0, CL // 2, 2 * CL), (CL // 2, 3 * CL, 0)], 3 * CL + CL // 2)
        with self.assertRaisesRegex(RescueError, "crosses a pool block"):
            mapfile._single(halves, 0, CL)
        with self.assertRaisesRegex(RescueError, "not aligned to 64K"):
            list(mapfile._records(halves, [Extent(0, 0, 2, 0)]))
        odd = Mapped(src, [(0, 2 * CL, 100)], 2 * CL)
        self.assertEqual(mapfile._single(odd, 0, CL), 100)
        with self.assertRaisesRegex(RescueError, "not aligned to 64K"):
            list(mapfile._records(odd, [Extent(0, 0, 1, 0)]))

    def test_partition_past_the_end(self):
        notes = []
        for part_size, want in ((2 * M, [(1, PART, 2 * M)]), (8 * M, [])):
            data = bytearray(20 * M)
            for off, chunk in gpt(len(data), part_size):
                data[off:off + len(chunk)] = chunk
            self.assertEqual(gpt_partitions(self.Memory(bytes(data)), notes.append), want)
        self.assertEqual(notes, ["partition 1 reaches past the end of the device, skipped"])


class LvmText(unittest.TestCase):
    def test_parse(self):
        t = lvm.parse_text(lvm_text(10, 20))
        vg = t["vg1"]
        self.assertEqual(vg["extent_size"], 8192)
        self.assertEqual(vg["physical_volumes"]["pv0"]["status"], ["ALLOCATABLE"])
        self.assertEqual(vg["logical_volumes"]["lv1"]["segment1"]["device_id"], 4)
        self.assertEqual(t["contents"], "Text Format Volume Group")

    def test_garbage_is_an_error(self):
        for text in ("vg {", "a = ", "a b", "= 3", "vg { ^ }", "a = [", "a = 1 a = 2", "{ }"):
            with self.assertRaises(RescueError, msg=text):
                lvm.parse_text(text)


class Healthy(Base):
    def test_map_and_content(self):
        img = self.image()
        os.chmod(self.path, 0o444)
        before = sha(self.path)

        code, out = run("scan", self.path)
        self.assertEqual(code, 0, out)
        self.assertIn("ReFS 3.14 on vg1/lv1:p1", out)
        self.assertIn("SSD cache", out)
        self.assertNotIn("DAMAGED", out)
        self.assertNotIn("warning", out)

        out = self.make_map()
        self.assertIn("5 files", out)
        self.assertIn("\n0 files with problems", out)
        self.assertEqual(set(self.entries()), {BIG, META, EMPTY, SECOND, SPARSE})
        for path, data in img.refs.content.items():
            self.assertEqual(self.read(path), data, path)

        code, out = run("verify", self.path, self.map)
        self.assertEqual(code, 0, out)
        self.assertIn("5 files checked, 0 bad; clusters: 110 verified, 0 bad, 1 without", out)
        self.assertIn(f"no checksums on disk:\n  {META}\n5 files", out)
        code, out = run("verify", self.path, self.map, "--match", "*full*", "--sample", "5")
        self.assertEqual(code, 0, out)
        self.assertIn("1 files checked, 0 bad; clusters: 6 verified", out)
        self.assertEqual(sha(self.path), before, "the disk must never change")

    def test_verify_ignores_what_follows_the_end_of_a_file(self):
        img = self.image()
        self.make_map()
        last = max(n for n, data in img.refs.clusters.items()
                   if data[:12345] == img.refs.content[BIG][-12345:])
        img.poke(img.offset(last) + 3 * 16 * K + 5, b"slack")
        self.assertEqual(run("verify", self.path, self.map)[0], 0)
        img.poke(img.offset(last) + 100, b"data")
        self.assertEqual(run("verify", self.path, self.map)[0], 2)

    def test_times_and_sizes(self):
        self.image()
        self.make_map()
        e = self.entries()[BIG]
        self.assertEqual((e.size, e.mtime, e.problem), (60 * CL + 12345, 1700000000, 0))

    def test_newest_checkpoint_wins(self):
        self.image()
        vol = self.volume()
        self.assertEqual((vol.clock, vol.checkpoint), (42, 1600))

    def test_deleted_rows_are_ignored(self):
        ghost = row(b"\x30\0\x01\0" + u16("ghost"), bytes(200), flags=4)
        self.image(refs=lambda name, e: e + [ghost] if name == JOB else e)
        self.assertIn("5 files", self.make_map())

    def test_dmtable_describes_the_lun(self):
        self.image()
        code, out = run("dmtable", self.path, "lv1")
        self.assertEqual(code, 0, out)
        self.assertIn("SSD cache", out)
        self.assertIn("read as zeros", out)
        pos, lun = 0, {}
        for line in out.splitlines():
            start, n, kind, *rest = line.split()
            if kind not in ("linear", "zero") or not start.isdigit():
                continue
            self.assertEqual(int(start), pos)
            pos += int(n)
            if kind == "linear":
                lun[int(start) * 512] = int(rest[1]) * 512
        self.assertEqual(pos * 512, (self.img.lun_size // EXTENT) * EXTENT)
        start = max(s for s in lun if s <= PART)
        self.assertEqual(self.device().read(lun[start] + PART - start + 3, 4), b"ReFS")

    def test_md_members(self):
        for offset in (0, 1 * M):      # superblock 1.0 and 1.2
            with self.subTest(offset=offset):
                self.image(data_offset=offset, level=1, md_features=1)
                self.map = os.path.join(self.tmp, f"map{offset}")
                self.assertIn("last updated 2023-11-14 22:13:20 UTC, 77 events", self.make_map())
                self.assertEqual(self.read(BIG), self.img.refs.content[BIG])

    def test_bare_refs_partition(self):
        img = self.image()
        self.path = os.path.join(self.tmp, "bare.img")
        with open(self.path, "wb") as f:
            f.truncate(640 * M)
            for n, data in img.refs.clusters.items():
                f.seek(n * CL)
                f.write(data)
        self.make_map()
        self.assertEqual(self.read(BIG), img.refs.content[BIG])

    def test_lun_option(self):
        self.image()
        self.assertEqual(run("map", self.path, "-o", self.map, "--lun", "lv1")[0], 0)
        self.assertIn("found: none", self.fails("map", self.path, "-o", self.tmp, "--lun", "lv9"))

    def test_newest_lvm_metadata_wins(self):
        old = lvm_text(168, 20).replace("seqno = 7", "seqno = 3").replace("lv1", "gone")
        for flags in (0, 1):           # an old copy, and one marked as ignored
            self.image(old_text=(old.replace("seqno = 3", "seqno = 99") if flags else old, flags))
            code, out = run("scan", self.path)
            self.assertEqual(code, 0, out)
            self.assertIn("vg1/lv1:p1", out)

    def test_thin_pool_after_discards(self):
        """A discard leaves the old key in the parent node. That is not damage."""
        self.image()
        count = len(self.img.blocks)
        self.image(discarded=[count // 2, count // 2 + 1])
        code, out = run("scan", self.path)
        self.assertEqual(code, 0, out)
        self.assertNotIn("skipped", out)
        self.assertIn("ReFS 3.14", out)

    def test_thin_tree_with_three_levels(self):
        self.image(deep=True)
        self.assertIn("5 files", self.make_map())


class Damaged(Base):
    def test_data_damage_is_found(self):
        self.image().damage(f"data:{BIG}")
        self.make_map()
        code, out = run("verify", self.path, self.map, "--match", "*Job-*")
        self.assertEqual(code, 2)
        self.assertIn(f"BAD  {BIG}: 1 bad clusters", out)

    def test_damaged_extent_page_marks_only_that_file(self):
        self.image().damage(f"extents:{BIG}/1")
        out = self.make_map(expect=2)
        self.assertIn("1 files with problems", out)
        self.assertIn("1 damaged pages", out)
        self.assertNotIn("MISSING", out)
        self.assertEqual([p for p, e in self.entries().items() if e.problem], [BIG])
        code, out = run("verify", self.path, self.map)
        self.assertEqual(code, 2)
        self.assertIn("5 files checked, 1 bad", out)

    def test_hole(self):
        self.image(hole=True)
        out = self.make_map(expect=2)
        self.assertIn("extent list has a hole or overlap at cluster", out)
        code, out = run("verify", self.path, self.map, "--match", SPARSE)
        self.assertEqual(code, 2, out)
        self.assertRegex(out, r"BAD  /Backups/Job/sparse.bin: [1-9]\d* bad clusters")

    def test_stale_page_is_recognised(self):
        """A valid looking page at the right address with old content."""
        img = self.image()
        old = bytearray(img.refs.clusters[img.refs.where["schema"]])
        old[0x10] ^= 1
        img.damage("schema", 0, bytes(old))
        code, out = run("scan", self.path)
        self.assertEqual(code, 2)
        self.assertRegex(out, r"schema table +DAMAGED")
        self.assertRegex(out, r"schema table copy +ok")
        self.assertIn("stale", out)
        self.assertIn("5 files", self.make_map())     # files do not depend on it

    def test_copies_of_tables_are_used(self):
        for name in ("containers/0", "objects"):
            with self.subTest(name):
                self.image().damage(name)
                self.map = os.path.join(self.tmp, name.replace("/", "-"))
                self.assertIn("\n0 files with problems", self.make_map(expect=2))
                self.assertEqual(self.read(BIG), self.img.refs.content[BIG])

    def test_damaged_directory_is_loud(self):
        self.image().damage(JOB)
        out = self.make_map(expect=2)
        self.assertIn("/Backups/Job: checksum mismatch", out)
        self.assertIn("files are MISSING", out)
        self.assertIn("3 files", out)
        self.assertIn(f"/Backups/Job/{mapfile.INCOMPLETE_NAME}", self.entries())
        for match in ("*", "*/full.vbk"):       # even if only healthy files are selected
            code, out = run("verify", self.path, self.map, "--match", match)
            self.assertEqual(code, 2, out)
            self.assertIn("MISSING FILES in /Backups/Job", out)

    def test_every_damaged_directory_gets_a_marker(self):
        img = self.image()
        for name in ("Job", "Job-Ağ"):
            img.damage(f"dir:/Backups/{name}")
        self.assertIn("2 directories could not be read", self.make_map(expect=2))
        self.assertEqual(set(self.entries()), {f"/Backups/{name}/{mapfile.INCOMPLETE_NAME}"
                                               for name in ("Job", "Job-Ağ")})

    def test_scan_lists_damage_once(self):
        self.image().damage("containers")
        code, out = run("scan", self.path)
        self.assertEqual(code, 2, out)
        self.assertEqual(out.count("  container table: "), 1, out)

    def test_checkpoints(self):
        img = self.image()
        img.damage("checkpoint42")
        code, out = run("scan", self.path)
        self.assertEqual(code, 2)
        self.assertIn("latest changes are missing", out)
        self.assertIn("checkpoint 0x29", out)
        img.damage("checkpoint41")
        self.assertIn("no ReFS checkpoint", self.fails("scan", self.path))

    def test_scan_goes_on_after_a_bad_volume(self):
        self.image()
        dev = self.device()
        good = list(cli.find_volumes(dev, lambda m: None))
        bad = cli.Found("other", cli.window(dev, 0, 4 * M))
        with mock.patch("qnaprefs.cli.find_volumes", return_value=[bad] + good):
            code, out = run("scan", self.path)
        self.assertEqual(code, 2, out)
        self.assertIn("ReFS on other: error: not a ReFS volume", out)
        self.assertIn("ReFS 3.14 on vg1/lv1:p1", out)

    def test_dmtable_prints_all_or_nothing(self):
        img = self.image()
        os.truncate(self.path, img.size // 2)
        code, out = run("dmtable", self.path, "lv1")
        self.assertEqual(code, 1, out)
        self.assertNotIn(" linear ", out)

    def test_backup_superblock(self):
        img = self.image()
        img.damage("superblock")
        vol = self.volume()
        self.assertEqual(vol.anchor, 10238)
        self.assertEqual(vol.damage[0].where, "superblock")
        self.make_map(expect=2)
        img.damage("superblock2")
        self.assertEqual(self.volume().anchor, 10237)
        img.damage("superblock3")
        self.assertIn("no ReFS superblock with a valid checksum", self.fails("scan", self.path))

    def test_backup_boot_sector(self):
        img = self.image()
        img.poke(img.offset(0), bytes(512))
        out = self.make_map(expect=2)
        self.assertIn("boot sector: damaged or unreadable, using the backup", out)
        self.assertIn("this is 3.4", out)
        self.assertEqual(self.read(BIG), img.refs.content[BIG])
        img.poke(img.offset(10239) + CL - 512 + 0x18, b"\x01")     # now it gives another size
        self.assertIn("no ReFS volume found", self.fails("scan", self.path))

    def test_backup_boot_sector_of_a_larger_partition(self):
        """The volume ends with a container, the partition can go on."""
        backup = self.image().refs.clusters[10239][-512:]
        other = backup[:0x10] + bytes(4) + backup[0x14:]
        for i, (at, sector, found) in enumerate(((640 * M - 512, backup, True),
                                                 (640 * M - 512, other, False),
                                                 (686 * M - 512, backup, False))):
            path = os.path.join(self.tmp, f"part{i}")
            with open(path, "wb") as f:
                f.truncate(686 * M)
                f.seek(at)
                f.write(sector)
            dev = Device(path)
            self.addCleanup(dev.close)
            got = refs.boot_sector(dev)
            self.assertEqual(got and got[1], at if found else None)

    def test_endless_tree(self):
        self.image()
        vol = self.volume()
        inner = page(0, [row(b"key", ref(0, b""))], 1)
        with mock.patch.object(vol, "page", return_value=(0, inner)):
            self.assertEqual(list(vol.leaves(Ref(0, 0), "tree")), [])
        self.assertIn("btree is too deep", vol.damage[-1].reason)

    def test_backup_gpt(self):
        img = self.image()
        block = img.pool + img.blocks[0] * 512 * K
        for i, off in enumerate((512 + 40, 1024)):      # header, then table
            img.poke(block + off, b"\x77")
            self.map = os.path.join(self.tmp, f"map{i}")
            self.assertIn("using the backup", self.make_map())
            img.poke(block + off, b"\0" if off < 1024 else b"\xa2")
        img.poke(block + 1024, b"\0")
        last = divmod(img.lun_size - 512, 512 * K)
        img.poke(img.pool + img.blocks[last[0]] * 512 * K + last[1], b"\0")
        self.assertIn("no usable backup", self.fails("scan", self.path))

    def test_damaged_thin_metadata_stops(self):
        self.image().poke(2 * M + 3 * 8 * K + 100, b"\xff")
        self.assertIn("thin pool metadata is damaged (block 3)", self.fails("scan", self.path))

    def test_damaged_lvm_metadata_stops(self):
        self.image().poke(64 * K + 600, b"?")
        self.assertIn("no metadata copy with a valid checksum", self.fails("scan", self.path))
        self.image().poke(512 + 200, b"?")
        self.assertIn("label has a wrong checksum", self.fails("scan", self.path))

    def test_lost_blocks_are_a_problem(self):
        """Data without a place in the pool must not be reported as healthy."""
        self.image(unmapped=[f"data:{BIG}"])
        out = self.make_map(expect=2)
        self.assertIn("clusters have no place on this device", out)
        self.assertTrue(self.entries()[BIG].problem)
        self.assertEqual(run("verify", self.path, self.map)[0], 2)

    def test_truncated_device(self):
        img = self.image()
        os.truncate(self.path, max(img.offset(n) for n in img.refs.clusters if n >= 4096))
        out = self.make_map(expect=2)
        self.assertIn("incomplete copy?", out)
        self.assertIn("clusters have no place on this device", out)

    def test_random_damage_is_never_silent(self):
        """Either the map is unchanged, or the damage is reported."""
        self.image()
        self.make_map()

        def content():
            with open(os.path.join(self.map, "index.tsv"), "rb") as f:
                index = f.read().split(b"\n")[1:-2]
            with open(os.path.join(self.map, "extents.bin"), "rb") as f:
                return index, f.read()

        want = content()
        rng = random.Random(3)
        dev = self.device()
        metadata = [self.img.offset(n) for name, n in self.img.refs.where.items()
                    if not name.startswith("data:")]
        places = metadata + [2 * M + i * 8 * K for i in range(6)] + [0, 64 * K, 128 * K]
        for i in range(200):
            off = rng.choice(places) + rng.randrange(8 * K)
            n = rng.choice((1, 8, 512))
            old = dev.read(off, n)
            self.img.poke(off, rng.randbytes(n))
            self.map = os.path.join(self.tmp, f"fuzz{i}")
            code, out = run("map", self.path, "-o", self.map)
            self.assertNotIn("Traceback", out)
            if code == 0:
                self.assertEqual(content(), want, f"silent change, offset {off}, {n} bytes")
            self.img.poke(off, old)


class ReadErrors(Base):
    """Bad sectors are normal on a failing disk and must not stop everything."""

    def broken(self, *offsets):
        real = os.pread

        def pread(fd, n, off):
            if any(off <= bad < off + n for bad in offsets):
                raise OSError(5, "Input/output error")
            return real(fd, n, off)
        patch = mock.patch("os.pread", pread)
        patch.start()
        self.addCleanup(patch.stop)

    def at(self, name):
        return self.img.offset(self.img.refs.where[name]) + 5000

    def test_metadata_with_a_copy(self):
        self.image()
        self.broken(self.at("containers/0"), self.at("objects2"))
        out = self.make_map(expect=2)
        self.assertIn("Input/output error", out)
        self.assertIn("\n0 files with problems", out)
        self.assertEqual(self.read(BIG), self.img.refs.content[BIG])

    def test_extent_page(self):
        self.image()
        self.broken(self.at(f"extents:{BIG}/0"))
        self.assertIn("1 files with problems", self.make_map(expect=2))

    def test_newest_checkpoint(self):
        self.image()
        self.broken(self.at("checkpoint42"))
        self.assertIn("latest changes are missing", self.make_map(expect=2))

    def test_unreadable_signature_sectors(self):
        """Places that are only looked at to see what is there."""
        self.image()
        self.broken(8 * 512 + 100, (self.img.size & ~0xFFFF) - 0x10000)
        self.assertEqual(run("scan", self.path)[0], 0)

    def test_unreadable_md_superblock(self):
        """Without it nobody sees that the disk was marked as failed."""
        self.image(level=1, md_role=0xFFFE)
        self.broken((self.img.size // 512 - 16 & ~7) * 512 + 100)
        out = run("scan", self.path)[1]
        self.assertIn("an md superblock may be unreadable", out)
        self.assertIn("ReFS 3.14", out)

    def test_unreadable_gpt_header(self):
        self.image()
        self.broken(self.img.pool + self.img.blocks[0] * 512 * K + 600)
        self.assertIn("using the backup", self.make_map())

    def test_unreadable_boot_sector(self):
        self.image()
        self.broken(self.img.offset(0) + 100)
        self.assertIn("using the backup", self.make_map(expect=2))

    def test_verify_continues(self):
        self.image()
        self.make_map()
        self.broken(self.at(f"data:{BIG}"))
        code, out = run("verify", self.path, self.map)
        self.assertEqual(code, 2)
        self.assertIn("5 files checked, 1 bad; clusters: 109 verified, 1 bad", out)


class Contradictions(Base):
    """Structures with a valid checksum and content that makes no sense."""

    def test_extents(self):
        cases = {
            "extent type 0x8150 is not supported": field("<H", 8, 0x8150),
            "impossible length": field("<I", 20, 0xFFFFFFFF),
            "length or position": field("<Q", 12, 1 << 47),
            "checksum array does not fit": field("<H", 10, 24),
            "hole or overlap": field("<Q", 12, 1),
        }
        for i, (message, change) in enumerate(cases.items()):
            with self.subTest(message):
                self.image(refs=on_page(BIG_EXTENTS, change))
                self.map = os.path.join(self.tmp, f"map{i}")
                out = self.make_map(expect=2)
                self.assertIn(message, out)
                self.assertIn("1 files with problems", out)
                if "overlap" in message:
                    self.assertEqual(self.entries()[BIG].count, 0)

    def test_missing_end_of_the_extent_list(self):
        self.image(refs=lambda name, e: e[:-1] if name == f"extents:{BIG}/1" else e)
        self.assertIn("extent list ends too early", self.make_map(expect=2))

    def test_unknown_page_reference(self):
        self.image(refs=on_page(f"extents:{BIG}", swap(b"\0\0\x02\x08\x08\0", b"\0\0\x01\x08\x08\0")))
        out = self.make_map(expect=2)
        self.assertIn("unsupported page reference", out)
        self.assertIn("1 files with problems", out)

    def test_two_data_streams(self):
        self.image()
        stream = row(bytes(12) + b"\x80\0" + bytes(26), bytes(0x90))
        for streams in ([stream, stream], [row(bytes(40), bytes(0x90))]):
            problem = self.volume()._data_stream("/x", struct.pack("<I", 4) + node(streams), 5, [])
            self.assertIn("data streams, expected one", problem)

    def test_untranslatable_extent(self):
        self.image(refs=on_page(BIG_EXTENTS, field("<Q", 0, 99 << 11)))
        self.assertIn("cannot be translated", self.make_map(expect=2))

    def test_directory_entries(self):
        second = u16("second.vib")
        cases = {
            "unknown type": swap(b"\x01\0" + second, b"\x03\0" + second),
            "is not supported": swap(second, u16("second/vib")),
            "unexpected name": swap(second, u16("sparse.bin")),
            "entry skipped": lambda e: (field("<H", 6, 23)(e) if second in e else e),
        }
        for i, (message, change) in enumerate(cases.items()):
            with self.subTest(message):
                self.image(refs=on_page(JOB, change))
                self.map = os.path.join(self.tmp, f"map{i}")
                out = self.make_map(expect=2)
                self.assertIn(message, out)
                self.assertIn("files are MISSING", out)
                self.assertIn("4 files", out)

    def test_directory_loop(self):
        self.image(refs=on_page("dir:/Backups", swap(struct.pack("<Q", 0x702),
                                                     struct.pack("<Q", 0x701))))
        out = self.make_map(expect=2)
        self.assertIn("directory is linked twice", out)
        self.assertIn("files are MISSING", out)

    def test_file_records(self):
        size = struct.pack("<Q", 9 * CL)
        stream = struct.pack("<3Q", 9 * CL, 9 * CL, 9 * CL)
        cases = {
            "the size is recorded as 5 and": lambda e: e.replace(size * 2, struct.pack("<Q", 5) + size, 1),
            "valid data length": swap(stream, struct.pack("<3Q", 9 * CL, 9 * CL, 5)),
        }
        for i, (message, change) in enumerate(cases.items()):
            with self.subTest(message):
                self.image(refs=on_page(JOB, change))
                self.map = os.path.join(self.tmp, f"map{i}")
                out = self.make_map(expect=2)
                self.assertIn(message, out)
                self.assertIn("1 files with problems", out)

    def test_container_past_the_end(self):
        """As on a truncated copy: files there are lost, the rest is still found."""
        tail = struct.pack("<Q", 1024)
        change = swap(struct.pack("<Q", 5120) + tail, struct.pack("<Q", 1 << 30) + tail)
        self.image(refs=lambda name, e: [change(x) for x in e] if "containers" in name else e)
        out = self.make_map(expect=2)
        self.assertIn("is past the end of the volume", out)
        self.assertIn("5 files", out)

    def test_unknown_reference_in_the_object_table(self):
        """An object that is not needed must not stop the directories."""
        extra = row(struct.pack("<QQ", 0, 0x999), bytes(0x20) + b"\x01" * 0x30 + bytes(32))
        self.image(refs=lambda name, e: e + [extra] if name in ("objects", "objects2") else e)
        self.assertIn("5 files", self.make_map())

    def test_impossible_file_size(self):
        size = struct.pack("<Q", 9 * CL)
        self.image(refs=on_page(JOB, lambda e: e.replace(size * 2, b"\xff" * 8 + size, 1)))
        out = self.make_map(expect=2)
        self.assertIn("impossible file size", out)
        self.assertEqual(self.entries()[SECOND].size, 1)     # so that reading it fails

    def test_file_named_like_the_marker(self):
        name = mapfile.INCOMPLETE_NAME
        second = u16("second.vib")

        def change(entry):
            if second in entry:
                return row(b"\x30\0\x01\0" + u16(name), entry[entry.index(second) + 24:])
            return entry.replace(b"\x01\0" + u16("sparse.bin"), b"\x07\0" + u16("sparse.bin"))
        self.image(refs=on_page(JOB, change))
        out = self.make_map(expect=2)
        self.assertIn("its name is used by this tool", out)
        self.assertEqual(self.entries()[f"/Backups/Job/{name}"].size, 1)

    def test_container_tables(self):
        def move(tables, old, new):
            tail = struct.pack("<Q", 1024)
            change = swap(struct.pack("<Q", old) + tail, struct.pack("<Q", new) + tail)
            return lambda name, e: ([change(x) for x in e]
                                    if name.split("/")[0] in tables else e)

        both = ("containers", "containers2")
        for message, hook in (("impossible location", move(both, 5120, 5121)),
                              ("share one location", move(both, 5120, 6144)),
                              ("contradict each other", move(both[1:], 5120, 6144))):
            with self.subTest(message):
                self.image(refs=hook)
                self.assertIn(message, self.fails("scan", self.path))


class Refused(Base):
    def test_map_of_another_or_changed_disk(self):
        img = self.image()
        self.make_map()
        self.assertEqual(run("verify", self.path, self.map)[0], 0)
        for cluster in (30, 1600):
            off = img.offset(cluster) + 0x2000
            img.poke(off, b"changed")
            self.assertIn("has changed since", self.fails("verify", self.path, self.map))
            img.poke(off, bytes(7))
        os.truncate(self.path, img.size + 512)
        self.assertIn("different disk", self.fails("verify", self.path, self.map))

    def test_damaged_map(self):
        self.image()

        def drop_line(data):
            lines = data.split(b"\n")
            return b"\n".join(lines[:3] + lines[4:])

        cases = [("index.tsv", lambda d: d[:d.index(b"\n", 200) + 1]),
                 ("index.tsv", lambda d: d[:-30]), ("index.tsv", drop_line),
                 ("index.tsv", lambda d: b""), ("index.tsv", lambda d: d.replace(b"full", b"fool")),
                 ("extents.bin", lambda d: d[:-32]), ("extents.bin", lambda d: d[32:] + d[:32])]
        for i, (name, change) in enumerate(cases):
            with self.subTest(i):
                self.map = os.path.join(self.tmp, f"map{i}")
                self.make_map()
                self.patch_map(name, change)
                self.fails("verify", self.path, self.map)

    def test_existing_files_are_kept(self):
        self.image()
        self.make_map()
        self.assertIn("already exists", self.fails("map", self.path, "-o", self.map))
        os.unlink(os.path.join(self.map, "index.tsv"))
        self.assertIn("already exists", self.fails("map", self.path, "-o", self.map))

    def test_no_partial_map_is_left(self):
        self.image()
        with mock.patch("qnaprefs.mapfile._records", side_effect=RescueError("stop")):
            self.fails("map", self.path, "-o", self.map)
        self.assertEqual(os.listdir(self.map), [])
        self.make_map()

    def test_verify_without_a_match(self):
        self.image()
        self.make_map()
        self.assertIn("no file matches",
                      self.fails("verify", self.path, self.map, "--match", "full.vbk"))
        self.assertIn("does not contain a map", self.fails("verify", self.path, self.tmp))

    def test_md(self):
        for level, features, message in ((5, 0, "RAID5"), (-1, 0, "a linear array"),
                                         (1, 2, "being rebuilt")):
            self.image(data_offset=1 * M, level=level, md_features=features)
            for args in (("scan", self.path), ("dmtable", self.path, "lv1"),
                         ("map", self.path, "-o", self.map)):
                self.assertIn(message, self.fails(*args))
        self.img.poke(4096 + 196, b"\x55")
        self.assertIn("md superblock has a wrong checksum", self.fails("scan", self.path))
        self.image(level=None).poke((self.img.size & ~0xFFFF) - 0x10000,
                                    md_super(1, 0)[:4] + bytes(4))
        self.assertIn("old (0.90)", self.fails("scan", self.path))

    def test_md_roles(self):
        self.image(level=1, md_role=0xFFFF)
        self.assertIn("was a spare", self.fails("scan", self.path))
        self.image(level=1, md_role=0xFFFE)
        code, out = run("scan", self.path)
        self.assertEqual(code, 0, out)
        self.assertIn("marked as failed", out)
        self.image(level=1)
        self.assertNotIn("marked as failed", run("scan", self.path)[1])

    def test_cache_origin_too_small(self):
        def shrink(text):
            head, tail = text.split("tp1_tier_1_fcorig {")
            return (head + "tp1_tier_1_fcorig {"
                    + re.sub(r"extent_count = \d+", "extent_count = 1", tail, count=1))
        self.image(text=shrink)
        self.assertIn("the origin of tp1_tier_1 is too small",
                      self.fails("map", self.path, "-o", self.map))

    def test_lvm_layouts(self):
        cases = [
            ('type = "thick"', 'type = "encrypted"', "'encrypted' is not supported"),
            ('type = "thick"', 'type = "thick"\nexternal_origin = "x"', "external origin"),
            ("stripe_count = 1", "stripe_count = 2", "is not supported"),
            ('"pv0", 2', '"pv1", 2', "needs another disk"),
            ("start_extent = 0", "start_extent = 1", "gap or an overlap"),
            ("chunk_size = 1024", "chunk_size = 2048", "block size"),
            ('origin = "tp1_tier_1_fcorig"', 'origin = "tp1_tier_1"', "cannot make sense"),
            ('metadata = "tp1_tmeta"', 'metadata = "tp1_tier_0"', "no metadata"),
            ("device_id = 4", "", "cannot make sense"),
            ("device_id = 4", "device_id = 5", "is not in the pool"),
            ("segment_count = 1", "segment_count = 2", "cannot make sense"),
            ("AAAAAA-AAAA", "BBBBBB-AAAA", "does not list this disk"),
        ]
        for old, new, message in cases:
            with self.subTest(new):
                self.image(text=lambda t: t.replace(old, new))
                self.assertIn(old, lvm_text(1, 1))
                self.assertIn(message, self.fails("map", self.path, "-o", self.map))

    def test_tiered_pool(self):
        self.image(tiers=2)
        self.assertIn("Qtier", self.fails("scan", self.path))

    def test_lun_that_cannot_be_opened(self):
        """The wrong LUN must not be used just because it is the only readable one."""
        other = """logical_volumes {
            lv0 { segment_count = 1 segment1 { start_extent = 0 extent_count = 1
                  type = "thick" thin_pool = "tp1" device_id = 9 } }
        """
        self.image(text=lambda t: t.replace("logical_volumes {\n", other))
        self.assertIn("vg1/lv0 could not be opened", self.fails("map", self.path, "-o", self.map))
        self.assertEqual(run("scan", self.path)[0], 2)
        self.assertEqual(run("map", self.path, "-o", self.map, "--lun", "lv1")[0], 0)

    def test_two_volumes(self):
        self.image()
        dev = self.device()
        found = [cli.Found("a", dev), cli.Found("b", dev)]
        with mock.patch("qnaprefs.cli.find_volumes", return_value=found):
            self.assertIn("found: a, b", self.fails("map", self.path, "-o", self.map))

    def test_thin_mappings(self):
        def twice(keys, vals):
            vals[1] = vals[0]

        def unsorted(keys, vals):
            keys[0], keys[1] = keys[1], keys[0]

        def missing(keys, vals):
            del keys[5], vals[5]

        def outside(keys, vals):
            vals[0] = 10**6 << 24

        for hook, message in ((twice, "pool block twice"), (unsorted, "is not sorted"),
                              (between_leaves, "does not belong to its parent"),
                              (missing, "number of mapped"), (outside, "outside the pool")):
            with self.subTest(message):
                self.image(thin=hook)
                self.assertIn(message, self.fails("scan", self.path))

    def test_damaged_thin_tree_with_three_levels(self):
        self.image(deep=True, thin=between_leaves)
        self.assertIn("does not belong to its parent", self.fails("scan", self.path))
        loop = 32 + 510 * 8                       # the first value of a node
        self.image(deep=True).resign(6, loop, struct.pack("<Q", 6))
        self.assertIn("thin pool btree is too deep", self.fails("scan", self.path))

    def test_thin_headers(self):
        for block, at, value, message in ((0, 40, 9, "version 9"), (0, 4, 4, "flags 0x4"),
                                          (0, 360, 1, "incompatible features 0x1"),
                                          (2, 32, 1, "does not belong to its parent"),
                                          (2, 40, 0, "is not sorted"),
                                          (3, 8, 9, "makes no sense"),
                                          (3, 4, 3, "makes no sense")):
            with self.subTest(message):
                self.image().resign(block, at, struct.pack("<I", value))
                self.assertIn(message, self.fails("scan", self.path))
        self.image().resign(0, 4, struct.pack("<I", 0xC0000001))
        self.assertIn("needing a check", self.make_map())

    def test_other_cluster_size_and_version(self):
        img = self.image()
        img.poke(img.offset(0) + 0x28, b"\x03\x07")
        self.assertIn("only tested with ReFS 3.14", self.make_map())
        img.poke(img.offset(0) + 0x24, struct.pack("<I", 8))
        self.assertIn("cluster size 4096", self.fails("scan", self.path))
        img.poke(img.offset(0) + 0x28, b"\x01\x02")
        self.assertIn("ReFS 1.2", self.fails("scan", self.path))

    def test_nothing_there(self):
        with open(self.path, "wb") as f:
            f.truncate(8 * M)
        self.assertIn("no ReFS volume found", self.fails("scan", self.path))
        self.assertIn("No such file", self.fails("scan", self.path + "x"))

    def test_untranslatable_addresses(self):
        self.image()
        vol = self.volume()
        self.assertEqual(vol.translate(lcn(5000)), 5000)
        self.assertIsNone(vol.translate(lcn(5000) | 1024))
        self.assertIsNone(vol.translate(99 << 11))

    def test_device_is_opened_read_only(self):
        self.image()
        dev = Device(self.path)
        self.addCleanup(dev.close)
        with self.assertRaises(OSError):
            os.write(dev.fd, b"x")


if __name__ == "__main__":
    unittest.main()
