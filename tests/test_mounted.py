# SPDX-License-Identifier: GPL-2.0-or-later
"""refsmapfs and verified-copy.sh on a real FUSE mount."""
import errno
import os
import shutil
import signal
import struct
import subprocess
import time
import unittest

from helpers import BIG, META, ROOT, SECOND, SPARSE, Base, need, on_page, run, sha
from mkimage import CL, M

from qnaprefs.crc import crc64
from qnaprefs.mapfile import INCOMPLETE_NAME

FUSE = os.path.join(ROOT, os.environ.get("REFSMAPFS", "build/refsmapfs"))
COPY = os.path.join(ROOT, "tools", "verified-copy.sh")


class MountBase(Base):
    def mount(self, *options):
        self.mnt = os.path.join(self.tmp, "mnt")
        os.makedirs(self.mnt, exist_ok=True)
        self.log = open(os.path.join(self.tmp, "log"), "w+")
        self.proc = subprocess.Popen([FUSE, self.path, self.map, self.mnt, "-f", *options],
                                     stderr=self.log)
        self.addCleanup(self.unmount)
        for _ in range(200):
            if os.path.ismount(self.mnt) or self.proc.poll() is not None:
                break
            time.sleep(0.05)

    def unmount(self):
        if self.proc.poll() is None:
            subprocess.run(["fusermount3", "-u", self.mnt], stderr=subprocess.DEVNULL)
        self.proc.wait(10)
        self.messages()
        self.log.close()

    def messages(self):
        if not self.log.closed:
            self.log.seek(0)
            self.output = self.log.read()
            self.assertNotIn("Sanitizer", self.output)
            self.assertNotIn("runtime error", self.output)
        return self.output

    def prepare(self, *damage, options=(), **kw):
        self.image(**kw)
        for name in damage:
            self.img.damage(name)
        run("map", self.path, "-o", self.map)
        self.mount(*options)
        self.assertTrue(os.path.ismount(self.mnt), self.messages())

    def assert_unreadable(self, path, off=0):
        fd = os.open(self.mnt + path, os.O_RDONLY)
        try:
            with self.assertRaises(OSError) as e:
                os.pread(fd, 4096, off)
            self.assertEqual(e.exception.errno, errno.EIO)
        finally:
            os.close(fd)


@need(os.path.exists(FUSE) and os.access("/dev/fuse", os.W_OK) and shutil.which("fusermount3"),
      "FUSE")
