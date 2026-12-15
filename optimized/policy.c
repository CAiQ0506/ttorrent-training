#include <errno.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>

#include "message.h"
#include "parse_metafile.h"
#include "policy.h"

long long total_down = 0, total_up = 0;
float total_down_rate = 0, total_up_rate = 0;
int total_peers = 0;

extern int end_mode, piece_length, last_piece_index, last_piece_count, last_slice_len;
extern Bitmap *bitmap;
extern Peer *peer_head;

struct Policy {
    PolicyConfig config;
    uint32_t piece_rng, peer_rng;
    int piece_count;
    unsigned char *reserved;
    double last_sample, next_probe;
    int has_sample;
};

typedef struct {
    uint32_t *rng;
    double epsilon;
    unsigned count;
    int explore;
    double best_score;
    int best, sampled;
} Choice;

static uint32_t random_word(uint32_t *state)
{
    uint32_t n = *state;
    n ^= n << 13;
    n ^= n >> 17;
    n ^= n << 5;
    return *state = n;
}

static unsigned uniform_index(uint32_t *state, unsigned bound)
{
    /* xorshift32 traverses nonzero words. Map that range to 0..UINT32_MAX-1. */
    const uint32_t accepted = UINT32_MAX - UINT32_MAX % bound;
    uint32_t n;
    do {
        n = random_word(state) - 1;
    } while (n >= accepted);
    return n % bound;
}

static Choice begin_choice(uint32_t *rng, double epsilon)
{
    return (Choice){.rng = rng, .epsilon = epsilon, .best = -1, .sampled = -1};
}

static void consider(Choice *choice, int candidate, double score)
{
    if (choice->count == 0)
        choice->explore = choice->epsilon == 1 ||
            (choice->epsilon > 0 && (random_word(choice->rng) - 1) / (double)UINT32_MAX < choice->epsilon);
    if (choice->count == 0 || score > choice->best_score) {
        choice->best = candidate;
        choice->best_score = score;
    }
    choice->count++;
    if (choice->explore && uniform_index(choice->rng, choice->count) == 0)
        choice->sampled = candidate;
}

static int chosen(const Choice *choice)
{
    return choice->explore ? choice->sampled : choice->best;
}

Policy *policy_create(PolicyConfig config, int piece_count)
{
    if (piece_count <= 0 || !isfinite(config.piece_epsilon) ||
        !isfinite(config.peer_epsilon) || config.piece_epsilon < 0 ||
        config.piece_epsilon > 1 || config.peer_epsilon < 0 || config.peer_epsilon > 1)
        return NULL;

    Policy *policy = calloc(1, sizeof(*policy));
    if (policy == NULL)
        return NULL;
    policy->reserved = calloc((size_t)piece_count, sizeof(*policy->reserved));
    if (policy->reserved == NULL) {
        free(policy);
        return NULL;
    }
    policy->config = config;
    policy->piece_rng = config.seed ? config.seed : 1;
    policy->peer_rng = config.seed ^ UINT32_C(0x9e3779b9);
    if (!policy->peer_rng)
        policy->peer_rng = 1;
    policy->piece_count = piece_count;
    return policy;
}

static int read_epsilon(const char *key, double *value)
{
    const char *text = getenv(key);
    if (text == NULL)
        return 0;
    char *end;
    errno = 0;
    *value = strtod(text, &end);
    if (errno || end == text || *end || !isfinite(*value) || *value < 0 || *value > 1) {
        fprintf(stderr, "%s must be a number in [0,1]\n", key);
        return -1;
    }
    return 0;
}

