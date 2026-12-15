"""Compare two ttorrent builds on deterministic, loopback BitTorrent workloads."""
import argparse
import asyncio
import csv
import hashlib
import json
import os
import re
import socket
import struct
import time
from contextlib import AsyncExitStack, suppress
from pathlib import Path
from urllib.parse import unquote_to_bytes, urlsplit

PIECE = 65536
BLOCK = 16384
PAYLOAD = hashlib.shake_256(b"BT client course benchmark 2026").digest(25 * PIECE + 6007)
ALIGNED_PAYLOAD = PAYLOAD[:7 * PIECE + 6011]
METADATA = {"piece_bytes": PIECE, "payload_bytes": len(PAYLOAD),
            "payload_sha256": hashlib.sha256(PAYLOAD).hexdigest(),
            "block_bytes": BLOCK, "seed_block_delay_ms": 24,
            "download_timeout_s": 9, "upload_timeout_s": 18,
            "upload_target_bytes": 8 * PIECE, "aligned_payload_bytes": len(ALIGNED_PAYLOAD),
            "aligned_payload_sha256": hashlib.sha256(ALIGNED_PAYLOAD).hexdigest()}


def encode(value):
    if isinstance(value, int):
        return f"i{value}e".encode()
    if isinstance(value, bytes):
        return str(len(value)).encode() + b":" + value
    return b"d" + b"".join(encode(key) + encode(value[key]) for key in sorted(value)) + b"e"


def packet(kind, body=b""):
    return struct.pack("!IB", len(body) + 1, kind) + body


