CC = gcc
CXX = g++
CXXFLAGS = -std=c++17 -Wall -g -DDEBUG
CFLAGS = -Wall -g -DDEBUG
ifeq ($(shell uname -s),Darwin)
LDLIBS =
else
LDLIBS = -lcrypto
endif

ttorrent: main.o session.o parse_metafile.o tracker.o bitfield.o message.o peer.o data.o policy.o torrent.o bterror.o log.o signal_hander.o bt_hash.o
	$(CXX) $(LDFLAGS) -o $@ $^ $(LDLIBS)

session.o: session.cpp session.h policy.h

test_client: tests/test_client.c parse_metafile.o tracker.o bitfield.o message.o peer.o data.o policy.o torrent.o bterror.o log.o signal_hander.o bt_hash.o
	$(CC) $(CPPFLAGS) $(CFLAGS) $(LDFLAGS) -I. -o $@ $^ $(LDLIBS)

.PHONY: clean test
test_strategy: tests/test_strategy.c parse_metafile.o tracker.o bitfield.o message.o peer.o data.o policy.o torrent.o bterror.o log.o signal_hander.o bt_hash.o
	$(CC) $(CPPFLAGS) $(CFLAGS) $(LDFLAGS) -I. -o $@ $^ $(LDLIBS)

test: test_client test_strategy
	./test_client
	./test_strategy
clean:
	rm -f *.o ttorrent test_client test_strategy

check-syntax:
	gcc -o nul -S ${CHK_SOURCES}
