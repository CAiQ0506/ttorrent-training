"""Run a BitTorrent v1 download through an HTTP Tracker and TCP seed on loopback."""
import argparse
import hashlib
import http.server
import socket
import struct
import subprocess
import threading
from pathlib import Path
from urllib.parse import unquote_to_bytes, urlsplit


def bencode(value):
    if isinstance(value, int):
        return f"i{value}e".encode()
    if isinstance(value, bytes):
        return str(len(value)).encode() + b":" + value
    if isinstance(value, list):
        return b"l" + b"".join(map(bencode, value)) + b"e"
    return b"d" + b"".join(bencode(key) + bencode(value[key]) for key in sorted(value)) + b"e"


def read_exact(conn, size):
    result = bytearray()
    while len(result) < size:
        data = conn.recv(size - len(result))
        if not data:
            raise EOFError
        result.extend(data)
    return bytes(result)


def frame(message_id, body=b""):
    return struct.pack("!IB", len(body) + 1, message_id) + body


def run(client, directory, first_size, second_size):
    directory.mkdir(parents=True, exist_ok=False)
    piece_length = 32768
    alpha = hashlib.shake_256(b"course demo alpha").digest(first_size)
    beta = hashlib.shake_256(b"course demo beta").digest(second_size)
    content = alpha + beta
    pieces = [content[i:i + piece_length] for i in range(0, len(content), piece_length)]
    info = {
        b"files": [
            {b"length": len(alpha), b"path": [b"alpha.bin"]},
            {b"length": len(beta), b"path": [b"beta.bin"]},
        ],
        b"name": b"course-data",
        b"piece length": piece_length,
        b"pieces": b"".join(hashlib.sha1(part).digest() for part in pieces),
    }
    info_hash = hashlib.sha1(bencode(info)).digest()
    events = []
    errors = []
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(20)
        port = listener.getsockname()[1]

        class Tracker(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                query = dict(x.split("=", 1) for x in urlsplit(self.path).query.split("&"))
                if unquote_to_bytes(query.get("info_hash", "")) != info_hash:
                    self.send_error(400)
                    return
                compact_peer = socket.inet_aton("127.0.0.1") + struct.pack("!H", port)
                response = bencode({b"interval": 1800, b"peers": compact_peer})
                self.send_response(200)
                self.send_header("Content-Length", str(len(response)))
                self.end_headers()
                self.wfile.write(response)
                events.append("Tracker announce verified")

            def log_message(self, *args):
                pass

        def seed():
            try:
                conn, _ = listener.accept()
                with conn:
                    conn.settimeout(20)
                    identity = b"\x13BitTorrent protocol" + bytes(8) + info_hash
                    client_handshake = read_exact(conn, 68)
                    assert client_handshake[:48] == identity
                    events.append("Peer handshake verified")
                    availability = ((1 << len(pieces)) - 1) << (8 - len(pieces))
                    conn.sendall(identity + b"-LC0001-seedpeer0001" + frame(5, bytes([availability])))
                    while True:
                        (length,) = struct.unpack("!I", read_exact(conn, 4))
                        if not length:
                            continue
                        body = read_exact(conn, length)
                        if body[0] == 2:
                            conn.sendall(frame(1))
                        elif body[0] == 6:
                            index, offset, size = struct.unpack("!III", body[1:])
                            block = pieces[index][offset:offset + size]
                            assert len(block) == size and 0 < size <= 16384
                            events.append(f"piece={index} offset={offset} bytes={size}")
                            conn.sendall(frame(7, struct.pack("!II", index, offset) + block))
            except EOFError:
                pass
            except Exception as exc:
                errors.append(repr(exc))

        with http.server.HTTPServer(("127.0.0.1", 0), Tracker) as tracker:
            tracker_thread = threading.Thread(target=tracker.serve_forever, daemon=True)
            peer_thread = threading.Thread(target=seed, daemon=True)
            tracker_thread.start()
            peer_thread.start()
            announce = f"http://127.0.0.1:{tracker.server_port}/announce".encode()
            (directory / "local.torrent").write_bytes(bencode({b"announce": announce, b"info": info}))
            with (directory / "client.log").open("wb") as log:
                result = subprocess.run(["stdbuf", "-oL", str(client), "local.torrent"],
                                        cwd=directory, stdout=log, stderr=subprocess.STDOUT,
                                        timeout=25)
            tracker.shutdown()
            peer_thread.join(1)

    for event in events:
        print(event)
    assert result.returncode == 0 and not errors, (result.returncode, errors)
    assert "Tracker announce verified" in events and "Peer handshake verified" in events
    assert b"All Files Downloaded Successfully" in (directory / "client.log").read_bytes()
    for name, expected in (("alpha.bin", alpha), ("beta.bin", beta)):
        actual = (directory / "course-data" / name).read_bytes()
        assert actual == expected
        print(f"PASS {name} bytes={len(actual)} sha256={hashlib.sha256(actual).hexdigest()}")
    print(f"PASS {len(pieces)} pieces, {len(content)} bytes")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("client", type=Path)
    parser.add_argument("output", type=Path, help="New directory for torrent, log and downloaded files")
    parser.add_argument("--exact", action="store_true", help="Make the final piece exactly 32768 bytes")
    args = parser.parse_args()
    run(args.client.resolve(), args.output.resolve(), 25000, 7768 if args.exact else 45853)