def availability(indices, total_pieces):
    encoded = bytearray((total_pieces + 7) // 8)
    for index in indices:
        encoded[index // 8] |= 128 >> (index % 8)
    return bytes(encoded)


async def message(reader):
    size, = struct.unpack("!I", await reader.readexactly(4))
    return await reader.readexactly(size)


async def measure(client, scenario, result_dir, settings):
    result_dir.mkdir(exist_ok=False, parents=True)
    upload = scenario == "upload"
    payload = ALIGNED_PAYLOAD if scenario == "aligned" else PAYLOAD
    parts = [payload[pos:pos + PIECE] for pos in range(0, len(payload), PIECE)]
    all_pieces = set(range(len(parts)))
    sources = (set(),) if upload else (all_pieces,)
    if scenario == "split":
        sources = ({i for i in all_pieces if i % 2 == 0}, {i for i in all_pieces if i % 2 == 1})
    if scenario == "overlap":
        sources = (all_pieces, {i for i in all_pieces if i % 2 == 0})
    info = encode({b"length": len(payload), b"name": b"benchmark.bin", b"piece length": PIECE,
                   b"pieces": b"".join(hashlib.sha1(part).digest() for part in parts)})
    info_hash = hashlib.sha1(info).digest()
    header = b"\x13BitTorrent protocol" + bytes(8) + info_hash
    events, peers, open_writers = [], [], set()
    target = asyncio.Event()
    seen = set()
    result = {"requested_unavailable": 0, "download_wire_bytes": 0, "duplicate_wire_bytes": 0,
              "upload_bytes": 0, "first_payload_s": None, "unchoke_s": None,
              "upload_first_request_s": None, "upload_last_payload_s": None}
    start = time.monotonic()

    def elapsed():
        return time.monotonic() - start

    def record(kind, **fields):
        events.append(dict(time_s=round(elapsed(), 6), event=kind, **fields))

    async def tracker(reader, writer):
        try:
            request = await reader.readuntil(b"\r\n\r\n")
            path = request.split(b" ", 2)[1].decode("ascii")
            query_fields = dict(pair.split("=", 1) for pair in urlsplit(path).query.split("&"))
            if unquote_to_bytes(query_fields["info_hash"]) != info_hash:
                return
            response = encode({b"interval": 1800, b"peers": b"".join(
                socket.inet_aton(host) + struct.pack("!H", port) for host, port in peers)})
            writer.write(f"HTTP/1.0 200 OK\r\nContent-Length: {len(response)}\r\n\r\n".encode() + response)
            await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()

    async def seed(reader, writer, available, peer_id):
        open_writers.add(writer)
        try:
            hand = await reader.readexactly(68)
            if hand[:48] != header:
                record("handshake_mismatch")
                return
            record("handshake", peer=peer_id)
            writer.write(header + f"-CB0001-{peer_id:012d}".encode() + packet(5, availability(available, len(parts))))
            await writer.drain()
            if upload:
                writer.write(packet(2))
                await writer.drain()
                while (await message(reader)) != b"\x01":
                    pass
                result["unchoke_s"] = elapsed()
                record("unchoke")
                result["upload_first_request_s"] = elapsed()
                for index in range(8):
                    for offset in range(0, PIECE, BLOCK):
                        writer.write(packet(6, struct.pack("!III", index, offset, BLOCK)))
                        await writer.drain()
                        while True:
                            response = await message(reader)
                            if response[:1] == b"\x07":
                                break
                        assert struct.unpack("!II", response[1:9]) == (index, offset)
                        assert response[9:] == parts[index][offset:offset + BLOCK]
                        result["upload_bytes"] += len(response) - 9
                        record("uploaded_block", peer=peer_id, index=index, offset=offset, size=len(response) - 9)
                result["upload_last_payload_s"] = elapsed()
                target.set()
                return
            while True:
                request = await message(reader)
                if request[:1] == b"\x02":
                    writer.write(packet(1))
                    await writer.drain()
                elif request[:1] == b"\x06":
                    index, offset, size = struct.unpack("!III", request[1:])
                    if index not in available:
                        result["requested_unavailable"] += 1
                        record("unavailable_request", peer=peer_id, index=index, offset=offset, size=size)
                        continue
                    chunk = parts[index][offset:offset + size]
                    assert len(chunk) == size and 0 < size <= BLOCK
                    delay = settings["seed_block_delay_ms"] * (3 if scenario == "overlap" and peer_id == 1 else 1)
                    await asyncio.sleep(delay / 1000)
                    writer.write(packet(7, struct.pack("!II", index, offset) + chunk))
                    await writer.drain()
                    if result["first_payload_s"] is None:
                        result["first_payload_s"] = elapsed()
                    key = (index, offset, size)
                    if key in seen:
                        result["duplicate_wire_bytes"] += size
                    seen.add(key)
                    result["download_wire_bytes"] += size
                    record("downloaded_block", peer=peer_id, index=index, offset=offset, size=size)
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        except Exception as exc:
            record("fixture_error", detail=repr(exc))
        finally:
            open_writers.discard(writer)
            writer.close()
            with suppress(ConnectionError):
                await writer.wait_closed()

    async with AsyncExitStack() as lifetime:
        tracker_server = await lifetime.enter_async_context(await asyncio.start_server(tracker, "127.0.0.1", 0))
        for index, available in enumerate(sources, 1):
            host = f"127.0.0.{index + 1}"
            handler = lambda reader, writer, items=available, pid=index: seed(reader, writer, items, pid)
            listener = await lifetime.enter_async_context(await asyncio.start_server(handler, host, 0))
            peers.append((host, listener.sockets[0].getsockname()[1]))
        port = tracker_server.sockets[0].getsockname()[1]
        announce = encode(f"http://127.0.0.1:{port}/announce".encode())
        (result_dir / "benchmark.torrent").write_bytes(b"d8:announce" + announce + b"4:info" + info + b"e")
        payload_path = result_dir / "benchmark.bin"
        if upload:
            with payload_path.open("wb") as out:
                out.write(payload[:8 * PIECE])
                out.truncate(len(payload))
            (result_dir / f"{len(parts) * 20}_bitmap").write_bytes(availability(range(8), len(parts)))
        with (result_dir / "client.log").open("wb") as log:
            start = time.monotonic()
            env = dict(os.environ, **settings.get("env", {}))
            proc = await asyncio.create_subprocess_exec("stdbuf", "-oL", client, "benchmark.torrent",
                cwd=result_dir, stdout=log, stderr=asyncio.subprocess.STDOUT, env=env)
            timed_out = False
            try:
                await asyncio.wait_for(target.wait() if upload else proc.wait(),
                                       settings["upload_timeout_s" if upload else "download_timeout_s"])
            except TimeoutError:
                timed_out = True
            end = elapsed()
            if proc.returncode is None:
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), 2)
                except TimeoutError:
                    proc.kill()
                    await proc.wait()
            for writer in list(open_writers):
                writer.close()

    actual = payload_path.read_bytes() if payload_path.exists() and not upload else b""
    matched = [i for i, expected in enumerate(parts)
               if actual[i * PIECE:i * PIECE + len(expected)] == expected]
    verified = sum(len(parts[i]) for i in matched)
    full = actual == payload and b"All Files Downloaded Successfully" in (result_dir / "client.log").read_bytes()
    upload_complete = upload and result["upload_bytes"] == METADATA["upload_target_bytes"]
    outcome = "completed" if full or upload_complete else "timeout" if timed_out else "incomplete"
    fixture_errors = [e["detail"] for e in events if e["event"] == "fixture_error"]
    if fixture_errors:
        raise RuntimeError(f"Fixture error in {result_dir}: {fixture_errors}")
    result.update(elapsed_s=end, outcome=outcome, verified_download_bytes=verified,
                  verified_download_pieces=len(matched),
                  download_kib_s=verified / 1024 / end if not upload else None,
                  upload_kib_s=(result["upload_bytes"] / 1024 /
                    (result["upload_last_payload_s"] - result["upload_first_request_s"])) if upload_complete else None)
    (result_dir / "events.json").write_text(json.dumps(events, indent=2), encoding="utf-8")
    return result


