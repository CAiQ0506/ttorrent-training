#include <assert.h>
#include <stdio.h>
#include <string.h>

#include "bitfield.h"
#include "bt_hash.h"
#include "message.h"
#include "parse_metafile.h"
#include "peer.h"
#include "policy.h"

extern Bitmap *bitmap;
extern Peer *peer_head;
extern int end_mode, last_piece_index, last_piece_count, last_slice_len;

static void test_hash(void)
{
    static const byte abc_sha1[] = {
        0xa9, 0x99, 0x3e, 0x36, 0x47, 0x06, 0x81, 0x6a, 0xba, 0x3e,
        0x25, 0x71, 0x78, 0x50, 0xc2, 0x6c, 0x9c, 0xd0, 0xd8, 0x9d
    };
    byte abc[] = "abc";
    bt_hash_t *hash = bt_hash_new();
    assert(hash != NULL);
    bt_hash_update(hash, abc, 1);
    bt_hash_update(hash, abc + 1, 2);
    assert(bt_hash_size(hash) == sizeof(abc_sha1));
    assert(memcmp(bt_hash_data(hash), abc_sha1, sizeof(abc_sha1)) == 0);
    assert(memcmp(bt_hash_data(hash), abc_sha1, sizeof(abc_sha1)) == 0);
    bt_hash_destroy(&hash);
    assert(hash == NULL);
    puts("PASS sha1 abc: split updates and repeated final read");
}

static void test_bitfield(void)
{
    unsigned char remote[] = {0x01, 0x7f};
    unsigned char local[] = {0x00, 0x00};
    Bitmap self = {.bitfield = local, .valid_length = 8, .bitfield_length = 1};
    Bitmap other = {.bitfield = remote, .valid_length = 8, .bitfield_length = 1};
    assert(is_interested(&other, &self) == 1);
    assert(is_interested(&self, &other) == 0);
    puts("PASS bitfield: eighth bit and direction");

    self.valid_length = other.valid_length = 9;
    self.bitfield_length = other.bitfield_length = 2;
    local[0] = 0x01;
    assert(is_interested(&other, &self) == 0);
    remote[1] = 0x80;
    assert(is_interested(&other, &self) == 1);
    other.valid_length = 8;
    assert(is_interested(&other, &self) == -1);
    puts("PASS bitfield: tail padding ignored and incompatible maps rejected");
}

static void test_requests(void)
{
    char wire[MSG_SIZE];
    unsigned char local = 0x80, remote = 0xe0;
    Bitmap owned = {.bitfield = &local, .valid_length = 3, .bitfield_length = 1};
    Peer peer = {.state = DATA, .am_interested = 1, .out_msg = wire};
    Policy *policy = policy_create((PolicyConfig){0}, 3);
    assert(policy != NULL);
    peer.policy = policy;
    peer.bitmap = (Bitmap){.bitfield = &remote, .valid_length = 3, .bitfield_length = 1};
    Request_piece pending = {.index = 1, .begin = 0, .length = 16384};
    Peer reserved = {.state = DATA, .Request_piece_head = &pending, .next = &peer};
    bitmap = &owned;
    peer_head = &reserved;
    piece_length = 32768;
    last_piece_index = 2;
    last_piece_count = 1;
    last_slice_len = 5317;

    assert(create_req_slice_msg(&peer) == 0);
    assert(peer.Request_piece_head->index == 2);
    assert(peer.Request_piece_head->begin == 0);
    assert(peer.Request_piece_head->length == 5317);
    assert(peer.Request_piece_head->next == NULL);
    const unsigned char expected[] = {
        0, 0, 0, 13, 6, 0, 0, 0, 2, 0, 0, 0, 0, 0, 0, 0x14, 0xc5
    };
    assert(peer.msg_len == sizeof(expected));
    assert(memcmp(wire, expected, sizeof(expected)) == 0);
    assert(create_req_slice_msg(&peer) == 0);
    assert(peer.msg_len == sizeof(expected));
    cancel_request_list(&peer);
    puts("PASS scheduler: skip owned/reserved indices and encode a 5317-byte tail");

    remote = 0x40;
    peer.msg_len = 0;
    assert(create_req_slice_msg(&peer) == 0);
    assert(end_mode == 1 && peer.Request_piece_head->index == 1);
    assert(peer.Request_piece_head->next->begin == 16384);
    assert(peer.Request_piece_head->next->next == NULL);
    cancel_request_list(&peer);
    puts("PASS scheduler: duplicate only an available reserved piece");

    reserved.Request_piece_head = NULL;
    peer.msg_len = MSG_SIZE - 16;
    assert(create_req_slice_msg(&peer) == -1);
    assert(peer.Request_piece_head == NULL);
    peer.msg_len = 0;
    peer.peer_choking = 1;
    assert(create_req_slice_msg(&peer) == -1 && peer.msg_len == 0);
    peer.peer_choking = 0;
    remote = 0x80;
    assert(create_req_slice_msg(&peer) == -1 && peer.msg_len == 0);
    puts("PASS scheduler: full buffer, choke, and no missing piece leave queue unchanged");

    policy_destroy(policy);
    bitmap = NULL;
    peer_head = NULL;
}

static void test_message_boundary(void)
{
    unsigned char wire[] = {0, 0, 0, 0, 0, 0, 0, 1, 1};
    int ok_length = 0;
    assert(is_complete_message(wire, sizeof(wire), &ok_length) == 1);
    assert(ok_length == sizeof(wire));
    assert(is_complete_message(wire, sizeof(wire) - 1, &ok_length) == -1);
    assert(ok_length == 4);
    puts("PASS message framing: preserve complete prefix on short TCP read");
}

int main(void)
{
    test_hash();
    test_bitfield();
    test_requests();
    test_message_boundary();
    return 0;
}
