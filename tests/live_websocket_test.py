"""Passive 50-client WebSocket verification script for a deployed Krikbuzz Live instance.

Usage (PowerShell):
    $env:LIVE_TEST_TOKEN = "<your-jwt-token>"
    .venv\\Scripts\\python.exe tests\\live_websocket_test.py

Optional arguments:
    --base-url https://krikbuzz-live-h3bx.onrender.com
    --match-id demo
    --clients 50
    --window-seconds 25
    --drain-seconds 5

Notes:
    - Strictly passive: never calls POST /simulate and never mutates match data.
    - Supports three environment-variable auth modes (checked in order):
        1. LIVE_TEST_TOKEN (sent as Authorization: Bearer header)
        2. LIVE_TEST_SESSION_COOKIE (sent as Cookie: kb_session=... header)
        3. LIVE_TEST_USERNAME + LIVE_TEST_PASSWORD (logs in once via POST /api/auth/login in memory)
    - Never prints, logs, or embeds tokens, cookies, or passwords in URLs or error output.
"""

import argparse
import asyncio
from datetime import datetime, timezone
import inspect
import json
import os
import statistics
import sys
import time
from urllib.parse import urlparse

import httpx
import websockets

DEFAULT_BASE_URL = "https://krikbuzz-live-h3bx.onrender.com"
DEFAULT_MATCH_ID = "demo"
DEFAULT_CLIENTS = 50
DEFAULT_WINDOW_SECONDS = 25.0
DEFAULT_DRAIN_SECONDS = 5.0
DEFAULT_CONNECT_TIMEOUT = 15.0


def _ws_base_url(http_base_url: str) -> str:
    parsed = urlparse(http_base_url.rstrip("/"))
    if parsed.scheme == "https":
        scheme = "wss"
    elif parsed.scheme == "http":
        scheme = "ws"
    else:
        raise ValueError(f"Unsupported URL scheme: {parsed.scheme!r}")
    return f"{scheme}://{parsed.netloc}{parsed.path}/ws"


def _ws_connect_header_kwargs(headers: dict[str, str]) -> dict:
    params = inspect.signature(websockets.connect).parameters
    if "additional_headers" in params:
        return {"additional_headers": headers}
    return {"extra_headers": headers}


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = int(round((pct / 100.0) * (len(sorted_vals) - 1)))
    return sorted_vals[max(0, min(idx, len(sorted_vals) - 1))]


def _parse_iso_utc(raw: str | None) -> datetime | None:
    if not raw or not isinstance(raw, str):
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _safe_error_label(exc: Exception) -> str:
    """Return an error summary that cannot leak tokens or headers."""
    return type(exc).__name__


class _StageError(RuntimeError):
    """Safe, structured failure with stage, HTTP status, and sanitized detail."""

    def __init__(self, stage: str, status_code: int | None = None, detail: str = "") -> None:
        self.stage = stage
        self.status_code = status_code
        self.safe_detail = detail
        super().__init__(stage)


def _extract_safe_detail(resp: httpx.Response) -> str:
    try:
        data = resp.json()
    except Exception:
        return ""
    if not isinstance(data, dict):
        return ""
    detail = data.get("detail")
    if isinstance(detail, str):
        cleaned = " ".join(detail.split())
        if len(cleaned) > 120:
            cleaned = cleaned[:120] + "..."
        return cleaned
    return ""


async def _build_auth_headers(
    http: httpx.AsyncClient,
    token: str,
    session_cookie: str,
    username: str,
    password: str,
) -> tuple[dict[str, str], str]:
    if token:
        return {"Authorization": f"Bearer {token}"}, "bearer_token"
    if session_cookie:
        return {"Cookie": f"kb_session={session_cookie}"}, "kb_session_cookie"
    if username and password:
        login_resp = await http.post(
            "/api/auth/login",
            json={"username": username, "password": password},
        )
        if login_resp.status_code != 200:
            raise _StageError("login", login_resp.status_code, _extract_safe_detail(login_resp))
        data = login_resp.json()
        access_token = str(data.get("access_token") or data.get("token") or "").strip()
        if not access_token:
            raise _StageError("login", login_resp.status_code, "Login response missing access_token")
        return {"Authorization": f"Bearer {access_token}"}, "login_credentials"
    raise _StageError("auth_setup", None, "No authentication credentials provided")


