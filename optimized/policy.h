#ifndef POLICY_H
#define POLICY_H

#include <stdint.h>
#include "peer.h"

#define POLICY_REGULAR_SLOTS 4
#define POLICY_RATE_SECONDS 10
#define POLICY_PROBE_SECONDS 30

typedef struct Policy Policy;
typedef struct {
    double piece_epsilon;
    double peer_epsilon;
    uint32_t seed;
    int trace;
} PolicyConfig;

Policy *policy_create(PolicyConfig config, int piece_count);
Policy *policy_create_from_environment(int piece_count);
void policy_destroy(Policy *policy);
void policy_tick(Policy *policy, Peer *peers, double now, int complete);
int policy_choose_piece(Policy *policy, const Bitmap *owned, const Peer *source,
                        const Peer *peers, int *duplicate);
int create_req_slice_msg(Peer *peer);
int compute_total_rate(void);

#endif
