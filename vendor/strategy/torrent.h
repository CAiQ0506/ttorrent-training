#ifndef TORRENT_H
#define TORRENT_H

#include "tracker.h"

// 负责与所有Peer收发数据、交换消息
struct Policy;
int download_upload_with_peers(struct Policy *policy);

int  print_peer_list();
void print_process_info();

void clear_connect_tracker();
void clear_connect_peer();
void clear_tracker_response();
void release_memory_in_torrent();

#endif