async def run_live_verification(
    base_url: str,
    match_id: str,
    num_clients: int,
    window_seconds: float,
    drain_seconds: float,
    connect_timeout: float,
    token: str = "",
    session_cookie: str = "",
    username: str = "",
    password: str = "",
) -> dict:
    http_base = base_url.rstrip("/")
    ws_base = _ws_base_url(http_base)

    async with httpx.AsyncClient(base_url=http_base, timeout=15.0) as http:
        health = await http.get("/api/health")
        if health.status_code != 200:
            raise _StageError("health_check", health.status_code, _extract_safe_detail(health))

        auth_headers, auth_mode = await _build_auth_headers(
            http=http,
            token=token,
            session_cookie=session_cookie,
            username=username,
            password=password,
        )
        ws_header_kw = _ws_connect_header_kwargs(auth_headers)

        initial_resp = await http.get(f"/api/matches/{match_id}/balls", params={"since": 0}, headers=auth_headers)
        if initial_resp.status_code != 200:
            raise _StageError("initial_balls", initial_resp.status_code, _extract_safe_detail(initial_resp))
        initial_balls = initial_resp.json().get("balls", [])
        start_seq = initial_balls[-1]["seq"] if initial_balls else 0

        ws_url = f"{ws_base}?matchId={match_id}&since={start_seq}"

        received_seqs: dict[int, list[int]] = {i: [] for i in range(num_clients)}
        recv_mono_by_seq: dict[int, list[float]] = {}
        est_latency_ms: list[float] = []
        non_ball_counts: dict[str, int] = {}
        conn_failures = 0
        read_errors = 0
        server_error_events = 0
        conn_failure_types: dict[str, int] = {}

        async def connect_client(cid: int):
            nonlocal conn_failures
            try:
                ws = await websockets.connect(
                    ws_url,
                    open_timeout=connect_timeout,
                    close_timeout=5.0,
                    ping_interval=20,
                    ping_timeout=20,
                    **ws_header_kw,
                )
                return cid, ws
            except Exception as exc:
                conn_failures += 1
                name = _safe_error_label(exc)
                conn_failure_types[name] = conn_failure_types.get(name, 0) + 1
                return cid, None

        conn_results = await asyncio.gather(*(connect_client(i) for i in range(num_clients)))
        active_clients = [(cid, ws) for cid, ws in conn_results if ws is not None]

        if not active_clients:
            return {
                "target": http_base,
                "match_id": match_id,
                "start_seq": start_seq,
                "clients_requested": num_clients,
                "clients_connected": 0,
                "connection_failures": conn_failures,
                "connection_failure_types": conn_failure_types,
                "status": "FAILED_NO_CONNECTIONS",
            }

        stop_event = asyncio.Event()
        capture_deadline = time.monotonic() + window_seconds

        async def reader_loop(cid: int, ws):
            nonlocal read_errors, server_error_events
            while not stop_event.is_set():
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=1.0)
                except asyncio.TimeoutError:
                    continue
                except Exception:
                    if not stop_event.is_set():
                        read_errors += 1
                    break

                recv_mono = time.perf_counter()
                recv_wall = datetime.now(timezone.utc)
                try:
                    evt = json.loads(raw)
                except json.JSONDecodeError:
                    read_errors += 1
                    continue

                if not isinstance(evt, dict):
                    continue
                evt_type = str(evt.get("type", "unknown"))
                if evt_type == "ball":
                    seq = evt.get("seq")
                    if not isinstance(seq, int):
                        continue
                    received_seqs[cid].append(seq)
                    recv_mono_by_seq.setdefault(seq, []).append(recv_mono)
                    created_dt = _parse_iso_utc(evt.get("created_at"))
                    if created_dt is not None:
                        delta_ms = (recv_wall - created_dt).total_seconds() * 1000.0
                        if 0.0 <= delta_ms <= 60_000.0:
                            est_latency_ms.append(delta_ms)
                elif evt_type == "error":
                    server_error_events += 1
                else:
                    non_ball_counts[evt_type] = non_ball_counts.get(evt_type, 0) + 1

        readers = [asyncio.create_task(reader_loop(cid, ws)) for cid, ws in active_clients]

        # Wait through the passive observation window
        remaining = capture_deadline - time.monotonic()
        if remaining > 0:
            await asyncio.sleep(remaining)

        # Snapshot expected balls at end of observation window
        end_resp = await http.get(f"/api/matches/{match_id}/balls", params={"since": start_seq}, headers=auth_headers)
        if end_resp.status_code != 200:
            stop_event.set()
            await asyncio.gather(*readers, return_exceptions=True)
            await asyncio.gather(*(ws.close() for _, ws in active_clients), return_exceptions=True)
            raise _StageError("final_balls", end_resp.status_code, _extract_safe_detail(end_resp))

        expected_balls = end_resp.json().get("balls", [])
        expected_seqs = sorted({b["seq"] for b in expected_balls if isinstance(b.get("seq"), int)})
        expected_set = set(expected_seqs)

        # Allow in-flight deliveries to finish arriving during drain window
        drain_deadline = time.monotonic() + drain_seconds
        while time.monotonic() < drain_deadline:
            if expected_set and all(expected_set.issubset(received_seqs[cid]) for cid, _ in active_clients):
                break
            await asyncio.sleep(0.1)

        stop_event.set()
        await asyncio.gather(*readers, return_exceptions=True)
        await asyncio.gather(*(ws.close() for _, ws in active_clients), return_exceptions=True)

        # Per-client integrity checks (scoped strictly to expected_set)
        per_client_issues: list[dict] = []
        total_missing = 0
        total_duplicates = 0
        out_of_order_clients = 0
        clients_complete = 0

        for cid, _ in active_clients:
            observed_all = received_seqs[cid]
            scoped = [s for s in observed_all if s in expected_set]
            missing = sorted(expected_set - set(scoped))
            dup_count = len(scoped) - len(set(scoped))
            is_ooo = scoped != sorted(scoped)

            total_missing += len(missing)
            total_duplicates += dup_count
            if is_ooo:
                out_of_order_clients += 1
            if not missing and dup_count == 0 and not is_ooo:
                clients_complete += 1
            else:
                per_client_issues.append(
                    {
                        "client_id": cid,
                        "missing_count": len(missing),
                        "missing_seqs": missing[:10],
                        "duplicate_count": dup_count,
                        "out_of_order": is_ooo,
                    }
                )

        # Delivery fan-out spread across clients per expected seq (clock-skew independent)
        fanout_spreads_ms: list[float] = []
        for seq in expected_seqs:
            samples = recv_mono_by_seq.get(seq, [])
            if len(samples) >= 2:
                fanout_spreads_ms.append((max(samples) - min(samples)) * 1000.0)

        sorted_est_lat = sorted(est_latency_ms)
        sorted_spread = sorted(fanout_spreads_ms)

        # Reconnect replay check (passive, single client starting from expected_seqs[0])
        replay_verified = False
        replay_error: str | None = None
        replay_since: int | None = None
        replay_expected: list[int] = []
        replayed_seqs: list[int] = []
        if expected_seqs:
            if len(expected_seqs) >= 2:
                replay_since = expected_seqs[0]
                replay_expected = expected_seqs[1:]
            else:
                replay_since = start_seq
                replay_expected = list(expected_seqs)

            replay_ws_url = f"{ws_base}?matchId={match_id}&since={replay_since}"
            try:
                async with websockets.connect(
                    replay_ws_url,
                    open_timeout=connect_timeout,
                    close_timeout=5.0,
                    **ws_header_kw,
                ) as replay_ws:
                    replay_deadline = time.monotonic() + max(10.0, drain_seconds + 5.0)
                    while time.monotonic() < replay_deadline and len(replayed_seqs) < len(replay_expected):
                        try:
                            raw = await asyncio.wait_for(replay_ws.recv(), timeout=2.0)
                        except asyncio.TimeoutError:
                            continue
                        evt = json.loads(raw)
                        if isinstance(evt, dict) and evt.get("type") == "ball" and isinstance(evt.get("seq"), int):
                            replayed_seqs.append(evt["seq"])

                    prefix = replayed_seqs[: len(replay_expected)]
                    only_subsequent = all(s > replay_since for s in replayed_seqs)
                    no_dups = len(replayed_seqs) == len(set(replayed_seqs))
                    ascending = replayed_seqs == sorted(replayed_seqs)
                    replay_verified = (
                        prefix == replay_expected and only_subsequent and no_dups and ascending
                    )
                    if not replay_verified:
                        replay_error = (
                            f"Replay mismatch from since={replay_since}: "
                            f"expected {replay_expected[:10]}, got {replayed_seqs[:10]} "
                            f"(only_subsequent={only_subsequent}, no_dups={no_dups}, ascending={ascending})"
                        )
            except Exception as exc:
                replay_error = f"Replay connection failed ({_safe_error_label(exc)})"

        status = (
            "INCONCLUSIVE_NO_BALLS"
            if not expected_seqs
            else (
                "PASS"
                if (
                    conn_failures == 0
                    and total_missing == 0
                    and total_duplicates == 0
                    and out_of_order_clients == 0
                    and replay_verified
                )
                else "FAIL"
            )
        )

        return {
            "status": status,
            "auth_mode": auth_mode,
            "target": http_base,
            "match_id": match_id,
            "start_seq": start_seq,
            "window_seconds": window_seconds,
            "drain_seconds": drain_seconds,
            "clients_requested": num_clients,
            "clients_connected": len(active_clients),
            "connection_failures": conn_failures,
            "connection_failure_types": conn_failure_types,
            "read_errors": read_errors,
            "server_error_events": server_error_events,
            "expected_balls_count": len(expected_seqs),
            "expected_seqs": expected_seqs,
            "clients_complete": clients_complete,
            "total_missing_events": total_missing,
            "total_duplicate_events": total_duplicates,
            "out_of_order_clients": out_of_order_clients,
            "per_client_issues_sample": per_client_issues[:10],
            "non_ball_events_seen": non_ball_counts,
            "fanout_spread_avg_ms": round(statistics.mean(sorted_spread), 2) if sorted_spread else None,
            "fanout_spread_p95_ms": round(_percentile(sorted_spread, 95), 2) if sorted_spread else None,
            "estimated_latency_note": "Computed from client UTC recv time minus server ball created_at; subject to clock skew.",
            "estimated_avg_latency_ms": round(statistics.mean(sorted_est_lat), 2) if sorted_est_lat else None,
            "estimated_p95_latency_ms": round(_percentile(sorted_est_lat, 95), 2) if sorted_est_lat else None,
            "replay_since": replay_since,
            "replay_expected_seqs": replay_expected,
            "replay_verified": replay_verified,
            "replay_error": replay_error,
        }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Passive live WebSocket load test for Krikbuzz Live.")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL, help="Deployed HTTP(S) base URL.")
    parser.add_argument("--match-id", default=DEFAULT_MATCH_ID, help="Match ID to observe (default: demo).")
    parser.add_argument("--clients", type=int, default=DEFAULT_CLIENTS, help="Concurrent WebSocket clients (default: 50).")
    parser.add_argument("--window-seconds", type=float, default=DEFAULT_WINDOW_SECONDS, help="Passive observation duration in seconds.")
    parser.add_argument("--drain-seconds", type=float, default=DEFAULT_DRAIN_SECONDS, help="Extra time to wait for in-flight balls.")
    parser.add_argument("--connect-timeout", type=float, default=DEFAULT_CONNECT_TIMEOUT, help="Per-client WS open timeout in seconds.")
    return parser.parse_args()