Policy *policy_create_from_environment(int piece_count)
{
    PolicyConfig config = {.piece_epsilon = .10, .peer_epsilon = .20, .seed = 1};
    if (read_epsilon("TTORRENT_PIECE_EPS", &config.piece_epsilon) ||
        read_epsilon("TTORRENT_PEER_EPS", &config.peer_epsilon))
        return NULL;
    const char *seed = getenv("TTORRENT_POLICY_SEED");
    if (seed != NULL) {
        char *end;
        errno = 0;
        unsigned long value = strtoul(seed, &end, 10);
        if (errno || seed[0] < '0' || seed[0] > '9' || *end || value > UINT32_MAX) {
            fprintf(stderr, "TTORRENT_POLICY_SEED must be a uint32\n");
            return NULL;
        }
        config.seed = (uint32_t)value;
    }
    const char *trace = getenv("TTORRENT_POLICY_TRACE");
    config.trace = trace != NULL && strcmp(trace, "1") == 0;
    Policy *policy = policy_create(config, piece_count);
    if (policy == NULL)
        fprintf(stderr, "Cannot allocate strategy state for %d pieces\n", piece_count);
    return policy;
}

void policy_destroy(Policy *policy)
{
    if (policy == NULL)
        return;
    free(policy->reserved);
    free(policy);
}

int policy_choose_piece(Policy *policy, const Bitmap *owned, const Peer *source,
                        const Peer *peers, int *duplicate)
{
    *duplicate = 0;
    if (policy == NULL || owned == NULL || source == NULL || source->state != DATA ||
        policy->piece_count != owned->valid_length || source->peer_choking ||
        source->am_interested != 1 || is_interested(&source->bitmap, owned) != 1)
        return -1;

    memset(policy->reserved, 0, (size_t)policy->piece_count);
    for (const Peer *p = peers; p != NULL; p = p->next) {
        if (p->state != DATA || p->peer_choking)
            continue;
        for (const Request_piece *r = p->Request_piece_head; r != NULL; r = r->next)
            if (r->index >= 0 && r->index < policy->piece_count)
                policy->reserved[r->index] = 1;
    }

    Choice choices[2] = {begin_choice(&policy->piece_rng, policy->config.piece_epsilon)};
    choices[1] = choices[0];
    for (int i = 0; i < policy->piece_count; ++i) {
        if (get_bit_value(owned, i) != 0 ||
            get_bit_value(&source->bitmap, i) != 1)
            continue;
        unsigned holders = 1;
        for (const Peer *p = peers; p != NULL; p = p->next)
            if (p != source && p->state == DATA && get_bit_value(&p->bitmap, i) == 1)
                holders++;
        consider(&choices[policy->reserved[i]], i, -(double)holders);
    }
    const Choice *decision = choices[0].count ? &choices[0] : &choices[1];
    int index = chosen(decision);
    *duplicate = index >= 0 && decision == &choices[1];
    if (policy->config.trace && index >= 0)
        fprintf(stderr, "policy piece=%d best=%d pool=%u explore=%d duplicate=%d\n",
                index, decision->best, decision->count, decision->explore, *duplicate);
    return index;
}

static int upload_candidate(const Peer *peer)
{
    return peer->state == DATA && peer->peer_interested;
}

static double contribution(const Peer *peer, int complete)
{
    return complete ? peer->up_rate : peer->down_rate;
}

static void sample_rates(Policy *policy, Peer *peers, double now)
{
    if (!policy->has_sample) {
        policy->last_sample = now;
        policy->has_sample = 1;
        return;
    }
    double elapsed = now - policy->last_sample;
    if (elapsed < POLICY_RATE_SECONDS)
        return;
    for (Peer *p = peers; p != NULL; p = p->next) {
        p->down_rate = .5 * p->down_rate + .5 * (p->down_count / elapsed);
        p->up_rate = .5 * p->up_rate + .5 * (p->up_count / elapsed);
        p->down_count = p->up_count = 0;
    }
    policy->last_sample = now;
}

static int set_choke(Peer *peer, int blocked)
{
    if (create_chock_interested_msg(blocked ? 0 : 1, peer) != 0)
        return -1;
    peer->am_choking = blocked;
    if (blocked)
        cancel_requested_list(peer);
    return 0;
}