async def main(args):
    args.output.mkdir(parents=True, exist_ok=False)
    binaries = {"baseline": args.baseline.resolve(), "improved": args.improved.resolve()}
    conditions = args.scenario or ["single", "split", "upload", "aligned"]
    epsilons = {"baseline": args.baseline_piece_epsilon, "improved": args.improved_piece_epsilon}
    setup = {**METADATA, "seed_block_delay_ms": args.seed_block_delay_ms,
             "download_timeout_s": args.download_timeout_s,
             "pairs_per_scenario": args.repeat, "scenarios": conditions,
             "piece_epsilons": epsilons, "policy_seed": args.policy_seed,
             "binaries_sha256": {k: hashlib.sha256(p.read_bytes()).hexdigest() for k, p in binaries.items()}}
    (args.output / "design.json").write_text(json.dumps(setup, indent=2), encoding="utf-8")
    rows = []
    for case in conditions:
        for pair in range(1, args.repeat + 1):
            order = ("baseline", "improved") if pair % 2 else ("improved", "baseline")
            for name in order:
                env = {}
                if args.policy_seed is not None:
                    env["TTORRENT_POLICY_SEED"] = str((args.policy_seed + pair * 9973) % (2**32))
                if args.peer_epsilon is not None:
                    env["TTORRENT_PEER_EPS"] = str(args.peer_epsilon)
                if epsilons[name] is not None:
                    env["TTORRENT_PIECE_EPS"] = str(epsilons[name])
                if args.policy_trace:
                    env["TTORRENT_POLICY_TRACE"] = "1"
                run_dir = args.output / f"{case}-{pair:02d}-{name}"
                result = await measure(binaries[name], case, run_dir, {**setup, "env": env})
                if args.policy_trace:
                    choices = re.findall(rb"policy piece=(\d+) best=(\d+) pool=(\d+) explore=(\d+) duplicate=(\d+)",
                                         (run_dir / "client.log").read_bytes())
                    result.update(decisions=len(choices), explore=sum(c[3] == b"1" for c in choices),
                                  nonbest=sum(c[0] != c[1] for c in choices))
                row = {"scenario": case, "pair": pair, "version": name,
                       "seed_block_delay_ms": setup["seed_block_delay_ms"],
                       "download_timeout_s": setup["download_timeout_s"], **result}
                rows.append(row)
                with (args.output / "results.csv").open("w", newline="", encoding="utf-8") as stream:
                    writer = csv.DictWriter(stream, fieldnames=list(row))
                    writer.writeheader()
                    writer.writerows(rows)
                value = result["upload_kib_s"] if case == "upload" else result["download_kib_s"]
                metric = "--" if value is None else f"{value:8.2f} KiB/s"
                print(f"{case:6}  {pair:02d}  {name:8}  {result['outcome']:10}  "
                      f"{result['elapsed_s']:6.2f} s  {metric}  "
                      f"verified={result['verified_download_bytes'] or result['upload_bytes']} B",
                      flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("improved", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--repeat", type=int, default=5)
    parser.add_argument("--scenario", choices=["single", "split", "upload", "aligned", "overlap"], action="append")
    parser.add_argument("--seed-block-delay-ms", type=float, default=METADATA["seed_block_delay_ms"])
    parser.add_argument("--download-timeout-s", type=float, default=METADATA["download_timeout_s"])
    parser.add_argument("--baseline-piece-epsilon", type=float)
    parser.add_argument("--improved-piece-epsilon", type=float)
    parser.add_argument("--peer-epsilon", type=float)
    parser.add_argument("--policy-seed", type=int)
    parser.add_argument("--policy-trace", action="store_true")
    args = parser.parse_args()
    if args.repeat < 1 or args.seed_block_delay_ms < 0 or args.download_timeout_s <= 0:
        parser.error("repeat and timeout must be positive; block delay must be nonnegative")
    for epsilon in (args.baseline_piece_epsilon, args.improved_piece_epsilon, args.peer_epsilon):
        if epsilon is not None and not 0 <= epsilon <= 1:
            parser.error("epsilon must be in [0,1]")
    asyncio.run(main(args))
