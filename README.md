# qnap-refs-rescue

Get files off a QNAP iSCSI LUN that was formatted with ReFS, when Windows refuses
to mount it.

[Türkçe](README.tr.md)

The typical case: a QNAP NAS exports a block LUN, Windows formats it with ReFS, and
Veeam uses it as a backup repository. One day the volume is RAW, and the System log
on the Windows side says something like this:

    ReFS  133  The file system detected a checksum error and was not able to correct it.
               The name of the file or folder is "Schema Table".
    ReFS  135  Volume E: is formatted as ReFS but ReFS is unable to mount it.

In the case this tool was written for, 6 metadata pages out of about 232,000 were
bad. None of them mattered for reading files, but Windows gives up on the first one.
This tool ignores what it does not need and reads the rest.

It runs on Linux, directly on the NAS disk:

    disk partition > md RAID1 > LVM > QNAP thin pool > LUN > GPT > ReFS > files

Stock LVM cannot open a QNAP volume group because of its custom segment types, so the
layers are parsed here as well. You need neither the NAS nor extra kernel modules.

## How it behaves

- The disk is opened read-only. Nothing is written to it.
- ReFS metadata pages are used only if their CRC64 matches. Unknown layouts are refused.
- `map`, `verify`, the mount and the copy script report files and directories that could not
  be read completely.
- For files with ReFS integrity streams (Veeam turns them on for `.vbk` and `.vib`) every
  16 KiB block is checked against the checksum Windows stored. A mismatch gives an I/O error.
  Files without integrity streams, such as `.vbm`, have no checksum to check against.

## Status

**193 of 193 backup files, 14.18 TB (12.90 TiB), were recovered from a volume that Windows
could not mount.** [docs/recovered-files.md](docs/recovered-files.md) lists them, with the
names replaced, and says what was checked and what was not.

That was one 20 TB disk, ReFS 3.14 with 64K clusters, and it is the only real one this was
tested on. All files were copied with the prototype that this code grew out of, without a
checksum mismatch. This code finds every cluster of them at the same place on the disk. With
it all metadata needed for the files was verified, and samples of every `.vbk` and `.vib`
file. Two full backups, 18 GiB and 54 GiB, were read from start to end, also without a
mismatch.

Restore test, December 2026: a 54 GiB full backup (`.vbk` and `.vbm`) was copied off the
disk and compared byte by byte. Veeam restored it and the virtual machine started and
worked normally. That copy was made with the prototype; this code returns the same file
byte for byte. One restored backup does not prove the others, so test yours.

Your disk may differ, and then the tool should stop with an error. If it does,
please open an issue with the output of `scan`.

Not supported:

- cluster sizes other than 64K, and ReFS versions other than 3.x (only 3.14 is tested)
- storage pools on more than one RAID group, and Qtier pools with several active tiers
- file-based LUNs, encrypted volumes or LUNs, LUNs with 4K sectors
- sparse files, and files with checksums whose extent list is stored inside the file record
- alternate data streams, which are skipped without a message
- symbolic links and junctions. We had none to test, they may show up as empty files
- undeleting files

RAID5/6 members have to be assembled first, for example with
`sudo mdadm --assemble --readonly /dev/md/rescue /dev/sdA3 /dev/sdB3 /dev/sdC3`. Pass the
md device after that. Never use `--force` or `--create` on the original disks. This path
has not been tested on real hardware.

## Before you start

Read [docs/recovery-guide.md](docs/recovery-guide.md). The short version: do not put the
disk back into the NAS, do not let Windows initialize, format or repair it, write-protect
it before you connect it, and work on a clone if you have the space.

With RAID1, compare the two disks and use the one with the higher event count. A disk that
dropped out of the array months ago looks healthy, but the newest backups are not on it:

    sudo mdadm --examine /dev/sdX3 | grep -E 'Update Time|Events'

## Install

Debian or Ubuntu, Python 3.9 or newer:

    sudo apt install git build-essential pkg-config libfuse3-dev fuse3 rsync
    git clone https://github.com/eyupsengul666/qnap-refs-rescue.git
    cd qnap-refs-rescue
    make
    make test

All commands below are run from this directory. `mdadm` is only needed to compare RAID1 disks
or to assemble RAID5/6. The recovery guide says how to install it safely.

## Use

The recovery guide shows how to write-protect the disk before it is connected. At the
very least, do it now. This lock is gone after a reboot or replug:

    lsblk -o NAME,SIZE,RO,MODEL,SERIAL
    sudo blockdev --setro /dev/sdX /dev/sdX?

See what is on it. You can pass the whole disk or the big data partition, usually
number 3:

    sudo python3 -m qnaprefs scan /dev/sdX

Build the extent map. This took two minutes for 13 TiB of backups:

    sudo python3 -m qnaprefs map /dev/sdX -o ~/lunmap

