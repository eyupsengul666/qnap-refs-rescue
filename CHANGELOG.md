# Changelog

Versions follow [Semantic Versioning](https://semver.org). Before 1.0.0 the commands and the
format of the map can change in any 0.x release.

## 0.1.0 - 2026-12-31

First public release.

What it does:

- `scan` shows the layers on a QNAP disk (md RAID1, LVM, thin pool, LUN, GPT) and the state
  of the ReFS volume.
- `map` writes a map of all files. `refsmapfs` mounts them read-only from that map.
- `verify` checks file data against the checksums that Windows stored.
- `dmtable` prints a table for `dmsetup`, to use the LUN as a block device.
- `tools/verified-copy.sh` copies files and compares every byte afterwards.
- Backup copies are used for a damaged GPT, superblock, object table or container table, and
  for a ReFS boot sector that cannot be read or was overwritten.

Known limits:

- Tested on one real disk only: RAID1, ReFS 3.14, 64K clusters. See
  [docs/recovered-files.md](docs/recovered-files.md).
- The README lists what is not supported.
