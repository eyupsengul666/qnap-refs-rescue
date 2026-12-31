# SPDX-License-Identifier: GPL-2.0-or-later
"""Just enough of ReFS 3.x to find every file and every extent.

See docs/format-notes.md for the on-disk structures. ReFS metadata pages are used
only after their CRC64 matched. Whatever cannot be read or understood is recorded
in ``damage``, and the files and directories that depend on it are marked.
"""
import struct
from collections import namedtuple

from .crc import crc64
from .layers import MALFORMED, ReadError, RescueError, probe, understood

CLUSTER = 65536
BLOCK = 16384            # unit of the integrity checksums
NONE = 0xFFFFFFFFFFFFFFFF
ROOT_DIR = 0x600
TESTED_VERSION = (3, 14)
CONTAINER = 64 << 20     # a volume ends at a multiple of this

ROOTS = ("object table", "medium allocator", "container allocator", "schema table",
         "parent-child table", "object table copy", "block refcount table",
         "container table", "container table copy", "schema table copy",
         "container index", "integrity state", "small allocator")
OBJECTS, OBJECTS2, CONTAINERS, CONTAINERS2 = 0, 5, 7, 8
PHYSICAL = {7, 8, 12}    # tables addressed without the container table

F_DELETED = 4                        # row flag
E_PLAIN, E_CHECKSUM = 0x50, 0x150    # the only extent types seen so far
KEY_ENTRY = b"\x30\0"                # directory row that describes a child
KIND_FILE, KIND_DIR = 1, 2

Ref = namedtuple("Ref", "lcn crc")
Extent = namedtuple("Extent", "vcn lcn count csum")    # csum: volume offset or 0
Damage = namedtuple("Damage", "where lcn reason")
# ``problem`` is None, or says why the item is incomplete.
Dir = namedtuple("Dir", "path problem")
File = namedtuple("File", "path size mtime extents problem")


def page_ref(buf, off=0):
    """Page reference: four LCNs, then the checksum descriptor."""
    lcn, l1, l2, l3 = struct.unpack_from("<4Q", buf, off)
    kind, csoff = buf[off + 0x22], buf[off + 0x23]
    if lcn == NONE:
        return Ref(NONE, 0)
    if l1 or l2 or l3 or kind != 2 or csoff != 8:
        raise ValueError("unsupported page reference (not a single 64K page with CRC64)")
    return Ref(lcn, struct.unpack_from("<Q", buf, off + 0x28)[0])


def page_node(buf):
    """Offset of the btree node header in a page."""
    return 0x50 + struct.unpack_from("<I", buf, 0x50)[0]


def node_level(buf, hdr):
    return buf[hdr + 12]


def node_slots(buf, hdr):
    """Offsets of the entries of the btree node whose header is at ``hdr``."""
    keys, count = struct.unpack_from("<II", buf, hdr + 16)
    if hdr + keys + 4 * count > len(buf):
        raise ValueError("node index is out of bounds")
    return [hdr + (e & 0xFFFF) for e in struct.unpack_from(f"<{count}I", buf, hdr + keys)]


def node_rows(buf, hdr):
    """[(key, value)] of a node, without the deleted rows."""
    rows = []
    for o in node_slots(buf, hdr):
        size, koff, klen, flags, voff, vlen = struct.unpack_from("<IHHHHH", buf, o)
        if o + size > len(buf) or koff + klen > size or voff + vlen > size:
            raise ValueError("row is out of bounds")
        if not flags & F_DELETED:
            rows.append((buf[o + koff:o + koff + klen], buf[o + voff:o + voff + vlen]))
    return rows


def by_vcn(extent):
    return extent.vcn


def boot_sector(dev):
    """Return (boot sector, its offset), or None if this is not a ReFS volume.

    When the first sector is gone the backup is used. It is the last sector of
    the volume. The volume ends with a whole container, the partition can be
    larger. A backup counts only if the size it gives puts it where it was found.
    """
    first = probe(dev, 0, 512)
    if first[3:7] == b"ReFS":
        return first, 0
    off = dev.size // CONTAINER * CONTAINER - 512
    if off < 512:
        return None
    buf = probe(dev, off, 512)
    sectors, sector = struct.unpack_from("<QI", buf, 0x18)
    if buf[3:7] == b"ReFS" and buf[0x10:0x14] == b"FSRS" and sectors * sector == off + 512:
        return buf, off
    return None


