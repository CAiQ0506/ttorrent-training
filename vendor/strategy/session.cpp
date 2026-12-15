#include <cstdio>
#include <memory>

extern "C" {
#include "bitfield.h"
#include "data.h"
#include "parse_metafile.h"
#include "policy.h"
#include "session.h"
#include "signal_hander.h"
#include "torrent.h"
}

namespace {

class StrategyManager final {
public:
    bool configure(int piece_count)
    {
        policy_.reset(policy_create_from_environment(piece_count));
        return policy_ != nullptr;
    }

    Policy *borrow() const { return policy_.get(); }

private:
    std::unique_ptr<Policy, decltype(&policy_destroy)> policy_{nullptr, policy_destroy};
};

class TorrentSession final {
public:
    explicit TorrentSession(char *metafile) : metafile_(metafile) {}
    TorrentSession(const TorrentSession &) = delete;
    TorrentSession &operator=(const TorrentSession &) = delete;

    ~TorrentSession()
    {
        if (ready_)
            do_clear_work();
    }

    int run()
    {
        if (set_signal_hander() != 0 || parse_metafile(metafile_) != 0)
            return -1;
        if (!strategy_.configure(pieces_length / 20))
            return -1;
        if (create_files() != 0 || create_bitfield() != 0 || create_btcache() != 0) {
            std::fprintf(stderr, "Failed to initialize files, bitmap or block cache\n");
            return -1;
        }
        ready_ = true;
        return download_upload_with_peers(strategy_.borrow());
    }

private:
    char *metafile_;
    StrategyManager strategy_;
    bool ready_ = false;
};

} // namespace

int torrent_session_run(char *metafile)
{
    TorrentSession session(metafile);
    return session.run();
}