class Mounted(MountBase):
    def test_files(self):
        self.prepare()
        self.assertEqual(os.listdir(self.mnt), ["Backups"])
        self.assertEqual(sorted(os.listdir(self.mnt + "/Backups")), ["Job", "Job-Ağ"])
        self.assertEqual(sorted(os.listdir(self.mnt + "/Backups/Job")), ["second.vib", "sparse.bin"])
        self.assertEqual(sorted(os.listdir(self.mnt + "/Backups/Job-Ağ")),
                         ["empty.txt", "full.vbk", "job.vbm"])
        for path, data in self.img.refs.content.items():
            with open(self.mnt + path, "rb") as f:
                self.assertEqual(f.read(), data, path)
        self.assertEqual(os.stat(self.mnt + BIG).st_mtime, 1700000000)
        self.assertNotIn("refsmapfs:", self.messages())

    def test_tools_see_every_directory(self):
        """find trusts link counts and entry types."""
        self.prepare()
        out = subprocess.run(["find", self.mnt, "-type", "f"], capture_output=True, text=True)
        self.assertEqual(len(out.stdout.splitlines()), 5)
        self.assertEqual(os.stat(self.mnt).st_nlink, 1)
        with os.scandir(self.mnt + "/Backups") as it:
            self.assertTrue(all(e.is_dir(follow_symlinks=False) for e in it))

    def test_odd_offsets(self):
        self.prepare()
        data = self.img.refs.content[BIG]
        fd = os.open(self.mnt + BIG, os.O_RDONLY)
        self.addCleanup(os.close, fd)
        for off, n in ((1, 1), (16383, 2), (65535, 70000), (len(data) - 5, 100),
                       (len(data), 10), (1234567, 333333)):
            self.assertEqual(os.pread(fd, n, off), data[off:off + n])

    def test_read_only(self):
        before = None
        for options in ((), ("-o", "rw")):
            self.prepare(options=options)
            before = before or sha(self.path)
            for attempt in (lambda: open(self.mnt + BIG, "r+b"),
                            lambda: open(self.mnt + "/new", "w"),
                            lambda: os.unlink(self.mnt + BIG),
                            lambda: os.mkdir(self.mnt + "/dir")):
                with self.assertRaises(OSError) as e:
                    attempt()
                self.assertIn(e.exception.errno, (errno.EROFS, errno.EACCES))
            self.assertEqual(sha(self.path), before)
            self.unmount()
            shutil.rmtree(self.map)

    def test_disk_is_opened_read_only(self):
        self.prepare()
        proc = f"/proc/{self.proc.pid}"
        fds = [fd for fd in os.listdir(proc + "/fd")
               if os.path.realpath(f"{proc}/fd/{fd}") == os.path.realpath(self.path)]
        self.assertEqual(len(fds), 1)
        with open(f"{proc}/fdinfo/{fds[0]}") as f:
            flags = next(int(line.split()[1], 8) for line in f if line.startswith("flags"))
        self.assertEqual(flags & os.O_ACCMODE, os.O_RDONLY)

    def test_bad_block_gives_eio(self):
        self.prepare(f"data:{BIG}")
        for _ in range(3):
            self.assert_unreadable(BIG)
        data = self.img.refs.content[BIG]
        with open(self.mnt + BIG, "rb") as f:
            f.seek(3 * M)
            self.assertEqual(f.read(4096), data[3 * M:3 * M + 4096])
        self.assertEqual(self.messages().count("full.vbk: checksum mismatch at 0"), 1)

    def test_hole_gives_eio_not_zeros(self):
        self.prepare(hole=True)
        with self.assertRaises(OSError) as e:
            with open(self.mnt + SPARSE, "rb") as f:
                f.read()
        self.assertEqual(e.exception.errno, errno.EIO)
        self.assertIn("sparse.bin: incomplete", self.messages())

    def test_lost_block_gives_eio(self):
        self.prepare(unmapped=[f"data:{BIG}"])
        self.assert_unreadable(BIG)
        self.assertIn("is unknown", self.messages())

    def test_vanished_data_gives_eio(self):
        self.prepare()
        os.truncate(self.path, 3 * M)      # everything but the LVM metadata is gone
        self.assert_unreadable(BIG)
        self.assertIn("device offset", self.messages())

    def test_incomplete_directory(self):
        self.prepare("dir:/Backups/Job")
        self.assertEqual(os.listdir(self.mnt + "/Backups/Job"), [INCOMPLETE_NAME])
        self.assert_unreadable(f"/Backups/Job/{INCOMPLETE_NAME}")
        self.assertIn("/Backups/Job: incomplete, files are missing here", self.messages())

    def test_two_incomplete_directories(self):
        self.prepare("dir:/Backups/Job", "dir:/Backups/Job-Ağ")
        for name in ("Job", "Job-Ağ"):
            self.assertEqual(os.listdir(f"{self.mnt}/Backups/{name}"), [INCOMPLETE_NAME])
            self.assert_unreadable(f"/Backups/{name}/{INCOMPLETE_NAME}")