Use `--lun NAME` if `scan` shows several LUNs with ReFS. Mount the files:

    sudo mkdir -p /mnt/lun
    sudo build/refsmapfs /dev/sdX ~/lunmap /mnt/lun -o allow_other

Give `refsmapfs` and `verify` the same device that you gave to `map`. With `allow_other`
every user of this machine can read the backups.

Copy what you need. The destination comes first and must exist:

    bash tools/verified-copy.sh /media/target /mnt/lun/Backups/SomeJob

The script compares every byte afterwards. Until then a file is called
`NAME.unverified`. Files that already exist are compared and never changed. If it is
interrupted, run the same command again. It first compares the files that are already
there, which takes time with large backups. Only `ALL OK` at the end means success. The log,
`verified-copy.log`, is written to the destination.

Start with the smallest full backup and restore it before you copy terabytes.

Unmount with `sudo fusermount3 -u /mnt/lun`.

### Other commands

    sudo python3 -m qnaprefs verify DEVICE MAP [--sample N] [--match GLOB]

checks file data without mounting and lists the files that have no checksums. Without
`--sample` it reads everything. The pattern is compared with the whole path, for example
`--match '*/name.vbk'`.

    sudo python3 -m qnaprefs dmtable /dev/sdX3 LV | sudo dmsetup create --readonly lun
    sudo losetup --read-only --partscan --show --find /dev/mapper/lun

exposes the LUN and its partitions as block devices, in case you want to try other
software on it. This also works if the LUN holds NTFS or something else. Mount it with
`-o ro`. `dmtable` needs the data partition or the md device, not the whole disk and not
an image file. `LV` is the name that `scan` prints. To remove the devices again, use the name
that `losetup` printed:

    sudo losetup -d /dev/loopN
    sudo dmsetup remove lun

Exit codes of `qnaprefs`: 0 if all is well, 1 on errors, 2 if damage was found.
Wrong usage also gives 2.

## Disk space

Veeam uses block cloning on ReFS, so files share clusters. Copied to NTFS or ext4 they
take their full size. `map` prints the total.

## How it works

[docs/format-notes.md](docs/format-notes.md) describes the on-disk structures.

## Where this comes from

This project owes a lot to [openrefs](https://github.com/unsound/openrefs) by Erik
Larsson. It is not a fork of openrefs, but it could not have been written without it.

| project | what was taken from it |
|---------|------------------------|
| openrefs (GPL-2.0-or-later) | Knowledge of ReFS. We read its source, mainly `librefs/node.c`, and ran it on the disk for the first attempts. The way into the volume (superblock, checkpoint, container table, btree nodes) was learned there. |
| Linux dm-thin (GPL-2.0) | The thin pool metadata format: btree layout, mapping values, checksum constants. |
| LVM2, mdadm | The on-disk layout of the LVM label, the text metadata and the RAID superblock. |
| [libfuse](https://github.com/libfuse/libfuse) (library: LGPL-2.1) | Used as a library by `refsmapfs`. |

`make` also needs a C compiler, and `verified-copy.sh` calls rsync and cmp.

Worked out on our own disk, and checked against its checksums:

- how QNAP's thin metadata differs from dm-thin
- the container address rule described in the format notes
- the layout of the per-16 KiB checksums in the extent records, and that shortened
  extents keep their old record size

No source code was copied from openrefs. A line by line comparison with commit `d04c86b`
found only `#include` lines, `int main(int argc, char **argv)` and short everyday C lines such
as `return 0;` or `struct stat st;` in common. Such a comparison cannot find borrowed ideas.
Those are listed in the table above.

### Why not a fork

We did start with openrefs, and patched a local copy:

1. At commit `d04c86b` it could not open this volume. It expected a newer checkpoint
   layout than the one on the disk.
2. With that patched, files were listed, but many had wrong or missing data. We then
   patched the address translation several times. Some of those patches were guesses, and
   they were wrong. Backups copied that way had the right name and size and bad contents.
3. What we needed was narrower than a file system driver: check every page and every
   block against its checksum, and fail instead of returning doubtful data. A small
   separate reader was easier to verify than further changes to a large code base.
   openrefs also does not deal with the QNAP layers, which is not its job.

Point 2 describes our patched copy, on one damaged disk. It is not a verdict on openrefs.
The patches were not sent upstream.

## Alternatives

- [openrefs](https://github.com/unsound/openrefs) is a general ReFS driver and covers much
  more of ReFS than this tool.
- Commercial recovery tools support ReFS and QNAP. Some let you list files before you pay.

## License

Copyright (C) 2026 qnap-refs-rescue contributors

GPL-2.0-or-later, the same as openrefs. See [LICENSE](LICENSE).

No warranty. If the data is irreplaceable and there is no second copy, consider a
professional recovery service first.

Not affiliated with QNAP, Microsoft or Veeam.
