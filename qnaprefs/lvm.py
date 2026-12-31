# SPDX-License-Identifier: GPL-2.0-or-later
"""LVM2 text metadata, including the segment types QNAP added.

The stock lvm2 tools reject a QNAP volume group because of the segment types
"tier-thin-pool", "flashcache" and "thick", so we read the metadata ourselves.
"""
import re
import struct
import zlib

from .layers import Mapped, ReadError, RescueError, probe, understood
from .thin import ThinPool

MDA_MAGIC = b" LVM2 x[5A%r0N*>"
CRC_INIT = 0xF597A6CF
AREA_IGNORED = 1

TOKEN = re.compile(r'\s+|#[^\n]*|("(?:[^"\\]|\\.)*")|([A-Za-z0-9_.+-]+)|([{}\[\]=,])')

metadata_code = understood("the LVM metadata")


def lvm_crc(data):
    return zlib.crc32(data, CRC_INIT ^ 0xFFFFFFFF) ^ 0xFFFFFFFF


@metadata_code
def parse_text(text):
    tokens = []
    pos = 0
    while pos < len(text):
        m = TOKEN.match(text, pos)
        if not m:
            raise RescueError(f"cannot parse LVM metadata near {text[pos:pos + 30]!r}")
        pos = m.end()
        if m.group(1):
            tokens.append(("str", m.group(1)[1:-1]))
        elif m.group(2):
            tokens.append(("word", m.group(2)))
        elif m.group(3):
            tokens.append((m.group(3), None))
    tokens.append(("eof", None))
    i = 0

    def value():
        nonlocal i
        kind, text = tokens[i]
        i += 1
        if kind == "[":
            items = []
            while tokens[i][0] != "]":
                if tokens[i][0] == ",":
                    i += 1
                else:
                    items.append(value())
            i += 1
            return items
        if kind == "word":
            return int(text) if re.fullmatch(r"-?\d+", text) else text
        if kind == "str":
            return text
        raise RescueError("unexpected token in LVM metadata")

    def section(end):
        nonlocal i
        out = {}
        while tokens[i][0] != end:
            name = tokens[i][1]
            kind = tokens[i + 1][0] if i + 1 < len(tokens) else "eof"
            i += 2
            if name is None or name in out:
                raise RescueError("unexpected token in LVM metadata")
            if kind == "{":
                out[name] = section("}")
            elif kind == "=":
                out[name] = value()
            else:
                raise RescueError("unexpected token in LVM metadata")
        i += 1
        return out

    return section("eof")


def _volume_group(text):
    for name, body in parse_text(text).items():
        if isinstance(body, dict) and "physical_volumes" in body:
            return name, body
    raise RescueError("no volume group in the LVM metadata")


def _metadata_areas(label):
    """[(offset, size)] from the PV header in the label sector."""
    pos = struct.unpack_from("<I", label, 20)[0] + 40
    lists = []
    for _ in range(2):  # data areas, then metadata areas
        areas = []
        while True:
            off, size = struct.unpack_from("<QQ", label, pos)
            pos += 16
            if off == 0:
                break
            areas.append((off, size))
        lists.append(areas)
    return lists[1]


def _area_text(dev, off, size):
    """The metadata text of one area, or None if it has no valid one."""
    hdr = dev.read(off, 512)
    if hdr[4:20] != MDA_MAGIC:
        return None
    start, length, crc, flags = struct.unpack_from("<QQII", hdr, 40)
    if flags & AREA_IGNORED or not 512 <= start < size or not 0 < length <= size - 512:
        return None
    first = min(length, size - start)
    raw = dev.read(off + start, first)
    if first < length:  # the area is circular
        raw += dev.read(off + 512, length - first)
    return raw.rstrip(b"\0").decode("utf-8", "replace") if lvm_crc(raw) == crc else None


@metadata_code
def open_group(dev):
    """Return the VolumeGroup that ``dev`` belongs to, or None if it is not a PV."""
    for sector in range(4):
        label = probe(dev, sector * 512, 512)
        if label[:8] == b"LABELONE" and label[24:32] == b"LVM2 001":
            break
    else:
        return None
    if struct.unpack_from("<I", label, 16)[0] != lvm_crc(label[20:]):
        raise RescueError("the LVM label has a wrong checksum")
    pos = struct.unpack_from("<I", label, 20)[0]
    uuid = label[pos:pos + 32].decode("ascii", "replace")
    newest = None
    for off, size in _metadata_areas(label):
        try:
            text = _area_text(dev, off, size)
        except ReadError:
            continue  # another copy may be fine
        if text is not None:
            name, body = _volume_group(text)
            if newest is None or body["seqno"] > newest[1]["seqno"]:
                newest = name, body
    if newest is None:
        raise RescueError("found an LVM label but no metadata copy with a valid checksum")
    return VolumeGroup(dev, uuid, *newest)


