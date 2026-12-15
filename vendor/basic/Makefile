CC = gcc
CFLAGS = -Wall -g -DDEBUG
ifeq ($(shell uname -s),Darwin)
LDLIBS =
else
LDLIBS = -lcrypto
endif

ttorrent: main.o parse_metafile.o tracker.o bitfield.o message.o peer.o data.o policy.o torrent.o bterror.o log.o signal_hander.o bt_hash.o
	$(CC) $(LDFLAGS) -o $@ $^ $(LDLIBS)

test_client: tests/test_client.c parse_metafile.o tracker.o bitfield.o message.o peer.o data.o policy.o torrent.o bterror.o log.o signal_hander.o bt_hash.o
	$(CC) $(CPPFLAGS) $(CFLAGS) $(LDFLAGS) -I. -o $@ $^ $(LDLIBS)

.PHONY: clean test
test: test_client
	./test_client
clean:
	rm -f *.o ttorrent test_client

check-syntax:
	gcc -o nul -S ${CHK_SOURCES}
