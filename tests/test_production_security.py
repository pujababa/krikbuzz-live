from pathlib import Path
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.config import Settings
from app.database import Base
from app.models import Match, User
from app.services.cricket import ensure_demo_seed


def test_production_rejects_weak_secret_key():
    weak = Settings(environment="production", secret_key="dev-secret-key-change-in-production-32bytes")
    with pytest.raises(RuntimeError):
        weak.validate_production_security()

    strong = Settings(environment="production", secret_key="prod-secret-key-that-is-at-least-32-chars-long")
    strong.validate_production_security()


def test_production_does_not_seed_default_demo_credentials(tmp_path, monkeypatch):
    prod_settings = Settings(
        environment="production",
        secret_key="prod-secret-key-that-is-at-least-32-chars-long",
    )
    import app.services.cricket as cricket_mod

    monkeypatch.setattr(cricket_mod, "get_settings", lambda: prod_settings)

    db_file = tmp_path / "prod_check.db"
    engine = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)
    db = Session()
    try:
        ensure_demo_seed(db)
        assert db.scalar(select(User).where(User.username == "admin")) is None
        assert db.scalar(select(User).where(User.username == "fan_demo")) is None
        assert db.get(Match, "demo") is not None
    finally:
        db.close()
        engine.dispose()


def test_no_hardcoded_secrets_in_static_frontend():
    static_dir = Path("static")
    for p in static_dir.rglob("*"):
        if p.is_file() and p.suffix in {".html", ".js", ".css", ".webmanifest"}:
            text = p.read_text(encoding="utf-8", errors="ignore")
            assert "admin123" not in text
            assert "fan123" not in text
            assert "GEMINI_API_KEY" not in text
            assert "AIza" not in text
