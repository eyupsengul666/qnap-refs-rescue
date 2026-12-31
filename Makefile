CC      ?= cc
CFLAGS  ?= -O2 -g -fstack-protector-strong
LDFLAGS ?= -Wl,-z,relro,-z,now
PYTHON  ?= python3
WARN    := -std=gnu11 -Wall -Wextra -Wshadow
DEFS    := -D_FILE_OFFSET_BITS=64
FUSE    := $(shell pkg-config --cflags --libs fuse3 2>/dev/null)
COMPILE  = $(CC) $(CPPFLAGS) $(DEFS) $(CFLAGS) $(WARN)

all: build/libcrc.so build/refsmapfs

build/libcrc.so: src/crc.c src/crc.h
	@mkdir -p build
	$(COMPILE) -fPIC -shared $(LDFLAGS) -o $@ src/crc.c

build/refsmapfs: src/refsmapfs.c src/crc.c src/crc.h
	@mkdir -p build
	@test -n "$(FUSE)" || { echo "libfuse3 headers not found (apt install libfuse3-dev pkg-config)"; exit 1; }
	$(COMPILE) -fPIE -pie $(LDFLAGS) -o $@ src/refsmapfs.c src/crc.c $(FUSE) -pthread

# The same program with the address and undefined behaviour sanitizers.
build/refsmapfs-san: src/refsmapfs.c src/crc.c src/crc.h
	@mkdir -p build
	$(CC) $(DEFS) -O1 -g $(WARN) -fsanitize=address,undefined -fno-sanitize-recover=all \
		-o $@ src/refsmapfs.c src/crc.c $(FUSE) -pthread

test: all
	$(PYTHON) -m unittest discover -s tests -v

# Fails instead of skipping when FUSE or rsync is missing.
test-all: all build/refsmapfs-san
	REQUIRE_ALL=1 $(PYTHON) -m unittest discover -s tests
	REQUIRE_ALL=1 REFSMAPFS=build/refsmapfs-san $(PYTHON) -m unittest discover -s tests -k Mounted -k MapFormat

clean:
	rm -rf build

.PHONY: all test test-all clean
