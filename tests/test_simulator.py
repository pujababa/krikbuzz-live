import asyncio
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.config import Settings
from app.database import get_db
from app.main import create_app
from app.models import Ball, Match
from app.services import simulator as sim_service
from app.services.ws_manager import ConnectionManager


def test_auto_start_demo_simulator_startup_and_clean_shutdown(test_db_engine, monkeypatch):
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_db_engine)
    import app.database as app_db
    import app.main as app_main

    monkeypatch.setattr(app_db, "SessionLocal", TestingSessionLocal)
    monkeypatch.setattr(sim_service, "SessionLocal", TestingSessionLocal)
    monkeypatch.setattr(app_main, "SessionLocal", TestingSessionLocal)
    monkeypatch.setattr(app_main, "get_settings", lambda: Settings(auto_start_demo_simulator=True))

    app = create_app()

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db

    with TestClient(app) as tc:
        assert sim_service.is_simulator_running("demo") is True
        signup = tc.post(
            "/api/auth/signup",
            json={"name": "Sim Fan", "email": "simfan@example.com", "password": "password123"},
        )
        assert signup.status_code == 201
        token = signup.json()["token"]
        matches = tc.get("/api/matches", headers={"Authorization": f"Bearer {token}"}).json()
        demo = next(m for m in matches if m["id"] == "demo")
        assert demo["simulator_running"] is True
        assert demo["id"] == "demo"

    # Lifespan exit must cleanly stop the simulator
    assert sim_service.is_simulator_running("demo") is False


def test_auto_start_disabled_in_config(client):
    # conftest sets auto_start_demo_simulator=False for deterministic tests
    assert sim_service.is_simulator_running("demo") is False


def test_start_simulator_replaces_existing_task_without_duplicates(test_db_engine, monkeypatch):
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_db_engine)
    monkeypatch.setattr(sim_service, "SessionLocal", TestingSessionLocal)

    async def _run():
        sim_service.start_simulator("demo", interval_seconds=10.0, loop_forever=True)
        first = sim_service._SIMULATOR_TASKS["demo"]
        sim_service.start_simulator("demo", interval_seconds=10.0, loop_forever=True)
        second = sim_service._SIMULATOR_TASKS["demo"]
        assert first is not second
        assert list(sim_service._SIMULATOR_TASKS.keys()) == ["demo"]
        sim_service.stop_simulator("demo")
        await asyncio.sleep(0)
        assert first.cancelled() or first.done()
        assert second.cancelled() or second.done()
        assert sim_service.is_simulator_running("demo") is False

    asyncio.run(_run())


def test_simulator_loop_persists_broadcasts_recovers_and_rolls_over(client, test_db_engine, monkeypatch):
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_db_engine)
    monkeypatch.setattr(sim_service, "SessionLocal", TestingSessionLocal)

    # Reduce total_overs to 2 so the simulator quickly finishes a match and rolls over
    db = TestingSessionLocal()
    try:
        m = db.get(Match, "demo")
        m.total_overs = 2
        db.commit()
    finally:
        db.close()

    class CaptureSocket:
        def __init__(self) -> None:
            self.events: list[dict] = []

        async def send_json(self, payload: dict) -> None:
            self.events.append(payload)

    local_mgr = ConnectionManager(redis_url="")
    monkeypatch.setattr(sim_service, "ws_manager", local_mgr)

    real_deliver = sim_service.deliver_next_ball
    attempts = {"count": 0}
    saw_error = {"flag": False}

    async def flaky_deliver(db_sess, match_id, custom=None):
        attempts["count"] += 1
        if attempts["count"] == 2:
            saw_error["flag"] = True
            raise RuntimeError("Transient DB error")
        return await real_deliver(db_sess, match_id, custom=custom)

    monkeypatch.setattr(sim_service, "deliver_next_ball", flaky_deliver)

    async def _run():
        ws = CaptureSocket()
        await local_mgr.register("demo", ws, last_seq=0)
        sim_service.start_simulator("demo", interval_seconds=0.02, loop_forever=True)

        # Wait until we have seen the injected error, recovery, and a rollover scoreboard reset (runs==0)
        saw_rollover = False
        for _ in range(150):
            await asyncio.sleep(0.02)
            if any(
                e.get("type") == "scoreboard" and e.get("match", {}).get("runs") == 0
                for e in ws.events
            ):
                saw_rollover = True
                break

        sim_service.stop_simulator("demo")
        await asyncio.sleep(0.02)
        await local_mgr.unregister("demo", ws)
        return ws.events, saw_rollover

    events, saw_rollover = asyncio.run(_run())
    ball_events = [e for e in events if e.get("type") == "ball"]
    seqs = [e["seq"] for e in ball_events]

    assert saw_error["flag"] is True
    assert attempts["count"] >= 4
    assert len(ball_events) >= 6
    assert seqs == sorted(seqs)
    assert len(seqs) == len(set(seqs))
    assert saw_rollover is True
    assert sim_service.is_simulator_running("demo") is False
    assert any("Transient DB error" in e for e in local_mgr.get_recent_errors())

    # After rollover, persisted seqs in DB (if any delivered post-rollover) remain strictly > earlier max
    db = TestingSessionLocal()
    try:
        db_seqs = list(db.scalars(select(Ball.seq).where(Ball.match_id == "demo").order_by(Ball.seq.asc())))
        assert db_seqs == sorted(set(db_seqs))
    finally:
        db.close()
