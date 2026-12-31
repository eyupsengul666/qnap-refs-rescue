# On-disk format notes

None of this is official. The starting point for ReFS was the source of
[openrefs](https://github.com/unsound/openrefs), and for the thin pool the dm-thin format
of the Linux kernel. The rest was worked out on a single disk. Everything was checked
against that disk, with checksums where the format has them. The README lists
[what came from where](../README.md#where-this-comes-from). All numbers are little endian.

## QNAP layers

The data partition (number 3) is an md member. On the disk we had it was RAID1 with a
v1.0 superblock, so the data starts at offset 0. At 160 the superblock has the number of
the disk, and from 256 on a 16 bit role for every number: the slot in the array, `0xFFFF`
for a spare, `0xFFFE` for a failed or unused entry, `0xFFFD` for a journal.

On top of it is an LVM2 physical volume with normal text metadata. These segment types
matter here. `zero` and `thin` also exist in stock LVM2, the others are from QNAP:

| type             | meaning                                                         |
|------------------|-----------------------------------------------------------------|
| `tier-thin-pool` | thin pool. `metadata` is an LV, `tiers` lists the data LVs       |
| `zero`           | placeholder for an unused tier                                  |
| `flashcache`     | SSD cache in front of `origin`                                  |
| `thick`, `thin`  | a LUN or volume: `thin_pool` and `device_id`                    |

The pool metadata is dm-thin with three differences: the superblock version is 4, the
metadata blocks are 8 KiB, and the checksums cover all 8 KiB. The btree format and the
mapping values (`block << 24 | time`) are the same as in mainline. Pool blocks were
512 KiB.

| structure  | checksum                                                  |
|------------|-----------------------------------------------------------|
| superblock | CRC-32C of bytes 4..8191, no final inversion, xor 160774  |
| btree node | same, xor 121107                                          |

The superblock flags were `0xC0000000` (mainline: 0). The device details tree has 44 byte
values instead of 24. The first 8 bytes are still the number of mapped blocks. The node
checksum covers the block number but nothing that shows the age of a node, so a node that
was never rewritten still looks valid. That is why the tool also checks the key order, the
keys in the parent, blocks that are used twice and the number of mapped blocks.

## ReFS 3.14, 64K clusters

All metadata checksums are CRC-64/NVME (reflected polynomial `0x9A6C9329AC4BC9B5`,
initial value and final xor all ones).

### Boot sector, cluster 0

| offset | size | field                                |
|--------|------|--------------------------------------|
| 0x03   | 4    | `ReFS`                               |
| 0x10   | 4    | `FSRS`                               |
| 0x18   | 8    | sectors                              |
| 0x20   | 4    | bytes per sector                     |
| 0x24   | 4    | sectors per cluster                  |
| 0x28   | 2    | major and minor version              |
| 0x40   | 8    | container size in bytes (64 MiB)     |

The last sector of the volume holds a backup. The volume was a whole number of containers
and 46 MiB smaller than its partition, so the backup is not at the end of the partition.
On the disk we had it differed from the first sector at 0x16, 0x17, 0x29 and 0x2C: the
sizes were the same, but the backup said version 3.7 and the first sector 3.14.

### Page reference

| offset | size | field                                             |
|--------|------|---------------------------------------------------|
| 0x00   | 4x8  | LCNs. With 64K clusters a page is one cluster, so only the first is used |
| 0x22   | 1    | checksum type, 2 = CRC64                          |
| 0x23   | 1    | offset of the checksum from 0x20, 8               |
| 0x24   | 2    | checksum length, 8                                |
| 0x28   | 8    | checksum of the whole page                        |

The checksum lives in the parent, so a page that was never written (a lost write) is
detected even if it looks fine on its own.

### Superblock and checkpoint

The superblock (`SUPB`) is in cluster 30, with copies in the second and third to last one.
At 0x70 are offset and count of the checkpoint cluster numbers, at 0x78 offset and length
of the reference to itself.

The checkpoint (`CHKP`) has the self reference descriptor at 0x58, its clock at 0x60, the
number of root tables at 0x90 and their offsets from 0x94. Both pages are checksummed
with the self reference (0x68 bytes) zeroed. The checkpoint with the higher clock wins.

The root tables, in order: object, medium allocator, container allocator, schema,
parent-child, object (copy), block refcount, container, container (copy), schema (copy),
container index, integrity state, small allocator. A missing table has all LCNs set to
ones.

### Addresses

LCNs are virtual, except for the container tables and the small allocator. With 1024
clusters per container:

    container id = lcn >> 11
    cluster      = start_of_container(id) + (lcn & 1023)

The shift is one more than you would expect. Bit 10 is always zero in a valid LCN. The
container table maps the id (first 8 bytes of the value) to the first physical cluster
(the 8 bytes before the last 8). The last 8 bytes are the number of clusters, 1024.

It is tempting to assume "physical = virtual minus a constant", because that is true for
long stretches. It is wrong often enough to ruin most large files.

### Btree nodes

A page starts with a 0x50 byte header (`MSB+`, own LCN at 0x20). The dword at 0x50 is the
distance from there to the node header. The same node header is used for trees embedded in
other records.

| offset | size | field (relative to the node header)   |
|--------|------|---------------------------------------|
| 0x0C   | 1    | level, 0 = leaf                       |
| 0x10   | 4    | offset of the row index               |
| 0x14   | 4    | number of rows                        |

Index entries are dwords. The low 16 bits are the row offset, the high bits have to be
masked. A row is: length (4), key offset (2), key length (2), flags (2, bit 2 = deleted),
value offset (2), value length (2). In inner nodes the value is a page reference.

### Objects, directories, files

The object table maps an object id (key offset 8) to a page reference (value offset
0x20). The root directory is object 0x600.

Directory rows with the key type 0x30 are entries. The 16 bits after it are 1 for a file
and 2 for a directory, then follows the name in UTF-16. The value of a directory entry has
the object id at offset 8.

A file record starts with the offset of its embedded node (0xA8). Modification time is at
0x30, size at 0x58. The data stream is the row whose key has 0x80 at offset 12. Its value
starts with the offset of another embedded node (0x88), which is the extent tree. The size is
repeated at 0x38 and the valid data length is at 0x40.

### Extents

Extent leaves use the normal node header and index, but the entries are bare records
without a row header:

| offset | size       | field                                  |
|--------|------------|----------------------------------------|
| 0x00   | 8          | first LCN                              |
| 0x08   | 2          | type: 0x150 = with checksums, 0x50 = without. Nothing else was seen |
| 0x0A   | 2          | record size                            |
| 0x0C   | 8          | first cluster within the file          |
| 0x14   | 4          | clusters                               |
| 0x18   | 32 per cluster | four CRC64, one for each 16 KiB    |

When an extent is shortened, for example after an overwrite, the record keeps its old
size. Only `clusters` checksums are valid, the rest is left over.
