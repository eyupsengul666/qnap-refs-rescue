# SPDX-License-Identifier: GPL-2.0-or-later
import contextlib
import hashlib
import io
import os
import shutil
import struct
import tempfile
import unittest

from mkimage import CL, Image

from qnaprefs import mapfile
from qnaprefs.cli import find_volumes, main
from qnaprefs.layers import Device
from qnaprefs.refs import Volume

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BIG = "/Backups/Job-Ağ/full.vbk"
META = "/Backups/Job-Ağ/job.vbm"
EMPTY = "/Backups/Job-Ağ/empty.txt"
SECOND = "/Backups/Job/second.vib"
SPARSE = "/Backups/Job/sparse.bin"


def need(condition, what):
    """Skip a test, or let it fail when REQUIRE_ALL is set (as in CI)."""
    if condition or os.environ.get("REQUIRE_ALL"):
        return lambda test: test
    return unittest.skip(f"{what} is not available")


def run(*args):
    """Run the command line tool. Returns (exit code, output)."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(list(args))
    return code, out.getvalue() + err.getvalue()


def sha(path):
    with open(path, "rb") as f:
        h = hashlib.sha256()
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
        return h.hexdigest()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="qnaprefs-")
        self.addCleanup(shutil.rmtree, self.tmp)
        self.path = os.path.join(self.tmp, "disk.img")
        self.map = os.path.join(self.tmp, "map")

    def image(self, **kw):
        self.img = Image(self.path, **kw)
        return self.img

    def device(self):
        dev = Device(self.path)
        self.addCleanup(dev.close)
        return dev

    def volume(self):
        found = list(find_volumes(self.device(), lambda m: None))
        self.assertEqual(len(found), 1)
        return Volume(found[0].dev)

    def make_map(self, expect=0):
        """Run ``map`` and return its output."""
        code, out = run("map", self.path, "-o", self.map)
        self.assertEqual(code, expect, out)
        return out

    def fails(self, *args):
        """Run a command that has to be refused and return its output."""
        code, out = run(*args)
        self.assertEqual(code, 1, out)
        self.assertNotIn("Traceback", out)
        return out

    def entries(self):
        """{path: index entry} of the files in the map."""
        return {e.path: e for e in mapfile.Map(self.map, self.device()).files}

    def read(self, path):
        """Read a file through the map, without FUSE."""
        dev = self.device()
        m = mapfile.Map(self.map, dev)
        e = next(f for f in m.files if f.path == path)
        data = b"".join(dev.read(x.lcn, x.count * CL) for x in m.extents(e))
        return data[:e.size]

    def patch_map(self, name, change):
        """Replace a file of the map by change(old content)."""
        path = os.path.join(self.map, name)
        with open(path, "rb") as f:
            data = f.read()
        with open(path, "wb") as f:
            f.write(change(data))


def on_page(name, change):
    """Hook for Image(refs=...): change(entry) for every entry of one page."""
    return lambda page, entries: [change(e) for e in entries] if page == name else entries


def field(fmt, at, value):
    """Entry change that overwrites one field."""
    def change(entry):
        buf = bytearray(entry)
        struct.pack_into(fmt, buf, at, value)
        return bytes(buf)
    return change


def swap(old, new):
    """Entry change that replaces bytes."""
    return lambda entry: entry.replace(old, new)
