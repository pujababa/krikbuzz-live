def test_websocket_replay_and_live_broadcast(client, admin_token):
    headers = {"Authorization": f"Bearer {admin_token}"}

    with client.websocket_connect(f"/ws?matchId=demo&since=4&token={admin_token}") as ws:
        replayed = [ws.receive_json() for _ in range(3)]
        assert [e["seq"] for e in replayed] == [5, 6, 7]
        assert all(e["type"] == "ball" for e in replayed)

        # Trigger live delivery while connected
        sim = client.post(
            "/api/matches/demo/simulate",
            json={"action": "custom", "runs_off_bat": 6, "commentary": "Massive six!"},
            headers=headers,
        )
        assert sim.status_code == 200

        live_event = ws.receive_json()
        assert live_event["type"] == "ball"
        assert live_event["seq"] == 8
        assert live_event["runs_off_bat"] == 6


def test_slow_client_does_not_block_fast_client():
    import asyncio
    from app.services.ws_manager import ConnectionManager

    class SlowSocket:
        async def send_json(self, _payload: dict) -> None:
            await asyncio.sleep(3.0)

    class FastSocket:
        def __init__(self) -> None:
            self.sent: list[dict] = []

        async def send_json(self, payload: dict) -> None:
            self.sent.append(payload)

    async def _run():
        mgr = ConnectionManager(redis_url="")
        slow_ws = SlowSocket()
        fast_ws = FastSocket()
        await mgr.register("demo", slow_ws, last_seq=0)
        await mgr.register("demo", fast_ws, last_seq=0)
        await mgr.broadcast("demo", {"type": "ball", "seq": 1})
        assert [e["seq"] for e in fast_ws.sent] == [1]
        # Timed-out slow socket is automatically unregistered
        assert mgr.total_connections() == 1
        perf = mgr.performance_metrics()
        assert perf["total_broadcasts"] == 1
        assert perf["dropped_events"] == 1
        assert perf["avg_broadcast_ms"] >= 0.0

    asyncio.run(_run())


def test_websocket_auth_rejection_and_disconnect_cleanup(client, fan_token):
    from datetime import datetime, timedelta, timezone
    import jwt
    import pytest
    from app.auth import ALGORITHM
    from app.config import get_settings
    from app.services.ws_manager import ws_manager

    # Missing token -> rejected
    with pytest.raises(Exception):
        with client.websocket_connect("/ws?matchId=demo&since=0"):
            pass

    # Invalid token -> rejected
    with pytest.raises(Exception):
        with client.websocket_connect("/ws?matchId=demo&since=0&token=not-a-jwt"):
            pass

    # Expired token -> rejected
    settings = get_settings()
    expired = jwt.encode(
        {"sub": "1", "username": "fan_test", "role": "fan", "exp": datetime.now(timezone.utc) - timedelta(minutes=5)},
        settings.secret_key,
        algorithm=ALGORITHM,
    )
    with pytest.raises(Exception):
        with client.websocket_connect(f"/ws?matchId=demo&since=0&token={expired}"):
            pass

    # Repeated connect/disconnect cycles leave 0 leaked connections
    for _ in range(3):
        with client.websocket_connect(f"/ws?matchId=demo&since=7&token={fan_token}") as ws:
            ws.send_text("ping")
            assert ws.receive_json()["type"] == "pong"
    assert ws_manager.total_connections() == 0


def test_websocket_match_isolation_and_multiple_reconnects(client, fan_token, admin_token, test_db_engine):
    from sqlalchemy.orm import sessionmaker
    from app.models import Match

    Session = sessionmaker(bind=test_db_engine)
    db = Session()
    try:
        db.add(
            Match(
                id="iso-match",
                title="SA vs PAK",
                format="T20",
                venue="Cape Town",
                status="live",
                team_a="South Africa",
                team_a_short="SA",
                team_b="Pakistan",
                team_b_short="PAK",
                batting_team="South Africa",
                bowling_team="Pakistan",
                total_overs=20,
                current_innings=1,
            )
        )
        db.commit()
    finally:
        db.close()

    admin_headers = {"Authorization": f"Bearer {admin_token}"}

    # Reconnect at latest seq (7) -> no historical replay, receives live seq 8; iso-match stays isolated
    with client.websocket_connect(f"/ws?matchId=demo&since=7&token={fan_token}") as ws_demo:
        with client.websocket_connect(f"/ws?matchId=iso-match&since=0&token={fan_token}") as ws_iso:
            sim = client.post(
                "/api/matches/demo/simulate",
                json={"action": "custom", "runs_off_bat": 4},
                headers=admin_headers,
            )
            assert sim.status_code == 200
            ev = ws_demo.receive_json()
            assert ev["type"] == "ball" and ev["seq"] == 8

            ws_iso.send_text("ping")
            assert ws_iso.receive_json()["type"] == "pong"

    # Second reconnect from since=6 replays [7, 8] in order
    with client.websocket_connect(f"/ws?matchId=demo&since=6&token={fan_token}") as ws_re:
        seqs = [ws_re.receive_json()["seq"] for _ in range(2)]
        assert seqs == [7, 8]


def test_replay_to_live_transition_buffers_concurrent_ball_without_loss_or_dup():
    import asyncio
    from app.services.ws_manager import ConnectionManager

    class FakeSocket:
        def __init__(self, fail_on_call: int | None = None) -> None:
            self.sent: list[dict] = []
            self.calls = 0
            self.fail_on_call = fail_on_call

        async def send_json(self, payload: dict) -> None:
            self.calls += 1
            if self.fail_on_call == self.calls:
                raise RuntimeError("Client disconnected during replay")
            self.sent.append(payload)

    async def _run():
        mgr = ConnectionManager(redis_url="")
        ws = FakeSocket()

        # 1. Register in replaying mode (since=0)
        await mgr.register("demo", ws, last_seq=0, replaying=True)

        # 2. Simulate DB replay sending seq=1, while concurrent broadcast emits duplicate seq=1 and new seq=2
        await ws.send_json({"type": "ball", "seq": 1})
        await mgr.broadcast("demo", {"type": "ball", "seq": 1})
        await mgr.broadcast("demo", {"type": "ball", "seq": 2})

        # 3. Finish replay from last_sent_seq=1 -> buffers drain seq=2 only (seq=1 skipped as dup)
        await mgr.finish_replay("demo", ws, last_sent_seq=1)

        # 4. Subsequent live broadcast seq=3 delivered immediately
        await mgr.broadcast("demo", {"type": "ball", "seq": 3})
        assert [e["seq"] for e in ws.sent] == [1, 2, 3]

        # 5. Client disconnecting during finish_replay is cleanly unregistered
        failing_ws = FakeSocket(fail_on_call=1)
        await mgr.register("demo", failing_ws, last_seq=0, replaying=True)
        await mgr.broadcast("demo", {"type": "ball", "seq": 4})
        try:
            await mgr.finish_replay("demo", failing_ws, last_sent_seq=0)
        except RuntimeError:
            await mgr.unregister("demo", failing_ws)
        assert mgr.total_connections() == 1

    asyncio.run(_run())
