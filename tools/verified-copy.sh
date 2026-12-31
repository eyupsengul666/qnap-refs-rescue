#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Copy files or directories, then compare every byte with the source.
#
# usage: verified-copy.sh DESTINATION SOURCE...      (the destination comes first)
#
# A file is copied to NAME.unverified and gets its real name only after the
# comparison. Files that already exist are compared and never changed. After an
# interruption run the same command again: it continues where it stopped, but it
# first compares what is already there.
#
# exit codes: 0 everything is verified, 1 something failed, 2 wrong usage
set -u -o pipefail

[ $# -ge 2 ] || { echo "usage: $0 DESTINATION SOURCE..." >&2; exit 2; }
# The directory must exist: creating it would hide that the disk is not mounted.
[ -d "$1" ] || { echo "$0: $1 is not a directory. Is the disk mounted?" >&2; exit 2; }
dest=$(realpath -- "$1") || exit 2
shift

log="$dest/verified-copy.log"
files=0
failed=0
list=$(mktemp) || exit 1
trap 'rm -f "$list"' EXIT
trap 'say "INTERRUPTED"; exit 1' INT TERM HUP

say() { echo "$(date '+%F %T') $*" | tee -a "$log"; }

fail() {
	say "FAILED $*"
	return 1
}

size_of() { stat -c %s -- "$1" 2>/dev/null || echo 0; }

# Exit code of cmp: 0 the same, 1 different, 2 could not read.
# The copy is flushed and dropped from the page cache first, so that it is read
# back from the disk. Network and FUSE targets may still have caches of their own.
same() {
	sync -- "$2" || return 2
	dd of="$2" oflag=nocache conv=notrunc,fdatasync count=0 status=none 2>/dev/null
	cmp -- "$1" "$2"
}

copy_one() {
	local src=$1 dst=$2 part=$2.unverified want have free rc

	if [ -e "$dst" ] || [ -L "$dst" ]; then
		[ "$src" -ef "$dst" ] && { fail "$dst: source and destination are the same file"; return; }
		same "$src" "$dst"
		case $? in
		0) say "OK $dst (was already there)" ;;
		1) fail "$dst: a different file is already there, not touched" ;;
		*) fail "$dst: is already there, but could not be compared" ;;
		esac
		return
	fi

	want=$(stat -c %s -- "$src") || { fail "$dst: cannot read the source"; return; }
	have=$(size_of "$part")
	free=$(df -B1 --output=avail -- "$dest" | tail -n 1)
	[ "$have" -le "$want" ] || { fail "$part is larger than the source, delete it"; return; }
	[ $((want - have)) -le "$free" ] || { fail "$dst: not enough free space"; return; }
	mkdir -p -- "$(dirname -- "$dst")" || { fail "$dst: cannot create the directory"; return; }

	rsync -tp --chmod=F644 --partial --append --info=progress2 -- "$src" "$part" ||
		{ fail "$dst: copy error, incomplete data is in $part"; return; }
	same "$src" "$part"
	rc=$?
	if [ $rc = 1 ]; then
		say "differs, copying the differences again: $part"
		rsync -I -tp --chmod=F644 --inplace --no-whole-file -- "$src" "$part" &&
			same "$src" "$part"
		rc=$?
	fi
	[ $rc = 0 ] || { fail "$dst: not verified, the data is in $part"; return; }
	mv -nT -- "$part" "$dst"
	if [ -e "$part" ] || [ ! -f "$dst" ]; then
		fail "$dst: cannot rename $part"
		return
	fi
	say "OK $dst"
}

for src in "$@"; do
	[ -e "$src" ] || { fail "$src: no such file"; failed=1; continue; }
	src=$(realpath -- "$src")
	case $dest/ in
	"$src"/*) fail "$src contains the destination"; failed=1; continue ;;
	esac
	base=$(dirname -- "$src")
	find "$src" -type f -print0 >"$list" ||
		{ fail "$src: some directories cannot be read"; failed=1; }
	[ -s "$list" ] || { fail "$src: no files found. Is it mounted?"; failed=1; }
	sort -z -o "$list" "$list" || { fail "$src: cannot sort the file list"; failed=1; continue; }
	while IFS= read -r -d '' f; do
		files=$((files + 1))
		copy_one "$f" "$dest/${f#"${base%/}"/}" </dev/null || failed=1
	done <"$list"
done

if [ $failed = 0 ]; then say "ALL OK, $files files"; else say "SOME FILES FAILED"; fi
exit $failed
