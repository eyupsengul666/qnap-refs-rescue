# SPDX-License-Identifier: GPL-2.0-or-later
import argparse
import fnmatch
import sys
import time
import traceback
from collections import namedtuple

from . import __version__, crc, lvm, mapfile
from .layers import Device, RescueError, gpt_partitions, md_superblock, window
from .refs import TESTED_VERSION, Volume, boot_sector

OK, FAILED, DAMAGED = 0, 1, 2    # exit codes

Found = namedtuple("Found", "label dev")


# --- finding the volume ------------------------------------------------------

def peel_md(dev, log, label):
    """Step inside a RAID1 member. Anything else is returned as it is."""
    md = md_superblock(dev, lambda m: log(f"{label}: {m}"))
    if md is None:
        return dev
    if md.level != 1:
        kind = "a linear" if md.level == -1 else f"a RAID{md.level}"
        raise RescueError(f"{label} is a member of {kind} array. Assemble it read-only "
                          "with mdadm and pass the /dev/md device instead.")
    updated = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(md.updated))
    log(f"{label}: RAID1 member, last updated {updated} UTC, {md.events} events. "
        "The other disk may be newer, compare them.")
    if md.bad_blocks:
        log(f"  note: {label} has a list of known bad blocks, data there may be stale")
    if md.faulty:
        log(f"  note: {label} was marked as failed in its array, the other disk is probably newer")
    return window(dev, md.offset, dev.size - md.offset) if md.offset else dev


def open_lun(vg, name, log):
    """Open a LUN and show the notes that this produced."""
    shown = len(vg.notes)
    lun = vg.open(name)
    for note in vg.notes[shown:]:
        log(f"  note: {note}")
    return lun


def find_volumes(dev, log, label="", lun=None, skipped=None, depth=0):
    """Peel off md, LVM, thin pool and GPT layers until ReFS volumes show up.

    A LUN or partition that cannot be opened is logged and added to ``skipped``.
    """
    skipped = [] if skipped is None else skipped
    name = label or "device"
    if depth > 6 or dev.size < 1 << 20:
        return
    dev = peel_md(dev, log, name)
    if boot_sector(dev):
        yield Found(name, dev)
        return
    vg = lvm.open_group(dev)
    if vg:
        log(f"{name}: LVM volume group {vg.name}")
        for note in vg.notes:
            log(f"  note: {note}")
        parts = []
        for lv, size in vg.luns():
            log(f"  {lv}: {size / 2**40:.2f} TiB")
            if lun in (None, lv):
                parts.append((f"{vg.name}/{lv}", lambda lv=lv: open_lun(vg, lv, log)))
    else:
        parts = [(f"{label}:p{num}" if label else f"p{num}",
                  lambda off=off, size=size: window(dev, off, size))
                 for num, off, size in gpt_partitions(dev, lambda m: log(f"{name}: {m}"))]
    for part, opener in parts:
        try:
            yield from find_volumes(opener(), log, part, lun, skipped, depth + 1)
        except RescueError as e:
            log(f"{part}: skipped, {e}")
            skipped.append(part)


def lost_luns(skipped):
    """The skipped items that are LUNs or lie inside one, not partitions of the disk."""
    return [name for name in skipped if "/" in name]


def check_version(vol, log):
    if vol.version != TESTED_VERSION:
        log("warning: this tool was only tested with ReFS %d.%d, this is %d.%d. "
            "Do not trust the result without verify."
            % (TESTED_VERSION + vol.version))


# --- commands ----------------------------------------------------------------

def say(msg):
    print(msg, file=sys.stderr, flush=True)


def report_damage(damage, limit=20):
    for d in damage[:limit]:
        print(f"  {d.where}: {d.reason} (lcn {d.lcn:#x})")
    if len(damage) > limit:
        print(f"  ... and {len(damage) - limit} more")


def cmd_scan(args):
    found = damaged = unreadable = 0
    skipped = []
    for f in find_volumes(Device(args.device), print, lun=args.lun, skipped=skipped):
        try:
            vol = Volume(f.dev)
        except RescueError as e:
            unreadable += 1
            print(f"\nReFS on {f.label}: error: {e}")
            continue
        found += 1
        print(f"\nReFS {vol.version[0]}.{vol.version[1]} on {f.label}: "
              f"{vol.clusters * 65536 / 2**40:.2f} TiB, "
              f"{len(vol.containers)} containers, checkpoint {vol.clock:#x}")
        check_version(vol, print)
        for name, state in vol.check_roots():
            print(f"  {name:24} {state}")
        if vol.damage:
            damaged += 1
            print("damage:")
            report_damage(list(dict.fromkeys(vol.damage)))  # some pages were read twice
    if not found:
        print("no usable ReFS volume found" if unreadable else "no ReFS volume found")
        return FAILED
    return DAMAGED if damaged or unreadable or lost_luns(skipped) else OK


