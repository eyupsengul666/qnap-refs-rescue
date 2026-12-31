# SPDX-License-Identifier: GPL-2.0-or-later
"""Extent map: the file list plus, for each extent, its place on the raw device.

    index.tsv     header, one line per directory or file, trailer
    extents.bin   records of <QQIIQ: cluster in file, device offset, clusters,
                  reserved, device offset of the checksums (0 = none)

    header        #refsmap1, device size, then offset and CRC64 of the ReFS
                  superblock and of the checkpoint
    line          D or F, size, mtime, incomplete (0/1), first extent, extents, path
    trailer       #end, lines, extents, CRC64 of extents.bin, CRC64 of all of
                  index.tsv before the trailer

A directory with missing entries gets an extra unreadable file called
INCOMPLETE_NAME, so that copying the directory fails instead of looking complete.
For the same reason a file of unknown size gets the size 1.

src/refsmapfs.c reads the same format. Keep the two in step.
"""
import contextlib
import os
import struct
from collections import namedtuple

from .crc import crc64
from .layers import ReadError, RescueError, understood
from .refs import BLOCK, CLUSTER, NONE, Dir, Extent

MAGIC = "#refsmap1"
END = "#end"
REC = struct.Struct("<QQIIQ")
INCOMPLETE_NAME = "INCOMPLETE-DIRECTORY"

Entry = namedtuple("Entry", "path size mtime problem first count")
Result = namedtuple("Result", "files bytes bad_files bad_dirs")


# --- writing -----------------------------------------------------------------

def _resolve(dev, off, n):
    """Device offsets behind a range. (None, n) where there are none."""
    try:
        return list(dev.resolve(off, n))
    except ReadError:  # past the end of a truncated device
        return [(None, n)]


def _single(dev, off, n):
    pieces = _resolve(dev, off, n)
    if len(pieces) != 1:
        raise RescueError("a cluster crosses a pool block; the partition is not aligned to 64K")
    return pieces[0][0]


def _records(dev, extents):
    """Split extents where the layers below are not contiguous."""
    for e in extents:
        csum = _single(dev, e.csum, 32 * e.count) if e.csum else 0
        if e.lcn is None or csum is None:
            yield e.vcn, NONE, e.count, 0, 0
            continue
        done = 0
        for target, n in _resolve(dev, e.lcn * CLUSTER, e.count * CLUSTER):
            if n % CLUSTER or (target or 0) % 512:
                raise RescueError("the partition is not aligned to 64K")
            if target is None:
                yield e.vcn + done, NONE, n // CLUSTER, 0, 0
            else:
                yield e.vcn + done, target, n // CLUSTER, 0, csum + 32 * done if csum else 0
            done += n // CLUSTER


def _disjoint(extents):
    end = 0
    for e in extents:
        if e.vcn < end:
            return False
        end = e.vcn + e.count
    return True


def _fingerprint(volume, cluster):
    target = _single(volume.dev, cluster * CLUSTER, CLUSTER)
    return f"{target}\t{crc64(volume.cluster(cluster)):016x}"


class _Writer:
    def __init__(self, index, extents):
        self.index = index
        self.extents = extents
        self.lines = self.records = 0

    def add(self, kind, path, size=0, mtime=0, problem=None, records=()):
        for rec in records:
            self.extents.write(REC.pack(*rec))
        line = (f"{kind}\t{size}\t{mtime}\t{int(problem is not None)}\t"
                f"{self.records}\t{len(records)}\t{path}\n")
        self.index.write(line.encode("utf-8", "surrogatepass"))
        self.lines += 1
        self.records += len(records)


def _write_items(out, volume, progress):
    files = total = 0
    bad_files, bad_dirs = [], []
    markers = set()
    for item in volume.walk():
        if isinstance(item, Dir):
            out.add("D", item.path, problem=item.problem)
            if item.problem:
                bad_dirs.append(item)
                marker = f"{item.path.rstrip('/')}/{INCOMPLETE_NAME}"
                markers.add(marker)
                out.add("F", marker, 1, 0, item.problem)
            continue
        if item.path in markers:  # a real file with the name of our marker
            bad_files.append(item._replace(problem="its name is used by this tool"))
            progress(files, bad_files[-1])
            continue
        # Overlapping extents cannot be served safely, so drop them all.
        records = list(_records(volume.dev, item.extents)) if _disjoint(item.extents) else []
        lost = sum(r[2] for r in records if r[1] == NONE)
        if lost and not item.problem:
            item = item._replace(problem=f"{lost} clusters have no place on this device")
        if item.problem and not item.size:  # nobody would notice that an empty file is bad
            item = item._replace(size=1)
        out.add("F", item.path, item.size, item.mtime, item.problem, records)
        files += 1
        total += item.size
        if item.problem:
            bad_files.append(item)
        progress(files, item)
    return Result(files, total, bad_files, bad_dirs)


def _read(path):
    with open(path, "rb") as f:
        return f.read()


