/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef CRC_H
#define CRC_H

#include <stddef.h>
#include <stdint.h>

/* CRC-64/NVME, used by ReFS for metadata pages and integrity streams. */
uint64_t crc64_refs(const void *data, size_t len);

/* CRC-32C without the final inversion, used by dm-thin. */
uint32_t crc32c_raw(const void *data, size_t len);

#endif
