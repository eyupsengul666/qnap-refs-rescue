// SPDX-License-Identifier: GPL-2.0-or-later
/*
 * refsmapfs - read-only FUSE view of the files listed in an extent map.
 *
 * The map is written by "qnaprefs map", see qnaprefs/mapfile.py for the format.
 * Data comes straight from the raw device. Where ReFS stored checksums, every
 * 16K block is verified before it is returned. A block that fails gives EIO,
 * never wrong data.
 */
#define FUSE_USE_VERSION 31
#define _GNU_SOURCE

#include <fuse3/fuse.h>

#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
#include <syslog.h>
#include <unistd.h>

#include "crc.h"

#if __BYTE_ORDER__ != __ORDER_LITTLE_ENDIAN__
#error "only little endian machines are supported"
#endif

#define CLUSTER ((uint64_t)65536)
#define BLOCK ((uint64_t)16384)
#define SUMS_PER_READ 512
#define UNKNOWN UINT64_MAX

struct extent {
	uint64_t vcn;    /* first cluster within the file */
	uint64_t target; /* byte offset on the device, or UNKNOWN */
	uint32_t count;  /* clusters */
	uint32_t reserved;
	uint64_t csum;   /* byte offset of the CRC64 array, 0 if none */
};
_Static_assert(sizeof(struct extent) == 32, "must match mapfile.py");
_Static_assert(sizeof(off_t) == 8, "needs 64 bit file offsets");

struct node {
	const char *path;
	int is_dir;
	uint64_t size;
	int64_t mtime;
	const struct extent *ext;
	size_t count;
};

/* Written once by load_map(), read-only afterwards, so no locking is needed. */
static struct node *nodes;
static size_t node_count;
static uint64_t total_bytes;
static int dev = -1;
static uint64_t dev_size;

