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