class Volume:
    @understood("the ReFS volume")
    def __init__(self, dev):
        self.dev = dev
        self.damage = []
        self.pages = 0
        self.containers = {}
        found = boot_sector(dev)
        if found is None:
            raise RescueError("not a ReFS volume")
        vbr, backup = found
        if backup:
            self._note("boot sector", 0, "damaged or unreadable, using the backup at the end of "
                                         "the volume. The version in it may be outdated")
        sectors, sector, per_cluster = struct.unpack_from("<QII", vbr, 0x18)
        self.version = (vbr[0x28], vbr[0x29])
        container = struct.unpack_from("<Q", vbr, 0x40)[0]
        if self.version[0] != 3:
            raise RescueError("ReFS %d.%d is not supported, only 3.x" % self.version)
        if sector * per_cluster != CLUSTER:
            raise RescueError(f"cluster size {sector * per_cluster} is not supported, only 64K")
        self.clusters = min(sectors * sector, dev.size) // CLUSTER
        self.per_container = container // CLUSTER
        if self.per_container == 0 or self.per_container & (self.per_container - 1):
            raise RescueError("unexpected container size")
        self.shift = self.per_container.bit_length()  # log2 + 1, see format notes
        self._load_checkpoint(self._load_superblock())
        self._load_containers()

    # -- pages ----------------------------------------------------------------

    def _note(self, where, lcn, reason):
        self.damage.append(Damage(where, lcn, reason))

    def cluster(self, n):
        if not 0 <= n < self.clusters:
            raise ReadError(f"cluster {n} is outside the volume")
        return self.dev.read(n * CLUSTER, CLUSTER)

    def translate(self, lcn):
        """Virtual LCN to physical cluster, or None."""
        base = self.containers.get(lcn >> self.shift)
        if base is None or lcn & self.per_container:
            return None
        return base + (lcn & (self.per_container - 1))

    def page(self, ref, where, physical=False):
        """Return (cluster, data) of a verified page, or None."""
        n = ref.lcn if physical else self.translate(ref.lcn)
        if n is None:
            self._note(where, ref.lcn, "address cannot be translated")
            return None
        try:
            buf = self.cluster(n)
        except ReadError as e:
            self._note(where, ref.lcn, str(e))
            return None
        if crc64(buf) != ref.crc:
            if buf[:4] != b"MSB+":
                reason = "not a metadata page"
            elif struct.unpack_from("<Q", buf, 0x20)[0] == ref.lcn:
                reason = "checksum mismatch, page has the right address (stale or damaged)"
            else:
                reason = "checksum mismatch, page belongs elsewhere"
            self._note(where, ref.lcn, reason)
            return None
        self.pages += 1
        return n, buf

    def leaves(self, ref, where, physical=False, depth=0):
        """Yield (cluster, data, node offset) for every leaf below ``ref``."""
        got = self.page(ref, where, physical)
        if got is None:
            return
        n, buf = got
        children = None
        try:
            if depth > 8:
                raise ValueError("btree is too deep")
            hdr = page_node(buf)
            if node_level(buf, hdr):
                children = [page_ref(value) for _, value in node_rows(buf, hdr)]
        except MALFORMED as e:
            self._note(where, ref.lcn, f"cannot parse the page: {e}")
            return
        if children is None:
            yield n, buf, hdr
            return
        for child in children:
            yield from self.leaves(child, where, physical, depth + 1)

    def rows(self, ref, where, physical=False):
        """Yield (key, value) for every row below ``ref``."""
        for n, buf, hdr in self.leaves(ref, where, physical):
            try:
                rows = node_rows(buf, hdr)
            except MALFORMED as e:
                self._note(where, n, f"cannot parse the page: {e}")
                continue
            yield from rows

    # -- volume structures ----------------------------------------------------

    def _self_checked(self, n, magic, desc, what, hint=""):
        """Read a superblock or checkpoint. They carry their own checksum."""
        try:
            buf = self.cluster(n)
        except ReadError as e:
            self._note(what, n, f"{e}{hint}")
            return None
        off, size = struct.unpack_from("<II", buf, desc)
        if buf[:4] == magic and 0x30 <= size <= len(buf) - off:
            want = struct.unpack_from("<Q", buf, off + 0x28)[0]
            if crc64(buf[:off] + bytes(size) + buf[off + size:]) == want:
                return buf
        self._note(what, n, f"checksum mismatch{hint}")
        return None

    def _load_superblock(self):
        for n in (30, self.clusters - 2, self.clusters - 3):  # the last two are backups
            sb = self._self_checked(n, b"SUPB", 0x78, "superblock")
            if sb:
                self.anchor = n
                return sb
        raise RescueError("no ReFS superblock with a valid checksum")

    def _load_checkpoint(self, sb):
        off, count = struct.unpack_from("<II", sb, 0x70)
        found = []
        for n in struct.unpack_from(f"<{min(count, 4)}Q", sb, off):
            cp = self._self_checked(n, b"CHKP", 0x58, "checkpoint",
                                    "; if this was the newer one, the latest changes are missing")
            if cp:
                found.append((struct.unpack_from("<Q", cp, 0x60)[0], n, cp))
        if not found:
            raise RescueError("no ReFS checkpoint with a valid checksum")
        self.clock, self.checkpoint, cp = max(found)
        count = struct.unpack_from("<I", cp, 0x90)[0]
        if not len(ROOTS) <= count <= 32:
            raise RescueError(f"unexpected number of root tables ({count})")
        self.roots = [page_ref(cp, o) for o in struct.unpack_from(f"<{count}I", cp, 0x94)]

    def _load_containers(self):
        for i in (CONTAINERS, CONTAINERS2):
            for _, v in self.rows(self.roots[i], ROOTS[i], True):
                number = struct.unpack_from("<Q", v)[0]
                base, length = struct.unpack_from("<QQ", v, len(v) - 16)
                if length != self.per_container or base % self.per_container:
                    raise RescueError(f"container {number:#x} has an impossible location")
                if base + length > self.clusters:  # a truncated copy of the volume
                    self._note(ROOTS[i], base, f"container {number:#x} is past the end of "
                                               "the volume")
                    continue
                if self.containers.setdefault(number, base) != base:
                    raise RescueError("the two container tables contradict each other")
        if not self.containers:
            raise RescueError("the container table cannot be read")
        if len(set(self.containers.values())) != len(self.containers):
            raise RescueError("two containers share one location")

    @understood("the object table")
    def objects(self):
        """Map object id to its row in the object table."""
        found = {}
        for i in (OBJECTS, OBJECTS2):
            for k, v in self.rows(self.roots[i], ROOTS[i]):
                found.setdefault(struct.unpack_from("<Q", k, 8)[0], v)
        return found

    def check_roots(self):
        """Verify the first page of each root table. Returns [(name, state)]."""
        result = []
        for i, name in enumerate(ROOTS):
            if self.roots[i].lcn == NONE:
                result.append((name, "absent"))
            else:
                ok = self.page(self.roots[i], name, i in PHYSICAL)
                result.append((name, "ok" if ok else "DAMAGED"))
        return result

    # -- files ----------------------------------------------------------------

    def walk(self):
        """Yield Dir and File tuples for the whole volume, parents first."""
        objects = self.objects()
        if ROOT_DIR not in objects:
            raise RescueError("the root directory is missing from the object table")
        todo, seen = [("", ROOT_DIR)], set()
        while todo:
            path, oid = todo.pop()
            before = len(self.damage)
            entries = []
            if oid in seen:
                self._note(path or "/", oid, "directory is linked twice")
            elif oid not in objects:
                self._note(path or "/", oid, "directory object is missing")
            else:
                seen.add(oid)
                try:
                    entries = list(self._entries(path, page_ref(objects[oid], 0x20)))
                except MALFORMED as e:
                    self._note(path or "/", oid, f"cannot parse the directory object: {e}")
            lost = len(self.damage) > before
            yield Dir(path or "/", "entries are missing" if lost else None)
            for kind, child, value in entries:
                if kind == KIND_DIR:
                    todo.append((child, value))
                else:
                    yield self._file(child, value)

    def _entries(self, path, ref):
        """Yield (kind, path, object id or file record) for a directory."""
        names = set()
        for key, value in self.rows(ref, path or "/"):
            if key[:2] != KEY_ENTRY:
                continue
            try:
                kind = struct.unpack_from("<H", key, 2)[0]
                name = key[4:].decode("utf-16le", "surrogatepass")
                if not name or name in names or name in (".", ".."):
                    raise ValueError(f"unexpected name {name!r}")
                if "/" in name or any(ord(c) < 32 for c in name):
                    raise ValueError(f"file name {name!r} is not supported")
                if kind == KIND_DIR:
                    value = struct.unpack_from("<Q", value, 8)[0]
                elif kind != KIND_FILE:
                    raise ValueError(f"{name!r} has the unknown type {kind:#x}")
            except MALFORMED as e:
                self._note(path or "/", 0, f"entry skipped: {e}")
                continue
            names.add(name)
            yield kind, f"{path}/{name}", value

    def _file(self, path, rec):
        size = mtime = 0
        extents = []
        try:
            mtime = struct.unpack_from("<Q", rec, 0x30)[0] // 10000000 - 11644473600
            size = struct.unpack_from("<Q", rec, 0x58)[0]
            if size >= 1 << 63:
                size = 0
                raise ValueError("impossible file size")
            problem = self._data_stream(path, rec, size, extents)
        except MALFORMED as e:
            problem = f"cannot parse the file record: {e}"
        return File(path, size, max(mtime, 0), sorted(extents, key=by_vcn), problem)

    def _data_stream(self, path, rec, size, extents):
        """Fill ``extents``. Returns a description of what is wrong, or None."""
        before = len(self.damage)
        streams = [v for k, v in node_rows(rec, struct.unpack_from("<I", rec)[0])
                   if k[12:14] == b"\x80\x00" and len(v) >= 0x90]
        if size == 0 and not streams:
            return None
        if len(streams) != 1:
            return f"{len(streams)} data streams, expected one"
        body = streams[0]
        stream_size, valid = struct.unpack_from("<QQ", body, 0x38)
        if stream_size != size:
            return f"the size is recorded as {size} and as {stream_size}"
        if valid < size:
            return "valid data length is smaller than the file"
        if size == 0:
            return None
        hdr = struct.unpack_from("<I", body)[0]
        if node_level(body, hdr) == 0:
            self._extents(body, hdr, None, extents)
        else:
            for _, value in node_rows(body, hdr):
                for n, buf, node in self.leaves(page_ref(value), path):
                    self._extents(buf, node, n * CLUSTER, extents)
        if len(self.damage) > before:
            return "part of the extent list is damaged"
        pos = 0
        for e in sorted(extents, key=by_vcn):
            if e.vcn != pos:
                return f"extent list has a hole or overlap at cluster {pos}"
            if e.lcn is None:
                return f"cluster {pos} has an address that cannot be translated"
            pos += e.count
        if pos * CLUSTER < size:
            return "extent list ends too early"
        return None

    def _extents(self, buf, hdr, page_off, out):
        """Append the extents of one leaf to ``out``, split at container boundaries."""
        for o in node_slots(buf, hdr):
            lcn, flags, size, vcn, count = struct.unpack_from("<QHHQI", buf, o)
            csum = 0
            if flags not in (E_PLAIN, E_CHECKSUM):
                raise ValueError(f"extent type {flags:#x} is not supported")
            if not 0 < count <= self.clusters or vcn >= (1 << 47) - count:
                raise ValueError("an extent has an impossible length or position")
            if flags == E_CHECKSUM:
                # A shortened extent keeps its old record size, so size may be larger.
                if size < 24 + 32 * count or o + size > len(buf):
                    raise ValueError("checksum array does not fit its extent record")
                if page_off is None:
                    raise ValueError("inline checksums are not supported")
                csum = page_off + o + 24
            done = 0
            while done < count:
                cur = lcn + done
                take = min(count - done, self.per_container - (cur & (self.per_container - 1)))
                out.append(Extent(vcn + done, self.translate(cur), take,
                                  csum + 32 * done if csum else 0))
                done += take