@need(os.path.exists(FUSE), "refsmapfs")
class MapFormat(MountBase):
    """Maps that refsmapfs has to refuse before it mounts anything."""

    def setUp(self):
        super().setUp()
        self.image()
        self.make_map()

    def refuse(self, message):
        self.mount()
        self.assertEqual(self.proc.wait(5), 1)
        self.assertIn(message, self.messages())
        self.log.close()

    def patch_index(self, change):
        """Edit the index and give it a valid trailer."""
        def patch(data):
            body, _, trailer = data[:-1].rpartition(b"\n")
            body = change(body + b"\n")
            fields = trailer.split(b"\t")
            fields[1] = b"%d" % (body.count(b"\n") - 1)
            fields[4] = b"%016x" % crc64(body)
            return body + b"\t".join(fields) + b"\n"
        self.patch_map("index.tsv", patch)

    def test_other_disk(self):
        self.img.poke(self.img.offset(30) + 0x50, b"other volume")
        self.refuse("different disk")

    def test_changed_volume(self):
        self.img.poke(self.img.offset(1600) + 0x2000, b"new")
        self.refuse("has changed since")

    def test_other_size(self):
        os.truncate(self.path, self.img.size + 512)
        self.refuse("different disk")

    def test_truncated_index(self):
        self.patch_map("index.tsv", lambda d: d[:d.index(b"\n", 200) + 1])
        self.refuse("damaged or incomplete")

    def test_empty_index(self):
        self.patch_map("index.tsv", lambda d: b"")
        self.refuse("damaged or incomplete")

    def test_changed_name(self):
        self.patch_map("index.tsv", lambda d: d.replace(b"full", b"fool"))
        self.refuse("damaged or incomplete")

    def test_mixed_up_extents(self):
        self.patch_map("extents.bin", lambda d: d[32:] + d[:32])
        self.refuse("does not belong to index.tsv")

    def test_impossible_entries(self):
        name = b"\t" + META.encode()
        for change, message in (
                (lambda d: d.replace(name, b"\t" + BIG.encode()), "lists a path twice"),
                (lambda d: d.replace(b"\nF\t", b"\nX\t", 1), "impossible entry"),
                (lambda d: d.replace(b"\nF\t", b"\nF\t-", 1), "impossible entry"),
                (lambda d: d.replace(b"#refsmap1", b"#refsmap0"), "another version"),
                (lambda d: d.replace(b"\t/\n", b"\t/x\n"), "no root directory")):
            with self.subTest(message):
                shutil.rmtree(self.map)
                self.make_map()
                self.patch_index(change)
                self.refuse(message)


@need(os.path.exists(FUSE) and os.access("/dev/fuse", os.W_OK) and shutil.which("fusermount3")
      and shutil.which("rsync"), "FUSE or rsync")
