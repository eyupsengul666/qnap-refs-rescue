# Recovery guide

## First, stop making it worse

1. Stop the backup jobs and disconnect the LUN from Windows.
2. Do not let Windows initialize, format or repair the volume. Do not run `chkdsk`,
   `refsutil salvage` with a target on the same disk, and do not press any "repair" button
   in the NAS interface.
3. Do not delete or shrink anything on the NAS to "make room".
4. If the pool has an SSD cache, leave the SSDs and the cache settings alone until you
   know that nothing is missing. The cache may hold blocks that never reached the HDD.
5. Shut the NAS down, take the disks out and label them. Do not put them back into the
   NAS: it starts writing as soon as it recognises them.

## Which disk

With RAID1 one disk is enough, if it is the current one. A disk that dropped out of the
array months ago looks healthy, but the newest backups are not on it. Once the disks
are write-protected (next section), compare them:

    sudo mdadm --examine /dev/sdX3 | grep -E 'Update Time|Events|State|Role'

`scan` prints the same date (in UTC) and event count. Use the disk with the higher event count and
keep the other one untouched as a spare copy.

## Protect the disk on the Linux machine

Do this **before** you connect the disk. The serial number is on its label.

A hardware write blocker is the only real guarantee. Without one:

1. Keep Linux from assembling the NAS arrays. Install mdadm now (`sudo apt install mdadm`),
   not later with the disk attached. Put this line into `/etc/mdadm/mdadm.conf` and run
   `sudo update-initramfs -u`. Do not do this on a machine that itself boots from
   an md array.

       AUTO -all

2. Turn off automatic mounting on a desktop system. On GNOME:

       gsettings set org.gnome.desktop.media-handling automount false

3. Create `/etc/udev/rules.d/99-rescue-readonly.rules`:

       ACTION=="add|change", SUBSYSTEM=="block", ENV{ID_SERIAL_SHORT}=="YOURSERIAL", RUN+="/usr/sbin/blockdev --setro /dev/%k"

   The number in the file name matters. `ID_SERIAL_SHORT` is set by the `60-` rules, so a
   file called `00-...` silently does nothing at boot. We found that out the hard way.

       sudo udevadm control --reload

Now connect the disk and check:

    lsblk -o NAME,SIZE,RO,SERIAL,MOUNTPOINT
    cat /proc/mdstat

- `RO` must be 1 for the disk and all its partitions. If it is 0, the serial number in the
  rule is wrong (`udevadm info -q property -n /dev/sdX | grep ID_SERIAL_SHORT`), which is
  common with USB adapters. Run `sudo blockdev --setro /dev/sdX /dev/sdX?` right away.
- Nothing on the disk may be mounted.
- `/proc/mdstat` must not list arrays of this disk. If it does, stop them with
  `sudo mdadm --stop /dev/mdN`.

Check again after every reboot. This is a software lock on this one machine. It does not
travel with the disk, and it does not reliably stop an array that was already running.

## Clone if you can

Strongly recommended if the disk has read errors. Clone into an image file, so that no disk
can be overwritten by mistake:

    sudo apt install gddrescue
    sudo ddrescue -n /dev/sdX /media/big/disk.img rescue.map
    sudo ddrescue -d -r3 /dev/sdX /media/big/disk.img rescue.map

The first run takes everything that is easy to read, the second one retries the rest. Keep
`rescue.map`, it is needed to continue after an interruption and it lists what could not be
read. Use the image in place of `/dev/sdX` with `scan`, `map`, `verify` and `refsmapfs`.
Only `dmtable` needs a block device.

The image is as large as the disk. ext4 cannot hold a file of more than 16 TiB, so use XFS
for the target, or clone to a disk.

To clone to a disk, take an empty one that is at least as large and add `-f`. Check the
direction twice, the second device is overwritten. Afterwards shut down and remove the
original: two disks with the same RAID identity should not be in one machine.

## Check, map, mount, copy

See the README for the commands. What to look for:

- `scan` should find one ReFS volume. `schema table DAMAGED` is enough to keep Windows from
  mounting the volume and has no effect here. The object and container tables have copies
  that are used automatically. Except for the container tables, only the first page of each
  table is checked at this point.
- "latest changes are missing" means that one of the two checkpoints is damaged. The tool
  then uses the other one, which may be a little older.
- `map` should report 0 files with problems **and no missing files**. Files with problems
  are still listed in the mount, and reading the missing parts fails.
- If a directory could not be read completely, `map` says that files are MISSING. The
  directory then contains an unreadable file called `INCOMPLETE-DIRECTORY`, so that copying
  it fails instead of looking complete. Compare the list with what Veeam or your records
  say should be there.
- `verify --sample 50` is a quick health check of all files. Without `--sample` it reads
  everything.

A few bad sectors do not stop the tool. They show up as "Input/output error" for the file or
table they belong to. The metadata of the thin pool is the exception: if a part of it that
belongs to the LUN cannot be read, the LUN cannot be opened. Try the other RAID1 disk then. If
there are many bad sectors, stop and clone the disk first.

`refsmapfs` logs failed reads with the file name and the offset:

    journalctl -t refsmapfs

Run long copies inside `tmux` or `screen`, so that they survive a lost connection.

Run `sync` before you unmount the target. With an NTFS target (`ntfs3`, Linux 7.0) our
`umount` never returned after a copy of 14 TB, and the machine had to be shut down. Sizes,
dates and samples of all files were correct afterwards, but do not trust such a copy unchecked.

## Test a restore

A copy that matches the disk is not yet proof of a good backup.

1. Copy the smallest full backup together with its `.vbm`.
2. Attach the copy, not the original disk, to a machine with Veeam. Use the same or a
   newer version than the one that wrote the backup.
3. Import the backup and restore to a new name, without a network connection. This is
   important for domain controllers.
4. Boot it and look at the data.

Incremental files (`.vib`) need their full backup (`.vbk`) and every increment in
between. The newest full backup stands on its own.

Keep the original disk until everything you need has been restored at least once.