def main() -> int:
    token = os.environ.get("LIVE_TEST_TOKEN", "").strip()
    session_cookie = os.environ.get("LIVE_TEST_SESSION_COOKIE", "").strip()
    username = os.environ.get("LIVE_TEST_USERNAME", "").strip()
    password = os.environ.get("LIVE_TEST_PASSWORD", "")

    if not token and not session_cookie and not (username and password):
        print(
            "Error: set LIVE_TEST_TOKEN, LIVE_TEST_SESSION_COOKIE, or both "
            "LIVE_TEST_USERNAME and LIVE_TEST_PASSWORD.",
            file=sys.stderr,
        )
        return 2

    args = parse_args()
    if args.clients < 1:
        print("Error: --clients must be >= 1.", file=sys.stderr)
        return 2

    try:
        report = asyncio.run(
            run_live_verification(
                base_url=args.base_url,
                match_id=args.match_id,
                num_clients=args.clients,
                window_seconds=args.window_seconds,
                drain_seconds=args.drain_seconds,
                connect_timeout=args.connect_timeout,
                token=token,
                session_cookie=session_cookie,
                username=username,
                password=password,
            )
        )
    except _StageError as exc:
        parts = [f"stage={exc.stage}"]
        if exc.status_code is not None:
            parts.append(f"http_status={exc.status_code}")
        if exc.safe_detail:
            parts.append(f'detail="{exc.safe_detail}"')
        print(f"Error: live verification failed ({', '.join(parts)}).", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"Error: live verification failed ({_safe_error_label(exc)}).", file=sys.stderr)
        return 1

    print(json.dumps(report, indent=2))
    failed = (
        report.get("expected_balls_count", 0) == 0
        or report.get("status") != "PASS"
        or report.get("connection_failures", 0) > 0
        or report.get("total_missing_events", 0) > 0
        or report.get("total_duplicate_events", 0) > 0
        or report.get("out_of_order_clients", 0) > 0
        or not report.get("replay_verified", False)
    )
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
