#include <assert.h>
#include <stdio.h>
#include <stdlib.h>

#include "policy.h"

static void test_piece_sweep(void)
{
    unsigned char local_bits = 0x80, source_bits = 0xf0, second_bits = 0x30;
    Bitmap local = {.bitfield = &local_bits, .valid_length = 5, .bitfield_length = 1};
    Peer second = {.state = DATA, .bitmap = {&second_bits, 1, 5}};
    Peer source = {.state = DATA, .am_interested = 1, .bitmap = {&source_bits, 1, 5},
                   .next = &second};
    const double epsilons[] = {0, .1, .2, .5, 1};
    for (int e = 0; e < 5; ++e) {
        int counts[5] = {0};
        Policy *policy = policy_create((PolicyConfig){.piece_epsilon = epsilons[e],
                                                       .seed = 12345}, 5);
        assert(policy != NULL);
        for (int trial = 0; trial < 6000; ++trial) {
            int duplicate;
            int piece = policy_choose_piece(policy, &local, &source, &source, &duplicate);
            assert(piece >= 1 && piece <= 3 && !duplicate);
            counts[piece]++;
        }
        double p_best = 1 - epsilons[e] + epsilons[e] / 3;
        assert(abs(counts[1] - (int)(6000 * p_best)) < 155);
        assert(abs(counts[2] - counts[3]) < 155);
        if (e == 0)
            assert(counts[1] == 6000);
        printf("SWEEP,%.2f,6000,%d,%d,%d\n", epsilons[e], counts[1], counts[2], counts[3]);
        policy_destroy(policy);
    }
    puts("PASS epsilon: rarest at zero, uniform at one, never owned or unavailable");
}

static unsigned grant_mask(Peer peers[], int count)
{
    unsigned mask = 0;
    for (int i = 0; i < count; ++i)
        if (!peers[i].am_choking)
            mask |= 1U << i;
    return mask;
}

static void test_probe_sweep(void)
{
    enum { peer_count = 7, trials = 3000 };
    const double epsilons[] = {0, .2, 1};
    for (int e = 0; e < 3; ++e) {
        int counts[peer_count] = {0};
        char wire[peer_count][5];
        for (unsigned trial = 0; trial < trials; ++trial) {
            Peer peers[peer_count] = {0};
            for (int i = 0; i < peer_count; ++i) {
                peers[i].state = DATA;
                peers[i].am_choking = 1;
                peers[i].peer_interested = 1;
                peers[i].out_msg = wire[i];
                peers[i].down_rate = 700 - 100 * i;
                peers[i].next = i + 1 < peer_count ? &peers[i + 1] : NULL;
            }
            Policy *policy = policy_create((PolicyConfig){.peer_epsilon = epsilons[e],
                .seed = UINT32_C(2654435761) * (trial + 1)}, 1);
            assert(policy != NULL);
            policy_tick(policy, peers, 0, 0);
            assert((grant_mask(peers, peer_count) & 0x0f) == 0x0f);
            for (int i = 0; i < peer_count; ++i)
                counts[i] += peers[i].policy_probe;
            policy_destroy(policy);
        }
        assert(counts[0] + counts[1] + counts[2] + counts[3] == 0);
        assert(counts[4] + counts[5] + counts[6] == trials);
        assert(abs(counts[4] - (int)(trials * (1 - epsilons[e] + epsilons[e] / 3))) < 115);
        if (e == 0)
            assert(counts[4] == trials);
        printf("PROBE_SWEEP,%.2f,%d,%d,%d,%d\n", epsilons[e], trials, counts[4], counts[5], counts[6]);
    }
    puts("PASS probe epsilon: four greedy slots stay fixed while extra-slot choices vary");
}

static void test_choke(void)
{
    enum { count = 7 };
    Peer peers[count] = {0};
    char wire[count][MSG_SIZE];
    for (int i = 0; i < count; ++i) {
        peers[i].state = DATA;
        peers[i].next = i + 1 < count ? &peers[i + 1] : NULL;
        peers[i].am_choking = 1;
        peers[i].peer_choking = 1;
        peers[i].peer_interested = i != 6;
        peers[i].out_msg = wire[i];
        peers[i].down_rate = 600 - 100 * i;
    }
    Policy *policy = policy_create((PolicyConfig){0}, 1);
    assert(policy != NULL);
    policy_tick(policy, peers, 0, 0);
    assert(grant_mask(peers, count) == 0x1f && peers[4].policy_probe);
    assert(wire[0][4] == 1 && peers[0].msg_len == 5);

    peers[5].down_count = 2000;
    /* The probe remains in place between its deadlines. */
    policy_tick(policy, peers, 10, 0);
    assert(peers[4].policy_probe && !peers[5].policy_regular);
    assert(peers[5].down_rate == 150 && peers[0].down_rate == 300);
    policy_tick(policy, peers, 20, 0);

    peers[4].Requested_piece_head = malloc(sizeof(Request_piece));
    assert(peers[4].Requested_piece_head != NULL);
    *peers[4].Requested_piece_head = (Request_piece){0};
    peers[4].msg_len = MSG_SIZE;
    policy_tick(policy, peers, 30, 0);
    assert(peers[5].policy_probe && peers[5].am_choking);
    assert(grant_mask(peers, count) == 0x1f && peers[4].Requested_piece_head != NULL);
    peers[4].msg_len = 0;
    policy_tick(policy, peers, 30.1, 0);
    assert(grant_mask(peers, count) == 0x2f && peers[4].Requested_piece_head == NULL);
    assert(wire[4][4] == 0 && wire[5][4] == 1);
    puts("PASS choke: interest direction, 4+1, EWMA, 30s probe and revoke-before-grant");

    peers[6].peer_interested = 1;
    peers[6].up_rate = 10;
    policy_tick(policy, peers, 30.2, 1);
    assert(peers[6].policy_regular && peers[6].am_choking == 0);
    puts("PASS choke: complete-mode uses upload score");
    policy_destroy(policy);
}

int main(void)
{
    test_piece_sweep();
    test_probe_sweep();
    test_choke();
    return 0;
}