void policy_tick(Policy *policy, Peer *peers, double now, int complete)
{
    sample_rates(policy, peers, now);

    /* Four greedy slots plus one separately timed probe, as in chapter 13. */
    for (Peer *p = peers; p != NULL; p = p->next)
        p->policy_regular = 0;
    for (int slot = 0; slot < POLICY_REGULAR_SLOTS; ++slot) {
        Peer *best = NULL;
        for (Peer *p = peers; p != NULL; p = p->next) {
            if (upload_candidate(p) && !p->policy_regular &&
                (best == NULL || contribution(p, complete) > contribution(best, complete)))
                best = p;
        }
        if (best == NULL)
            break;
        best->policy_regular = 1;
    }

    Peer *probe = NULL;
    for (Peer *p = peers; p != NULL; p = p->next) {
        if (p->policy_probe && upload_candidate(p) && !p->policy_regular)
            probe = p;
        p->policy_probe = 0;
    }

    if (probe == NULL || now >= policy->next_probe) {
        Choice choices = begin_choice(&policy->peer_rng, policy->config.peer_epsilon);
        int index = 0;
        for (Peer *p = peers; p != NULL; p = p->next, index++)
            if (upload_candidate(p) && !p->policy_regular)
                consider(&choices, index, contribution(p, complete));
        int selected = chosen(&choices);
        probe = NULL;
        index = 0;
        for (Peer *p = peers; p != NULL && selected >= 0; p = p->next, index++)
            if (index == selected) {
                probe = p;
                break;
            }
        if (probe != NULL) {
            policy->next_probe = now + POLICY_PROBE_SECONDS;
            if (policy->config.trace)
                fprintf(stderr, "policy probe=%s pool=%u explore=%d best=%d selected=%d\n",
                        probe->ip, choices.count, choices.explore, choices.best, selected);
        }
    }
    if (probe != NULL)
        probe->policy_probe = 1;

    /* Revoke first. If a control message cannot fit, count the old grant
     * against the limit and retry on a later event-loop iteration. */
    int granted = 0;
    for (Peer *p = peers; p != NULL; p = p->next) {
        if (p->state != DATA || p->am_choking)
            continue;
        if (!p->policy_regular && !p->policy_probe)
            set_choke(p, 1);
        granted += !p->am_choking;
    }
    for (Peer *p = peers; p != NULL && granted < POLICY_REGULAR_SLOTS + 1; p = p->next) {
        if (p->am_choking && (p->policy_regular || p->policy_probe) && set_choke(p, 0) == 0)
            granted++;
    }
}

int compute_total_rate(void)
{
    total_peers = 0;
    total_down = total_up = 0;
    total_down_rate = total_up_rate = 0;
    for (Peer *p = peer_head; p != NULL; p = p->next) {
        total_down += p->down_total;
        total_up += p->up_total;
        total_down_rate += p->down_rate;
        total_up_rate += p->up_rate;
        total_peers++;
    }
    return 0;
}

int create_req_slice_msg(Peer *node)
{
    const int block_size = 16 * 1024;
    if (node == NULL || node->state != DATA || node->peer_choking ||
        node->am_interested != 1 || is_interested(&node->bitmap, bitmap) != 1)
        return -1;

    Request_piece **tail = &node->Request_piece_head;
    Request_piece *last = NULL;
    while (*tail != NULL) {
        last = *tail;
        tail = &last->next;
    }

    int index, duplicate = 0;
    int begin = 0, limit = 4;
    if (last != NULL) {
        index = last->index;
        begin = last->begin + last->length;
        limit = 1;
    } else {
        index = policy_choose_piece(node->policy, bitmap, node, peer_head, &duplicate);
        if (index < 0)
            return -1;
    }

    int piece_bytes = index == last_piece_index
        ? (last_piece_count - 1) * block_size + last_slice_len : piece_length;
    for (int sent = 0; sent < limit && begin < piece_bytes; sent++) {
        int remaining = piece_bytes - begin;
        int length = remaining < block_size ? remaining : block_size;
        Request_piece *request = malloc(sizeof(*request));
        if (request == NULL)
            return -1;
        if (create_request_msg(index, begin, length, node) != 0) {
            free(request);
            return -1;
        }
        *request = (Request_piece){index, begin, length, NULL};
        *tail = request;
        tail = &request->next;
        begin += length;
        if (duplicate)
            end_mode = 1;
    }
    return 0;
}
