import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.config import Settings
from app.database import Base, get_db
from app.main import create_app
from app.routers.matches import _CHAT_RATE_WINDOW
from app.services.cricket import ensure_demo_seed
from app.services.simulator import _LAST_SEQ_BY_MATCH, stop_simulator


@pytest.fixture()
def test_db_engine(tmp_path):
    db_file = tmp_path / "test_krikbuzz.db"
    engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False},
        future=True,
    )
    Base.metadata.create_all(bind=engine)
    yield engine
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


@pytest.fixture()
def client(test_db_engine, monkeypatch):
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_db_engine)

    # Ensure background tasks (WS replay, AI commentary) also use the test DB engine
    import app.database as app_db
    import app.routers.ws as ws_router
    import app.services.ai as ai_service
    import app.services.simulator as sim_service

    monkeypatch.setattr(app_db, "SessionLocal", TestingSessionLocal)
    monkeypatch.setattr(ws_router, "SessionLocal", TestingSessionLocal)
    monkeypatch.setattr(ai_service, "SessionLocal", TestingSessionLocal)
    monkeypatch.setattr(sim_service, "SessionLocal", TestingSessionLocal)

    import app.main as app_main
    monkeypatch.setattr(app_main, "get_settings", lambda: Settings(auto_start_demo_simulator=False))

    _CHAT_RATE_WINDOW.clear()
    _LAST_SEQ_BY_MATCH.clear()

    app = create_app()

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db

    db = TestingSessionLocal()
    try:
        ensure_demo_seed(db)
    finally:
        db.close()

    with TestClient(app) as tc:
        yield tc

    stop_simulator("demo")


@pytest.fixture()
def fan_token(client: TestClient) -> str:
    resp = client.post(
        "/api/auth/signup",
        json={
            "username": "fan_test",
            "email": "fan_test@example.com",
            "password": "password123",
            "role": "fan",
        },
    )
    assert resp.status_code == 201
    client.cookies.clear()
    return resp.json()["access_token"]


@pytest.fixture()
def admin_token(client: TestClient) -> str:
    resp = client.post(
        "/api/auth/login",
        json={"username": "admin", "password": "admin123"},
    )
    assert resp.status_code == 200
    client.cookies.clear()
    return resp.json()["access_token"]
