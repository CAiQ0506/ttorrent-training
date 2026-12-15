"""Display the verified, on-disk progress of a real local BitTorrent transfer."""
import argparse
import asyncio
from contextlib import suppress
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import struct
from tempfile import TemporaryDirectory
import threading
from urllib.parse import unquote_to_bytes, urlsplit

ROOT = Path(__file__).resolve().parent
PART = 32768
FILES = {"alpha.bin": 153600, "beta.bin": 204801}


def bencode(value):
    if isinstance(value, int):
        return f"i{value}e".encode()
    if isinstance(value, bytes):
        return str(len(value)).encode() + b":" + value
    if isinstance(value, list):
        return b"l" + b"".join(map(bencode, value)) + b"e"
    return b"d" + b"".join(bencode(k) + bencode(value[k]) for k in sorted(value)) + b"e"


def frame(kind, body=b""):
    return struct.pack("!IB", len(body) + 1, kind) + body


class DownloadProgress:
    def __init__(self):
        self.stage = "等待 Tracker"
        self.complete = False
        self.error = ""
        self.phase = "running"
        self.connections = 0
        self.peer_connected = False
        self.interruptions = 0
        self.checkpoint = 0
        self.recovered = frozenset()
        self.repeated_after_resume = 0
        self.verified = set()
        self.lock = threading.Lock()
        self.total = sum(FILES.values())
        self.piece_count = (self.total + PART - 1) // PART

    def signal(self, stage):
        with self.lock:
            if self.phase == "running":
                self.stage = stage

    def connected(self):
        with self.lock:
            self.connections += 1
            self.peer_connected = True
            if self.phase == "running":
                self.stage = "Peer 握手通过"

    def request_pause(self):
        with self.lock:
            if self.phase != "running" or not self.peer_connected or len(self.verified) == self.piece_count:
                return False
            self.phase = "pausing"
            self.stage = "正在处理 Peer 断线"
            return True

    def pause(self, saved):
        with self.lock:
            self.verified = saved
            self.recovered = frozenset(saved)
            self.checkpoint = len(saved)
            self.interruptions += 1
            self.peer_connected = False
            self.phase = "paused"
            self.stage = "异常暂停 · Peer 连接已断开"

    def request_resume(self):
        with self.lock:
            if self.phase != "paused":
                return False
            self.phase = "running"
            self.stage = "正在重新连接 Tracker"
            return True

    def record_request(self, piece):
        with self.lock:
            if self.phase == "running" and piece in self.recovered:
                self.repeated_after_resume += 1

    def is_phase(self, phase):
        with self.lock:
            return self.phase == phase

    def mark(self, index):
        if not 0 <= index < self.piece_count:
            raise ValueError("Unexpected progress index")
        with self.lock:
            self.verified.add(index)
            if self.phase == "running":
                self.stage = "正在接收与校验"

    def finish(self, error=""):
        with self.lock:
            self.error = error
            self.complete = not error
            self.phase = "failed" if error else "complete"
            self.stage = "运行失败" if error else "全部文件校验通过"

    def snapshot(self):
        with self.lock:
            offset = 0
            files = []
            for file, size in FILES.items():
                end = offset + size
                pieces = []
                for index in range(offset // PART, (end - 1) // PART + 1):
                    first = max(offset, index * PART)
                    last = min(end, (index + 1) * PART)
                    pieces.append({"bytes": last - first, "verified": index in self.verified})
                done = sum(p["bytes"] for p in pieces if p["verified"])
                files.append({"name": file, "bytes": size, "done": done, "pieces": pieces})
                offset = end
            return {"stage": self.stage, "complete": self.complete,
                    "phase": self.phase, "can_pause": self.phase == "running" and self.peer_connected
                    and len(self.verified) != self.piece_count, "connections": self.connections,
                    "interruptions": self.interruptions, "checkpoint": self.checkpoint,
                    "repeated_after_resume": self.repeated_after_resume,
                    "error": self.error, "verified": len(self.verified), "total": self.piece_count,
                    "files": files}


class DownloadController:
    def __init__(self, vendor, delay):
        self.client = vendor / "basic" / "ttorrent"
        self.delay = delay
        self.job = None
        self.progress = DownloadProgress()
        self.progress.stage = "等待开始"
        self.progress.phase = "idle"
        self.lock = threading.Lock()

    def start(self):
        with self.lock:
            if self.job and self.job.is_alive():
                return False
            self.progress = DownloadProgress()
            self.job = threading.Thread(target=self.run, args=(self.client, self.progress), daemon=True)
            self.job.start()
            return True

    def run(self, client, progress):
        try:
            asyncio.run(self.transfer(client, progress))
        except Exception as failure:
            progress.finish(str(failure) or type(failure).__name__)
        else:
            progress.finish()

    @staticmethod
    def save_checkpoint(directory, pieces, reported):
        """Recheck bytes on disk, then write the native client bitmap atomically."""
        disk = b"".join((directory / "download" / name).read_bytes() for name in FILES)
        saved = {i for i in reported if hashlib.sha1(disk[i * PART:i * PART + len(pieces[i])]).digest()
                 == hashlib.sha1(pieces[i]).digest()}
        bits = bytearray((len(pieces) + 7) // 8)
        for index in saved:
            bits[index // 8] |= 128 >> (index % 8)
        bitmap = directory / "download" / f"{len(pieces) * 20}_bitmap"
        pending = bitmap.with_suffix(".tmp")
        pending.write_bytes(bits)
        pending.replace(bitmap)
        return saved

    @staticmethod
    async def wait_for_phase(progress, phase):
        while not progress.is_phase(phase):
            await asyncio.sleep(.03)

    async def run_client(self, client, torrent, progress, peers):
        """One client process. Return None when a demo fault interrupted it."""
        proc = await asyncio.create_subprocess_exec(
            str(client), torrent.name, cwd=torrent.parent, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT, env={**os.environ, "TTORRENT_PROGRESS": "1"})

        async def collect():
            finished = False
            async for line in proc.stdout:
                if line.startswith(b"BT_VERIFIED "):
                    progress.mark(int(line.split()[1]))
                elif b"All Files Downloaded Successfully" in line:
                    finished = True
            return await proc.wait(), finished

        stream = asyncio.create_task(collect())
        pause = asyncio.create_task(self.wait_for_phase(progress, "pausing"))
        try:
            done, _ = await asyncio.wait({stream, pause}, timeout=35, return_when=asyncio.FIRST_COMPLETED)
            if stream in done:
                return await stream
            if pause in done:
                for writer in list(peers):
                    writer.transport.abort()
                if proc.returncode is None:
                    with suppress(ProcessLookupError):
                        proc.kill()
                await stream
                return None
            raise TimeoutError("等待 Peer 响应超时")
        finally:
            pause.cancel()
            if proc.returncode is None:
                with suppress(ProcessLookupError):
                    proc.kill()
            await asyncio.gather(stream, pause, return_exceptions=True)
            for writer in list(peers):
                writer.close()

    async def transfer(self, client, progress):
        contents = {name: hashlib.shake_256(name.encode()).digest(length)
                    for name, length in FILES.items()}
        payload = b"".join(contents.values())
        pieces = [payload[i:i + PART] for i in range(0, len(payload), PART)]
        info = {b"name": b"download", b"piece length": PART,
                b"files": [{b"length": len(data), b"path": [name.encode()]}
                           for name, data in contents.items()],
                b"pieces": b"".join(hashlib.sha1(piece).digest() for piece in pieces)}
        identity = hashlib.sha1(bencode(info)).digest()
        handshake = b"\x13BitTorrent protocol" + bytes(8) + identity
        active = set()
        failures = []

        async def seed(reader, writer):
            active.add(writer)
            try:
                request = await reader.readexactly(68)
                if request[:48] != handshake:
                    raise ValueError("Peer info_hash mismatch")
                progress.connected()
                field = bytearray((len(pieces) + 7) // 8)
                for i in range(len(pieces)):
                    field[i // 8] |= 128 >> (i % 8)
                writer.write(handshake + b"-DE0001-012345678901" + frame(5, field))
                await writer.drain()
                while True:
                    size, = struct.unpack("!I", await reader.readexactly(4))
                    if not size:
                        continue
                    body = await reader.readexactly(size)
                    if body[0] == 2:
                        writer.write(frame(1))
                        await writer.drain()
                    elif body[0] == 6:
                        index, begin, length = struct.unpack("!III", body[1:])
                        progress.record_request(index)
                        data = pieces[index][begin:begin + length]
                        if len(data) != length or not 0 < length <= 16384:
                            raise ValueError("Invalid block request")
                        await asyncio.sleep(self.delay)
                        writer.write(frame(7, struct.pack("!II", index, begin) + data))
                        await writer.drain()
            except (asyncio.IncompleteReadError, ConnectionError):
                pass
            except Exception as error:
                failures.append(str(error))
            finally:
                active.discard(writer)
                writer.close()

        async with await asyncio.start_server(seed, "127.0.0.1", 0) as peer:
            compact = socket.inet_aton("127.0.0.1") + struct.pack("!H", peer.sockets[0].getsockname()[1])

            async def announce(reader, writer):
                try:
                    request = await reader.readuntil(b"\r\n\r\n")
                    url = request.split(b" ", 2)[1].decode("ascii")
                    query = dict(v.split("=", 1) for v in urlsplit(url).query.split("&"))
                    if unquote_to_bytes(query["info_hash"]) != identity:
                        raise ValueError("Tracker info_hash mismatch")
                    data = bencode({b"interval": 1800, b"peers": compact})
                    writer.write(b"HTTP/1.0 200 OK\r\nContent-Length: " + str(len(data)).encode()
                                 + b"\r\n\r\n" + data)
                    await writer.drain()
                    progress.signal("Tracker 已返回 Peer")
                except Exception as error:
                    failures.append(str(error))
                finally:
                    writer.close()

            async with await asyncio.start_server(announce, "127.0.0.1", 0) as tracker:
                port = tracker.sockets[0].getsockname()[1]
                with TemporaryDirectory(prefix="bt-training-") as folder:
                    directory = Path(folder)
                    torrent = directory / "demo.torrent"
                    torrent.write_bytes(bencode({b"announce": f"http://127.0.0.1:{port}/announce".encode(),
                                                 b"info": info}))
                    while True:
                        result = await self.run_client(client, torrent, progress, active)
                        if result is not None:
                            rc, finished = result
                            break
                        saved = self.save_checkpoint(directory, pieces, progress.verified)
                        progress.pause(saved)
                        await self.wait_for_phase(progress, "running")
                    if rc != 0 or not finished or failures or len(progress.verified) != len(pieces):
                        raise RuntimeError(f"Download incomplete: exit {rc}, {len(progress.verified)}/{len(pieces)} pieces, {failures}")
                    if any((directory / "download" / name).read_bytes() != data for name, data in contents.items()):
                        raise RuntimeError("Output failed byte-for-byte verification")


def serve(host, port, controller):
    class Handler(BaseHTTPRequestHandler):
        def reply(self, status, content_type, data):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path == "/":
                self.reply(200, "text/html; charset=utf-8", (ROOT / "progress.html").read_bytes())
            elif self.path == "/api/status":
                payload = json.dumps(controller.progress.snapshot(), ensure_ascii=False).encode()
                self.reply(200, "application/json; charset=utf-8", payload)
            else:
                self.send_error(404)

        def do_POST(self):
            if self.path == "/api/start":
                started = controller.start()
                self.reply(202 if started else 409, "text/plain", b"")
            elif self.path in ("/api/pause", "/api/resume"):
                with controller.lock:
                    progress = controller.progress
                    accepted = (progress.request_pause() if self.path == "/api/pause"
                                else progress.request_resume())
                self.reply(202 if accepted else 409, "text/plain", b"")
            else:
                self.send_error(404)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer((host, port), Handler) as server:
        print(f"Open http://{host}:{server.server_port}/", flush=True)
        server.serve_forever()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vendor", type=Path, default=ROOT / "vendor")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--delay", type=float, default=.24, help="Seconds before each seed block")
    parser.add_argument("--check", action="store_true", help="Verify a basic fixture download without starting the GUI")
    args = parser.parse_args()
    controller = DownloadController(args.vendor.resolve(), args.delay)
    if not args.check:
        serve("127.0.0.1", args.port, controller)
        return
    progress = DownloadProgress()
    asyncio.run(controller.transfer(controller.client, progress))
    progress.finish()
    print(f"PASS basic: {progress.piece_count} pieces, {progress.total} bytes, 2 files match")


if __name__ == "__main__":
    main()
