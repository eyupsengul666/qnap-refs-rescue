// SPDX-License-Identifier: GPL-2.0-or-later
#include "crc.h"

#include <string.h>

#define POLY64 0x9A6C9329AC4BC9B5ULL
#define POLY32C 0x82F63B78U

static uint64_t t64[8][256];
static uint32_t t32[256];

/* Runs before main() / on dlopen(), so the tables need no locking. */
__attribute__((constructor)) static void build_tables(void)
{
	for (int i = 0; i < 256; i++) {
		uint64_t a = i;
		uint32_t b = i;

		for (int bit = 0; bit < 8; bit++) {
			a = (a >> 1) ^ ((a & 1) ? POLY64 : 0);
			b = (b >> 1) ^ ((b & 1) ? POLY32C : 0);
		}
		t64[0][i] = a;
		t32[i] = b;
	}
	for (int i = 0; i < 256; i++)
		for (int k = 1; k < 8; k++)
			t64[k][i] = (t64[k - 1][i] >> 8) ^ t64[0][t64[k - 1][i] & 255];
}

uint64_t crc64_refs(const void *data, size_t len)
{
	const uint8_t *p = data;
	uint64_t r = ~0ULL;

	/* slicing-by-8, little endian only */
	for (; len >= 8; len -= 8, p += 8) {
		uint64_t w;

		memcpy(&w, p, 8);
		r ^= w;
		r = t64[7][r & 255] ^ t64[6][(r >> 8) & 255] ^
		    t64[5][(r >> 16) & 255] ^ t64[4][(r >> 24) & 255] ^
		    t64[3][(r >> 32) & 255] ^ t64[2][(r >> 40) & 255] ^
		    t64[1][(r >> 48) & 255] ^ t64[0][r >> 56];
	}
	while (len--)
		r = t64[0][(r ^ *p++) & 255] ^ (r >> 8);
	return ~r;
}

uint32_t crc32c_raw(const void *data, size_t len)
{
	const uint8_t *p = data;
	uint32_t r = ~0U;

	while (len--)
		r = t32[(r ^ *p++) & 255] ^ (r >> 8);
	return r;
}