class VolumeGroup:
    LUN_TYPES = ("thick", "thin")  # "thick" is QNAP's name for a fully allocated one

    def __init__(self, dev, uuid, name, body):
        self.dev = dev
        self.name = name
        self.notes = []
        self.extent = body["extent_size"] * 512
        self.pvs = body["physical_volumes"]
        self.pv = next((n for n, p in self.pvs.items() if p["id"].replace("-", "") == uuid), None)
        self.lvs = body.get("logical_volumes", {})
        self._pools = {}
        if self.pv is None:
            raise RescueError("the LVM metadata does not list this disk")
        pv = self.pvs[self.pv]
        if pv["pe_start"] * 512 + pv["pe_count"] * self.extent > dev.size:
            self.note("the device is smaller than the LVM volume on it, data past the end is "
                      "missing. Is this an incomplete copy?")

    def note(self, text):
        if text not in self.notes:
            self.notes.append(text)

    def _segments(self, name):
        """(segments, size) of an LV. The segments must follow each other."""
        lv = self.lvs[name]
        segs = [lv[f"segment{i + 1}"] for i in range(lv["segment_count"])]
        pos = 0
        for s in segs:
            if s["start_extent"] != pos or s["extent_count"] < 1:
                raise RescueError(f"LV {name} has a gap or an overlap between its segments")
            pos += s["extent_count"]
        return segs, pos * self.extent

    def _only_segment(self, name):
        segs, size = self._segments(name)
        if len(segs) != 1:
            raise RescueError(f"LV {name} has {len(segs)} segments, expected one")
        return segs[0], size

    def _linear(self, name):
        """Open a plain LV. Returns None for a placeholder ("zero") LV."""
        segs, size = self._segments(name)
        kinds = {s["type"] for s in segs}
        if kinds == {"zero"}:
            return None
        if kinds == {"flashcache"}:
            self.note(f"{name} sits behind an SSD cache. Only the HDD copy is read; "
                      "blocks that were never flushed show up as checksum errors, "
                      "but only in files that have checksums.")
            origin = self._linear(self._only_segment(name)[0]["origin"])
            if origin is None or origin.size < size:
                raise RescueError(f"the origin of {name} is too small")
            return origin
        out = []
        for s in segs:
            if s["type"] != "striped" or s["stripe_count"] != 1:
                raise RescueError(f"LV {name}: segment type {s['type']!r} is not supported")
            pv, extent = s["stripes"]
            if pv != self.pv:
                raise RescueError(f"LV {name} needs another disk ({pv}); "
                                  "multi-disk groups are not supported")
            out.append((s["start_extent"] * self.extent, s["extent_count"] * self.extent,
                        self.pvs[pv]["pe_start"] * 512 + extent * self.extent))
        return Mapped(self.dev, out, size)

    def _open_pool(self, name):
        seg, _ = self._only_segment(name)
        if seg["type"] == "tier-thin-pool":
            tiers = [self._linear(t) for t in seg["tiers"] if isinstance(t, str)]
            tiers = [t for t in tiers if t is not None]
            if len(tiers) != 1:
                raise RescueError(f"pool {name} has {len(tiers)} active tiers; "
                                  "Qtier pools with several active tiers are not supported")
            data = tiers[0]
        elif seg["type"] == "thin-pool":
            data = self._linear(seg["pool"])
        else:
            raise RescueError(f"{name} is not a thin pool")
        meta = self._linear(seg["metadata"])
        if meta is None or data is None:
            raise RescueError(f"pool {name} has no data or no metadata")
        return ThinPool(meta, data, seg["chunk_size"] * 512, self.note)

    @metadata_code
    def luns(self):
        """Return [(name, size)] of the volumes in thin pools."""
        out = []
        for name in self.lvs:
            segs, size = self._segments(name)
            if segs and "thin_pool" in segs[0]:
                out.append((name, size))
        return out

    @metadata_code
    def open(self, name):
        """Open a volume listed by luns()."""
        seg, size = self._only_segment(name)
        if seg["type"] not in self.LUN_TYPES:
            raise RescueError(f"{name}: volume type {seg['type']!r} is not supported")
        if "external_origin" in seg:
            raise RescueError(f"{name} has an external origin, which is not supported")
        pool = seg["thin_pool"]
        if pool not in self._pools:
            self._pools[pool] = self._open_pool(pool)
        return self._pools[pool].open(seg["device_id"], size)
