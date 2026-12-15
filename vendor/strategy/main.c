#include <stdio.h>
#include <stdlib.h>
#include "session.h"

int main(int argc, char *argv[])
{
    if (argc != 2) {
        fprintf(stderr, "usage: %s metafile\n", argv[0]);
        return EXIT_FAILURE;
    }
    return torrent_session_run(argv[1]) == 0 ? EXIT_SUCCESS : EXIT_FAILURE;
}