/* Log a message. The kernel retries failed reads, so repetitions are dropped. */
static void complain(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void complain(const char *fmt, ...)
{
	static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
	static char last[4600];
	char msg[sizeof(last)];
	va_list ap;

	va_start(ap, fmt);
	vsnprintf(msg, sizeof(msg), fmt, ap);
	va_end(ap);
	pthread_mutex_lock(&lock);
	if (strcmp(msg, last)) {
		strcpy(last, msg);
		fprintf(stderr, "refsmapfs: %s\n", msg);
		syslog(LOG_ERR, "%s", msg);
	}
	pthread_mutex_unlock(&lock);
}

static void die(const char *what)
{
	complain("%s", what);
	exit(1);
}

/* Returns 0 or a negative errno. The end of the device is an error, too. */
static int read_full(void *buf, size_t len, uint64_t off)
{
	char *p = buf;

	while (len) {
		ssize_t n = pread(dev, p, len, (off_t)off);

		if (n < 0 && errno == EINTR)
			continue;
		if (n < 0)
			return -errno;
		if (n == 0)
			return -ENXIO;
		p += n;
		off += (uint64_t)n;
		len -= (size_t)n;
	}
	return 0;
}

/* ---- loading the map --------------------------------------------------- */

static int by_path(const void *a, const void *b)
{
	return strcmp(((const struct node *)a)->path, ((const struct node *)b)->path);
}

/* Read a whole file. A zero byte is added after the end. */
static char *slurp(const char *dir, const char *name, size_t *len)
{
	char path[4096];
	struct stat st;
	char *buf;
	FILE *f;

	if ((size_t)snprintf(path, sizeof(path), "%s/%s", dir, name) >= sizeof(path))
		die("the path of the map is too long");
	f = fopen(path, "rb");
	if (!f || fstat(fileno(f), &st)) {
		complain("%s: %s", path, strerror(errno));
		exit(1);
	}
	*len = (size_t)st.st_size;
	buf = malloc(*len + 1);
	if (!buf || fread(buf, 1, *len, f) != *len) {
		complain("cannot load %s", path);
		exit(1);
	}
	buf[*len] = '\0';
	fclose(f);
	return buf;
}

static void check_mark(uint64_t off, uint64_t want)
{
	static unsigned char buf[CLUSTER];

	if (read_full(buf, CLUSTER, off) || crc64_refs(buf, CLUSTER) != want)
		die("this map was made for a different disk, or the volume has changed since");
}

static void check_header(const char *line)
{
	uint64_t size, sb, sb_crc, cp, cp_crc;

	if (sscanf(line, "#refsmap1\t%" SCNu64 "\t%" SCNu64 "\t%" SCNx64 "\t%" SCNu64 "\t%" SCNx64,
		   &size, &sb, &sb_crc, &cp, &cp_crc) != 5)
		die("index.tsv is not an extent map, or it is from another version");
	if (size != dev_size)
		die("this map was made for a different disk");
	check_mark(sb, sb_crc);
	check_mark(cp, cp_crc);
}

/* Check the last line and cut it off. Returns the number of entries. */
static size_t check_trailer(char *index, size_t len, const char *ext, size_t ext_len)
{
	uint64_t lines, records, ext_crc, index_crc;
	char *last;

	if (len < 2 || index[len - 1] != '\n' || strlen(index) != len)
		die("index.tsv is damaged or incomplete");
	index[len - 1] = '\0';
	last = strrchr(index, '\n');
	if (!last || sscanf(last + 1, "#end\t%" SCNu64 "\t%" SCNu64 "\t%" SCNx64 "\t%" SCNx64,
			    &lines, &records, &ext_crc, &index_crc) != 4 ||
	    crc64_refs(index, (size_t)(last + 1 - index)) != index_crc)
		die("index.tsv is damaged or incomplete");
	if (ext_len % sizeof(struct extent) || ext_len / sizeof(struct extent) != records ||
	    crc64_refs(ext, ext_len) != ext_crc)
		die("extents.bin is damaged or does not belong to index.tsv");
	last[1] = '\0';
	return lines;
}

static int on_device(uint64_t off, uint64_t len)
{
	return off <= dev_size && len <= dev_size - off;
}

static void check_extents(const struct node *n)
{
	uint64_t next = 0;

	for (size_t i = 0; i < n->count; i++) {
		const struct extent *e = &n->ext[i];

		if (!e->count || e->vcn < next || e->vcn > INT64_MAX / CLUSTER - e->count ||
		    (e->target != UNKNOWN && !on_device(e->target, e->count * CLUSTER)) ||
		    !on_device(e->csum, (uint64_t)e->count * 32))
			die("extents.bin contains an impossible extent");
		next = e->vcn + e->count;
	}
}

static void parse_line(struct node *n, const char *line, const struct extent *ext, size_t total)
{
	uint64_t first, count;
	int problem, at = 0;
	char kind;

	if (sscanf(line, "%c\t%" SCNu64 "\t%" SCNd64 "\t%d\t%" SCNu64 "\t%" SCNu64 "%n",
		   &kind, &n->size, &n->mtime, &problem, &first, &count, &at) != 6 ||
	    line[at] != '\t' || line[at + 1] != '/' || (kind != 'D' && kind != 'F') ||
	    n->size > INT64_MAX || first > total || count > total - first)
		die("index.tsv contains an impossible entry");
	n->path = line + at + 1;
	n->is_dir = kind == 'D';
	n->ext = ext + first;
	n->count = count;
	check_extents(n);
	if (problem)
		complain("%s: %s", n->path, n->is_dir ? "incomplete, files are missing here" :
							"incomplete, some reads will fail");
}

/* The index and the extents stay in memory, the nodes point into them. */
static void load_map(const char *dir)
{
	size_t index_len, ext_len, lines;
	char *index = slurp(dir, "index.tsv", &index_len);
	char *ext = slurp(dir, "extents.bin", &ext_len);
	char *line, *end;

	lines = check_trailer(index, index_len, ext, ext_len);
	line = strchr(index, '\n');
	*line++ = '\0';
	check_header(index);

	nodes = calloc(lines + 1, sizeof(*nodes));
	if (!nodes)
		die("out of memory");
	for (; (end = strchr(line, '\n')); line = end + 1) {
		*end = '\0';
		if (node_count == lines)
			die("index.tsv is damaged or incomplete");
		parse_line(&nodes[node_count], line, (const struct extent *)ext,
			   ext_len / sizeof(struct extent));
		total_bytes += nodes[node_count++].size;
	}
	if (node_count != lines)
		die("index.tsv is damaged or incomplete");
	qsort(nodes, node_count, sizeof(*nodes), by_path);
	for (size_t i = 1; i < node_count; i++)
		if (!by_path(&nodes[i - 1], &nodes[i]))
			die("index.tsv lists a path twice");
	if (!node_count || strcmp(nodes[0].path, "/") || !nodes[0].is_dir)
		die("index.tsv has no root directory");
}

/* ---- file system ------------------------------------------------------- */

static const struct node *find(const char *path)
{
	const struct node key = { .path = path };

	return bsearch(&key, nodes, node_count, sizeof(*nodes), by_path);
}

static void fill_stat(const struct node *n, struct stat *st)
{
	memset(st, 0, sizeof(*st));
	st->st_mode = n->is_dir ? S_IFDIR | 0555 : S_IFREG | 0444;
	/* 1 on a directory means "not counted". With 2, find may conclude that
	 * there are no subdirectories and skip them. */
	st->st_nlink = 1;
	st->st_size = (off_t)n->size;
	st->st_blocks = (blkcnt_t)((n->size + 511) / 512);
	st->st_atime = st->st_mtime = st->st_ctime = n->mtime;
}

static int fs_getattr(const char *path, struct stat *st, struct fuse_file_info *fi)
{
	const struct node *n = find(path);

	(void)fi;
	if (!n)
		return -ENOENT;
	fill_stat(n, st);
	return 0;
}

static int fs_readdir(const char *path, void *buf, fuse_fill_dir_t fill, off_t off,
		      struct fuse_file_info *fi, enum fuse_readdir_flags flags)
{
	const struct node *d = find(path);
	size_t len = strcmp(path, "/") ? strlen(path) : 0;
	struct stat st;

	(void)off;
	(void)fi;
	(void)flags;
	if (!d)
		return -ENOENT;
	if (!d->is_dir)
		return -ENOTDIR;
	if (fill(buf, ".", NULL, 0, 0) || fill(buf, "..", NULL, 0, 0))
		return -ENOMEM;
	/* Sorted by path: everything below d follows it, possibly after siblings
	 * such as "a-b" that sort between "a" and "a/". */
	for (const struct node *n = d + 1; n < nodes + node_count; n++) {
		if (strncmp(n->path, path, len))
			break;
		if (n->path[len] != '/' || strchr(n->path + len + 1, '/'))
			continue;
		fill_stat(n, &st);
		if (fill(buf, n->path + len + 1, &st, 0, 0))
			return -ENOMEM;
	}
	return 0;
}

static int fs_open(const char *path, struct fuse_file_info *fi)
{
	const struct node *n = find(path);

	if (!n)
		return -ENOENT;
	if (n->is_dir)
		return -EISDIR;
	if ((fi->flags & O_ACCMODE) != O_RDONLY)
		return -EROFS;
	fi->fh = (uintptr_t)n;
	return 0;
}

/* Compare [pos, pos + len) of an extent with the checksums stored by ReFS. */
static int verify(const struct node *n, const struct extent *e, const unsigned char *data,
		  uint64_t len, uint64_t pos)
{
	uint64_t blocks = len / BLOCK, sums[SUMS_PER_READ];
	uint64_t base = (pos - e->vcn * CLUSTER) / BLOCK;

	for (uint64_t i = 0; i < blocks; i++) {
		uint64_t slot = i % SUMS_PER_READ;

		if (slot == 0) {
			uint64_t want = blocks - i, off = e->csum + (base + i) * 8;
			int err;

			if (want > SUMS_PER_READ)
				want = SUMS_PER_READ;
			err = read_full(sums, want * 8, off);
			if (err) {
				complain("%s: cannot read the checksums for offset %" PRIu64
					 " (device offset %" PRIu64 "): %s",
					 n->path, pos + i * BLOCK, off, strerror(-err));
				return -1;
			}
		}
		if (crc64_refs(data + i * BLOCK, BLOCK) != sums[slot]) {
			complain("%s: checksum mismatch at %" PRIu64, n->path, pos + i * BLOCK);
			return -1;
		}
	}
	return 0;
}

static const struct extent *extent_at(const struct node *n, uint64_t vcn)
{
	size_t lo = 0, hi = n->count;

	while (lo < hi) {
		size_t mid = lo + (hi - lo) / 2;

		if (n->ext[mid].vcn <= vcn)
			lo = mid + 1;
		else
			hi = mid;
	}
	if (lo && vcn < n->ext[lo - 1].vcn + n->ext[lo - 1].count)
		return &n->ext[lo - 1];
	return NULL;
}

/* Read and verify whole blocks. start and end are multiples of BLOCK. */
static int read_blocks(const struct node *n, unsigned char *buf, uint64_t start, uint64_t end)
{
	uint64_t len;

	for (uint64_t pos = start; pos < end; pos += len) {
		const struct extent *e = extent_at(n, pos / CLUSTER);
		unsigned char *to = buf + (pos - start);
		uint64_t inside;
		int err;

		if (!e || e->target == UNKNOWN) {
			complain("%s: the location of cluster %" PRIu64 " is unknown",
				 n->path, pos / CLUSTER);
			return -EIO;
		}
		inside = pos - e->vcn * CLUSTER;
		len = e->count * CLUSTER - inside;
		if (len > end - pos)
			len = end - pos;
		err = read_full(to, len, e->target + inside);
		if (err) {
			complain("%s: cannot read offset %" PRIu64 " (device offset %" PRIu64 "): %s",
				 n->path, pos, e->target + inside, strerror(-err));
			return -EIO;
		}
		if (e->csum && verify(n, e, to, len, pos))
			return -EIO;
	}
	return 0;
}

static int fs_read(const char *path, char *out, size_t size, off_t off, struct fuse_file_info *fi)
{
	const struct node *n = (const struct node *)(uintptr_t)fi->fh;
	uint64_t from = (uint64_t)off, start, end;
	unsigned char *buf;
	int ret;

	(void)path;
	if (off < 0)
		return -EINVAL;
	if (from >= n->size)
		return 0;
	if (size > n->size - from)
		size = n->size - from;
	start = from & ~(BLOCK - 1);
	end = (from + size + BLOCK - 1) & ~(BLOCK - 1);
	buf = malloc(end - start);
	if (!buf)
		return -ENOMEM;
	ret = read_blocks(n, buf, start, end);
	if (!ret) {
		memcpy(out, buf + (from - start), size);
		ret = (int)size;
	}
	free(buf);
	return ret;
}

static int fs_statfs(const char *path, struct statvfs *st)
{
	(void)path;
	memset(st, 0, sizeof(*st));
	st->f_bsize = st->f_frsize = CLUSTER;
	st->f_blocks = total_bytes / CLUSTER;
	st->f_files = node_count;
	st->f_namemax = 255;
	return 0;
}

static void *fs_init(struct fuse_conn_info *conn, struct fuse_config *cfg)
{
	(void)conn;
	cfg->kernel_cache = 1; /* the files never change */
	cfg->entry_timeout = cfg->attr_timeout = 3600;
	return NULL;
}

static const struct fuse_operations ops = {
	.init = fs_init,
	.getattr = fs_getattr,
	.readdir = fs_readdir,
	.open = fs_open,
	.read = fs_read,
	.statfs = fs_statfs,
};

int main(int argc, char **argv)
{
	struct fuse_args args = FUSE_ARGS_INIT(0, NULL);
	int ret;

	if (argc < 4 || argv[1][0] == '-') {
		fprintf(stderr, "usage: %s DEVICE MAPDIR MOUNTPOINT [-f] [-o options]\n", argv[0]);
		return 1;
	}
	openlog("refsmapfs", LOG_PID, LOG_DAEMON);
	dev = open(argv[1], O_RDONLY | O_CLOEXEC);
	if (dev < 0) {
		complain("%s: %s", argv[1], strerror(errno));
		return 1;
	}
	dev_size = (uint64_t)lseek(dev, 0, SEEK_END);
	if (dev_size > INT64_MAX)
		die("cannot get the size of the device");
	load_map(argv[2]);

	ret = fuse_opt_add_arg(&args, argv[0]);
	for (int i = 3; i < argc; i++)
		ret |= fuse_opt_add_arg(&args, argv[i]);
	/* Last, so that it wins over anything the user passed. */
	ret |= fuse_opt_add_arg(&args, "-oro,fsname=refsmapfs,default_permissions");
	if (ret)
		die("out of memory");
	ret = fuse_main(args.argc, args.argv, &ops, NULL);
	fuse_opt_free_args(&args);
	return ret;
}