def write(outdir, volume, root, progress=lambda n, item: None):
    """Walk ``volume`` and write its map to ``outdir``. Returns a Result."""
    os.makedirs(outdir, exist_ok=True)
    index_path, ext_path, tmp = (os.path.join(outdir, name)
                                 for name in ("index.tsv", "extents.bin", "index.tsv.tmp"))
    for path in (index_path, ext_path, tmp):
        if os.path.lexists(path):
            raise RescueError(f"{path} already exists. Choose another directory, or delete the "
                              "old map first.")
    header = (f"{MAGIC}\t{root.size}\t{_fingerprint(volume, volume.anchor)}\t"
              f"{_fingerprint(volume, volume.checkpoint)}\n")
    try:
        with open(tmp, "xb") as index, open(ext_path, "xb") as extents:
            out = _Writer(index, extents)
            index.write(header.encode())
            result = _write_items(out, volume, progress)
            index.flush()
            extents.flush()
            index.write(f"{END}\t{out.lines}\t{out.records}\t{crc64(_read(ext_path)):016x}\t"
                        f"{crc64(_read(tmp)):016x}\n".encode())
            index.flush()
            os.fsync(index.fileno())
            os.fsync(extents.fileno())
        os.rename(tmp, index_path)
    except BaseException:
        for path in (tmp, ext_path):
            with contextlib.suppress(OSError):
                os.unlink(path)
        raise
    return result


# --- reading -----------------------------------------------------------------

class Map:
    """Reader used by the ``verify`` command."""

    @understood("the extent map")
    def __init__(self, path, dev):
        self.dev = dev
        self.files, self.dirs = [], []
        index_path = os.path.join(path, "index.tsv")
        if not os.path.exists(index_path):
            raise RescueError(f"{path} does not contain a map. Create one with the map command.")
        index = _read(index_path)
        self._ext = _read(os.path.join(path, "extents.bin"))
        head, *lines, last = index.decode("utf-8", "surrogatepass").split("\n")[:-1]
        self._check_trailer(index, last, len(lines))
        self._check_device(head)
        for line in lines:
            kind, *numbers, name = line.split("\t", 6)
            entry = Entry(name, *map(int, numbers))
            (self.dirs if kind == "D" else self.files).append(entry)

    def _check_trailer(self, index, last, lines):
        end, *want = last.split("\t")
        body = index[:index.rfind(b"\n", 0, -1) + 1]
        have = [str(lines), str(len(self._ext) // REC.size),
                f"{crc64(self._ext):016x}", f"{crc64(body):016x}"]
        if end != END or index[-1:] != b"\n" or want != have:
            raise RescueError("the map is damaged or incomplete. Create it again.")

    def _check_device(self, head):
        magic, size, *marks = head.split("\t")
        if magic != MAGIC or len(marks) != 4:
            raise RescueError("this is not an extent map, or it is from another version")
        if self.dev.size != int(size):
            raise RescueError("this map was made for a different disk")
        for off, crc in (marks[:2], marks[2:]):
            if crc64(self.dev.read(int(off), CLUSTER)) != int(crc, 16):
                raise RescueError("this map was made for a different disk, or the volume has "
                                  "changed since. Create a new map.")

    def extents(self, entry):
        for i in range(entry.first, entry.first + entry.count):
            vcn, target, count, _, csum = REC.unpack_from(self._ext, i * REC.size)
            yield Extent(vcn, None if target == NONE else target, count, csum)

    def _check_cluster(self, extent, i, blocks):
        """True or False, or None if the cluster has no checksum.

        Only the first ``blocks`` 16K blocks are compared. What follows the end
        of the file is never handed out, so it does not matter.
        """
        try:
            data = self.dev.read(extent.lcn + i * CLUSTER, CLUSTER)
            if not extent.csum:
                return None
            want = struct.unpack("<4Q", self.dev.read(extent.csum + 32 * i, 32))
        except ReadError:
            return False
        return all(crc64(data[q * BLOCK:(q + 1) * BLOCK]) == want[q] for q in range(blocks))

    def check(self, entry, sample=None):
        """Check some (or all) clusters. Returns (good, bad, without checksum)."""
        need = (entry.size + CLUSTER - 1) // CLUSTER
        wanted = None if sample is None else sorted({need * i // sample for i in range(sample)}
                                                    | {need - 1})
        good = bad = plain = covered = 0
        for e in self.extents(entry):
            count = min(e.count, max(0, need - e.vcn))
            covered += count
            if wanted is None:
                picks = range(count)
            else:
                picks = [w - e.vcn for w in wanted if e.vcn <= w < e.vcn + count]
            if e.lcn is None:
                bad += len(picks)
                continue
            for i in picks:
                left = entry.size - (e.vcn + i) * CLUSTER
                ok = self._check_cluster(e, i, min(4, (left + BLOCK - 1) // BLOCK))
                good += ok is True
                bad += ok is False
                plain += ok is None
        return good, bad + need - covered, plain