def cmd_map(args):
    dev = Device(args.device)
    skipped = []
    found = list(find_volumes(dev, say, lun=args.lun, skipped=skipped))
    if len(found) != 1:
        names = ", ".join(f.label for f in found) or "none"
        raise RescueError(f"need exactly one ReFS volume, found: {names}. "
                          "Use --lun or pass a partition.")
    if lost_luns(skipped) and args.lun is None:
        raise RescueError(f"{', '.join(lost_luns(skipped))} could not be opened. If that is not the LUN you "
                          "want, choose the right one with --lun.")
    vol = Volume(found[0].dev)
    check_version(vol, say)
    say(f"reading metadata of {found[0].label}")

    def progress(n, item):
        if args.verbose or item.problem:
            say(f"  {item.size / 2**30:9.2f} GiB  {item.problem or 'ok'}  {item.path}")

    result = mapfile.write(args.output, vol, dev, progress)
    print(f"{result.files} files, {result.bytes / 2**40:.2f} TiB, "
          f"{vol.pages} metadata pages verified")
    if vol.damage:
        print(f"{len(vol.damage)} damaged pages or entries:")
        report_damage(vol.damage)
    print(f"{len(result.bad_files)} files with problems")
    if result.bad_dirs:
        print(f"WARNING: files are MISSING from this map. {len(result.bad_dirs)} directories "
              "could not be read completely:")
        for d in result.bad_dirs:
            print(f"  {d.path}")
    return DAMAGED if vol.damage or result.bad_files else OK


def cmd_verify(args):
    m = mapfile.Map(args.map, Device(args.device))
    good = bad = plain = files = broken = 0
    unprotected = []
    for e in m.files:
        if not fnmatch.fnmatchcase(e.path, args.match):
            continue
        g, b, p = m.check(e, args.sample) if e.size else (0, 0, 0)
        good, bad, plain, files = good + g, bad + b, plain + p, files + 1
        if p:
            unprotected.append(e.path)
        if b or e.problem:
            broken += 1
            print(f"BAD  {e.path}: {b} bad clusters" if b else f"BAD  {e.path}: incomplete")
    if not files:
        raise RescueError(f"no file matches {args.match!r}. Paths start with /, "
                          "for example --match '*/name.vbk'")
    if unprotected:
        print("read, but not verified because they have no checksums on disk:")
        for path in unprotected:
            print(f"  {path}")
    incomplete = [d.path for d in m.dirs if d.problem]
    for path in incomplete:  # whatever --match says, this must not go unnoticed
        print(f"MISSING FILES in {path}: the directory could not be read completely")
    print(f"{files} files checked, {broken} bad; clusters: {good} verified, {bad} bad, "
          f"{plain} without a checksum")
    return DAMAGED if broken or incomplete else OK


def cmd_dmtable(args):
    vg = lvm.open_group(peel_md(Device(args.device), say, args.device))
    if vg is None:
        raise RescueError("no LVM label here; pass the data partition or the md device")
    if args.lv not in dict(vg.luns()):
        raise RescueError(f"no thin volume called {args.lv}")
    lun = open_lun(vg, args.lv, say)
    pos = empty = 0
    # Resolve everything first: half a table must never reach dmsetup.
    for target, n in list(lun.resolve(0, lun.size)):
        what = "zero" if target is None else f"linear {args.device} {target // 512}"
        print(f"{pos // 512} {n // 512} {what}")
        pos += n
        empty += n if target is None else 0
    if empty:
        say(f"{empty / 2**30:.2f} GiB were never written and read as zeros")
    return OK


# --- main --------------------------------------------------------------------

def build_parser():
    ap = argparse.ArgumentParser(
        prog="qnaprefs",
        description="Read ReFS volumes from QNAP iSCSI LUNs. Never writes to the disk.",
        epilog="exit codes: 0 all is well, 1 error, 2 damage found (or wrong usage)")
    ap.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("scan", help="show the storage layers and the state of ReFS")
    p.add_argument("device")
    p.add_argument("--lun", metavar="LV", help="only look at this thin volume")
    p.set_defaults(run=cmd_scan)

    p = sub.add_parser("map", help="write the extent map used by refsmapfs")
    p.add_argument("device")
    p.add_argument("-o", "--output", required=True, metavar="DIR")
    p.add_argument("--lun", metavar="LV", help="only look at this thin volume")
    p.add_argument("-v", "--verbose", action="store_true", help="list every file")
    p.set_defaults(run=cmd_map)

    p = sub.add_parser("verify", help="check file data against the checksums on disk")
    p.add_argument("device")
    p.add_argument("map")
    p.add_argument("--sample", type=int, metavar="N", help="check about N clusters per file")
    p.add_argument("--match", default="*", metavar="GLOB",
                   help="only files whose whole path matches, for example '*/name.vbk'")
    p.set_defaults(run=cmd_verify)

    p = sub.add_parser("dmtable", help="print a dmsetup table for a thin volume")
    p.add_argument("device")
    p.add_argument("lv")
    p.set_defaults(run=cmd_dmtable)
    return ap


def main(argv=None):
    ap = build_parser()
    args = ap.parse_args(argv)
    if getattr(args, "sample", None) is not None and args.sample < 1:
        ap.error("--sample must be at least 1")
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):  # never fail because of an odd file name
            stream.reconfigure(errors="backslashreplace")
    if not crc.NATIVE:
        say("warning: build/libcrc.so is missing, this will be very slow. Run make first.")
    try:
        return args.run(args)
    except (RescueError, OSError) as e:
        say(f"error: {e}")
    except KeyboardInterrupt:
        say("interrupted")
    except Exception:
        traceback.print_exc()
        say(f"error: unexpected failure in version {__version__}. Please report it with the "
            "lines above.")
    return FAILED
