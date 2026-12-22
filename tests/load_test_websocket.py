"""50-concurrent-client WebSocket load & latency test for Krikbuzz Live.

Run directly:
    python tests/load_test_websocket.py
"""

import argparse
import asyncio
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
import websockets

NUM_LIVE_BALLS = 6
PORT = 8019


def percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = int(round((pct / 100.0) * (len(sorted_vals) - 1)))
    return sorted_vals[max(0, min(idx, len(sorted_vals) - 1))]


async def wait_for_server(base_url: str, timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    async with httpx.AsyncClient() as client:
        while time.monotonic() < deadline:
            try:
                r = await client.get(f"{base_url}/api/health")
                if r.status_code == 200:
                    return
            except Exception:
                pass
            await asyncio.sleep(0.25)
    raise RuntimeError("Server failed to start within timeout")


async def run_load_test(num_clients: int = 50) -> dict:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
        db_path = Path(tmpdir) / "loadtest.db"
        env = os.environ.copy()
        env["DATABASE_URL"] = f"sqlite:///{db_path.as_posix()}"
        env["REDIS_URL"] = ""
        env["GEMINI_API_KEY"] = ""
        env["AUTO_START_DEMO_SIMULATOR"] = "false"

        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(PORT), "--log-level", "warning"],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        base_http = f"http://127.0.0.1:{PORT}"
        base_ws = f"ws://127.0.0.1:{PORT}/ws"

        try:
            await wait_for_server(base_http)

            async with httpx.AsyncClient(base_url=base_http, timeout=10.0) as http:
                login = await http.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
                assert login.status_code == 200, login.text
                token = login.json()["access_token"]
                headers = {"Authorization": f"Bearer {token}"}

                initial_balls = (await http.get("/api/matches/demo/balls?since=0", headers=headers)).json()["balls"]
                start_seq = initial_balls[-1]["seq"] if initial_balls else 0

                received_by_client: dict[int, list[int]] = {i: [] for i in range(num_clients)}
                latencies_ms: list[float] = []
                send_times: dict[int, float] = {}
                conn_failures = 0
                clients: list = []

                async def connect_client(cid: int):
                    nonlocal conn_failures
                    try:
                        ws = await websockets.connect(f"{base_ws}?matchId=demo&since={start_seq}&token={token}")
                        return cid, ws
                    except Exception:
                        conn_failures += 1
                        return cid, None

                conn_results = await asyncio.gather(*(connect_client(i) for i in range(num_clients)))
                clients = [(cid, ws) for cid, ws in conn_results if ws is not None]

                stop_event = asyncio.Event()

                async def reader_loop(cid: int, ws):
                    while not stop_event.is_set():
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=0.5)
                        except asyncio.TimeoutError:
                            continue
                        except Exception:
                            break
                        recv_ts = time.perf_counter()
                        evt = json.loads(raw)
                        if evt.get("type") == "ball":
                            seq = evt["seq"]
                            received_by_client[cid].append(seq)
                            if seq in send_times:
                                latencies_ms.append((recv_ts - send_times[seq]) * 1000.0)

                readers = [asyncio.create_task(reader_loop(cid, ws)) for cid, ws in clients]

                expected_seqs: list[int] = []
                for idx in range(NUM_LIVE_BALLS):
                    next_seq = start_seq + idx + 1
                    send_times[next_seq] = time.perf_counter()
                    res = await http.post(
                        "/api/matches/demo/simulate",
                        json={"action": "custom", "runs_off_bat": idx % 4},
                        headers=headers,
                    )
                    assert res.status_code == 200, res.text
                    expected_seqs.append(res.json()["ball"]["seq"])
                    await asyncio.sleep(0.08)

                # Wait briefly for all 50 clients to drain remaining messages
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline:
                    if all(len(received_by_client[cid]) >= NUM_LIVE_BALLS for cid, _ in clients):
                        break
                    await asyncio.sleep(0.05)

                stop_event.set()
                await asyncio.gather(*readers, return_exceptions=True)
                await asyncio.gather(*(ws.close() for _, ws in clients), return_exceptions=True)

                # Verify reconnect replay on 1 client starting from start_seq
                async with websockets.connect(f"{base_ws}?matchId=demo&since={start_seq}&token={token}") as replay_ws:
                    replayed = []
                    for _ in range(NUM_LIVE_BALLS):
                        evt = json.loads(await asyncio.wait_for(replay_ws.recv(), timeout=3.0))
                        if evt.get("type") == "ball":
                            replayed.append(evt["seq"])
                    assert replayed == expected_seqs, f"Replay mismatch: {replayed} vs {expected_seqs}"

                duplicates = 0
                out_of_order = 0
                missing_msgs = 0
                for cid in range(num_clients):
                    seqs = received_by_client[cid]
                    if len(seqs) != len(set(seqs)):
                        duplicates += len(seqs) - len(set(seqs))
                    if seqs != sorted(seqs):
                        out_of_order += 1
                    missing_msgs += max(0, NUM_LIVE_BALLS - len(set(seqs)))

                sorted_lat = sorted(latencies_ms)
                metrics = {
                    "clients": num_clients,
                    "live_balls": NUM_LIVE_BALLS,
                    "expected_total_deliveries": num_clients * NUM_LIVE_BALLS,
                    "actual_deliveries": sum(len(v) for v in received_by_client.values()),
                    "connection_failures": conn_failures,
                    "missing_messages": missing_msgs,
                    "duplicate_events": duplicates,
                    "out_of_order_clients": out_of_order,
                    "avg_latency_ms": round(statistics.mean(sorted_lat), 2) if sorted_lat else 0.0,
                    "median_latency_ms": round(statistics.median(sorted_lat), 2) if sorted_lat else 0.0,
                    "p95_latency_ms": round(percentile(sorted_lat, 95), 2) if sorted_lat else 0.0,
                    "max_latency_ms": round(max(sorted_lat), 2) if sorted_lat else 0.0,
                    "replay_verified": True,
                }
                return metrics
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--clients", type=int, default=50)
    args = parser.parse_args()
    result = asyncio.run(run_load_test(num_clients=args.clients))
    print(json.dumps(result, indent=2))