class Copy(MountBase):
    def setUp(self):
        super().setUp()
        self.out = os.path.join(self.tmp, "out")
        os.mkdir(self.out)
        self.target = self.out + "/Job-Ağ/full.vbk"
        self.part = self.target + ".unverified"

    def copy(self, *sources, expect=0, dest=None, env=None):
        r = subprocess.run(["bash", COPY, dest or self.out, *sources],
                           capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, expect, r.stdout + r.stderr)
        self.assertEqual("ALL OK" in r.stdout, expect == 0)
        return r.stdout + r.stderr

    def assert_copied(self):
        with open(self.target, "rb") as f:
            self.assertEqual(f.read(), self.img.refs.content[BIG])
        self.assertFalse(os.path.exists(self.part))

    def test_whole_mount(self):
        self.prepare()
        self.assertIn("ALL OK, 5 files", self.copy(self.mnt))
        for path, data in self.img.refs.content.items():
            with open(f"{self.out}/mnt{path}", "rb") as f:
                self.assertEqual(f.read(), data)

    def test_interrupted_and_damaged_copies(self):
        self.prepare()
        job = self.mnt + "/Backups/Job-Ağ"
        self.copy(job)
        self.assert_copied()
        self.assertIn("full.vbk (was already there)", self.copy(job + "/"))

        os.rename(self.target, self.part)
        os.truncate(self.part, 1000000)            # interrupted copy
        self.copy(job)
        self.assert_copied()

        os.rename(self.target, self.part)
        with open(self.part, "r+b") as f:          # silent damage on the target
            f.seek(500000)
            f.write(b"oops")
        self.assertIn("copying the differences again", self.copy(job))
        self.assert_copied()

    def test_finished_copies_survive_a_failing_source(self):
        self.prepare()
        job = self.mnt + "/Backups/Job-Ağ"
        self.copy(job)
        self.unmount()
        self.img.damage(f"data:{BIG}")
        self.mount()
        self.assertIn("could not be compared", self.copy(job, expect=1))
        self.assert_copied()

    def test_unreadable_files_do_not_get_their_name(self):
        self.prepare(f"data:{BIG}")
        self.assertIn("incomplete data is in", self.copy(self.mnt + BIG, expect=1))
        self.assertFalse(os.path.exists(self.out + "/full.vbk"))

    def test_failed_comparison(self):
        """A copy that never matches stays .unverified."""
        self.prepare()
        tools = os.path.join(self.tmp, "bin")
        os.mkdir(tools)
        with open(tools + "/cmp", "w") as f:
            f.write("#!/bin/sh\nexit 1\n")
        os.chmod(tools + "/cmp", 0o755)
        env = dict(os.environ, PATH=tools + ":" + os.environ["PATH"])
        self.assertIn("not verified", self.copy(self.mnt + BIG, expect=1, env=env))
        self.assertEqual(sorted(os.listdir(self.out)), ["full.vbk.unverified", "verified-copy.log"])

    def test_broken_tools_are_noticed(self):
        self.prepare()
        tools = os.path.join(self.tmp, "bin")
        os.mkdir(tools)
        for name, message in (("sort", "cannot sort the file list"), ("mv", "cannot rename")):
            with open(f"{tools}/{name}", "w") as f:
                f.write("#!/bin/sh\nexit 1\n")
            os.chmod(f"{tools}/{name}", 0o755)
            env = dict(os.environ, PATH=tools + ":" + os.environ["PATH"])
            self.assertIn(message, self.copy(self.mnt + META, expect=1, env=env))
            os.unlink(f"{tools}/{name}")

    def test_other_files_are_not_touched(self):
        self.prepare()
        os.mkdir(self.out + "/Job-Ağ")
        for content in (b"mine", bytes(len(self.img.refs.content[BIG]))):
            with open(self.target, "wb") as f:
                f.write(content)
            self.assertIn("a different file is already there",
                          self.copy(self.mnt + "/Backups/Job-Ağ", expect=1))
            with open(self.target, "rb") as f:
                self.assertEqual(f.read(), content)

    def test_incomplete_directory_fails(self):
        self.prepare("dir:/Backups/Job")
        self.copy(self.mnt + "/Backups/Job", expect=1)

    def test_file_of_unknown_size_fails(self):
        """It must not end up as an empty file that counts as copied."""
        size = struct.pack("<Q", 9 * CL)
        self.prepare(refs=on_page("dir:/Backups/Job",
                                  lambda e: e.replace(size * 2, b"\xff" * 8 + size, 1)))
        self.copy(self.mnt + SECOND, expect=1)
        self.assertFalse(os.path.exists(self.out + "/second.vib"))

    def test_nothing_to_copy(self):
        self.prepare()
        empty = os.path.join(self.tmp, "empty")
        os.mkdir(empty)
        self.assertIn("Is it mounted?", self.copy(empty, expect=1))
        self.assertIn("no such file", self.copy(empty + "/x", expect=1))
        self.assertIn("Is the disk mounted?",
                      self.copy(self.mnt, expect=2, dest=self.out + "/missing"))
        self.assertIn("contains the destination", self.copy(self.tmp, expect=1))

    def test_interrupt_stops_the_script(self):
        self.prepare()
        tools = os.path.join(self.tmp, "bin")
        started = os.path.join(self.tmp, "started")
        os.mkdir(tools)
        with open(tools + "/rsync", "w") as f:     # a copy that takes long
            f.write(f"#!/bin/sh\ntouch '{started}'\nexec sleep 30\n")
        os.chmod(tools + "/rsync", 0o755)
        env = dict(os.environ, PATH=tools + ":" + os.environ["PATH"])
        p = subprocess.Popen(["bash", COPY, self.out, self.mnt], stdout=subprocess.PIPE, env=env,
                             stderr=subprocess.STDOUT, text=True, start_new_session=True)
        for _ in range(100):
            if os.path.exists(started):
                break
            time.sleep(0.1)
        # Not SIGINT: a test run in the background starts with that one ignored.
        os.killpg(p.pid, signal.SIGTERM)
        out = p.communicate(timeout=20)[0]
        self.assertEqual(p.returncode, 1, out)
        self.assertIn("INTERRUPTED", out)
        self.assertNotIn("ALL OK", out)
        copied = [n for _, _, names in os.walk(self.out) for n in names]
        self.assertEqual(copied, ["verified-copy.log"])


if __name__ == "__main__":
    unittest.main()
