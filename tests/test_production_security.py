from concurrent.futures import ThreadPoolExecutor
import hashlib
import logging
import os
from pathlib import Path
import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from app.auth import hash_password, verify_password
from app.config import Settings
from app.database import Base
from app.models import Ball, Match, User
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


def _make_prod_session(tmp_path, db_name: str = "prod_bootstrap.db"):
    db_file = tmp_path / db_name
    engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False, "timeout": 10},
    )
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)
    return db_file, engine, Session


def _marker_hashes(db) -> list[str]:
    import app.services.cricket as cricket_mod

    return list(db.execute(select(cricket_mod._BOOTSTRAP_RESET_MARKERS.c.token_hash)).scalars().all())


def test_production_bootstrap_creates_admin_on_already_seeded_db(tmp_path, monkeypatch):
    import app.services.cricket as cricket_mod

    _, engine, Session = _make_prod_session(tmp_path)
    db = Session()
    try:
        monkeypatch.setattr(
            cricket_mod,
            "get_settings",
            lambda: Settings(
                environment="production",
                secret_key="prod-secret-key-that-is-at-least-32-chars-long",
            ),
        )
        ensure_demo_seed(db)
        assert db.get(Match, "demo") is not None
        assert db.scalar(select(func.count()).select_from(Ball).where(Ball.match_id == "demo")) > 0
        assert db.scalar(select(User).where(User.role == "admin")) is None

        monkeypatch.setattr(
            cricket_mod,
            "get_settings",
            lambda: Settings(
                environment="production",
                secret_key="prod-secret-key-that-is-at-least-32-chars-long",
                admin_bootstrap_password="StrongNewPassword!123",
            ),
        )
        ensure_demo_seed(db)
        db.expire_all()

        admin = db.scalar(select(User).where(User.role == "admin"))
        assert admin is not None
        assert admin.username == "admin"
        assert admin.is_active is True
        assert verify_password("StrongNewPassword!123", admin.password_hash)
    finally:
        db.close()
        engine.dispose()


def test_production_bootstrap_create_integrity_error_reraises_when_no_admin_exists(tmp_path, monkeypatch):
    from sqlalchemy.exc import IntegrityError
    import app.services.cricket as cricket_mod

    _, engine, Session = _make_prod_session(tmp_path)
    db = Session()
    try:
        monkeypatch.setattr(
            cricket_mod,
            "get_settings",
            lambda: Settings(
                environment="production",
                secret_key="prod-secret-key-that-is-at-least-32-chars-long",
                admin_bootstrap_password="PlaceholderPassword!1",
            ),
        )

        def fail_commit():
            raise IntegrityError("INSERT", {}, Exception("unrelated constraint"))

        monkeypatch.setattr(db, "commit", fail_commit)
        with pytest.raises(IntegrityError):
            ensure_demo_seed(db)

        db.expire_all()
        assert db.scalar(select(User).where(User.role == "admin")) is None
    finally:
        db.close()
        engine.dispose()


def test_production_bootstrap_never_promotes_existing_fan(tmp_path, monkeypatch):
    import app.services.cricket as cricket_mod

    _, engine, Session = _make_prod_session(tmp_path)
    db = Session()
    try:
        db.add(
            User(
                username="admin",
                email="fan_named_admin@example.com",
                password_hash=hash_password("FanPass!123"),
                role="fan",
                is_active=True,
            )
        )
        db.commit()

        monkeypatch.setattr(
            cricket_mod,
            "get_settings",
            lambda: Settings(
                environment="production",
                secret_key="prod-secret-key-that-is-at-least-32-chars-long",
                admin_bootstrap_password="StrongNewPassword!123",
                admin_bootstrap_reset_token="a" * 40,
            ),
        )
        ensure_demo_seed(db)
        db.expire_all()

        user = db.scalar(select(User).where(User.username == "admin"))
        assert user.role == "fan"
        assert verify_password("FanPass!123", user.password_hash)
        assert db.scalar(select(User).where(User.role == "admin")) is None
        assert _marker_hashes(db) == []
    finally:
        db.close()
        engine.dispose()


def test_production_bootstrap_token_reset_runs_once_and_stores_only_token_hash(tmp_path, monkeypatch):
    import app.services.cricket as cricket_mod

    db_file, engine, Session = _make_prod_session(tmp_path)
    reset_pw = "NewAdminPass!456"
    reset_token = "rt_" + "x" * 40
    expected_token_hash = hashlib.sha256(reset_token.encode("utf-8")).hexdigest()
    password_sha256 = hashlib.sha256(reset_pw.encode("utf-8")).hexdigest()

    db = Session()
    try:
        db.add(
            User(
                username="chief_admin",
                email="chief@krikbuzz.live",
                password_hash=hash_password("OldAdminPass!123"),
                role="admin",
                is_active=False,
            )
        )
        db.add(
            User(
                username="regular_fan",
                email="fan@example.com",
                password_hash=hash_password("FanPass!123"),
                role="fan",
                is_active=True,
            )
        )
        db.commit()

        # Missing token leaves existing admin unchanged
        monkeypatch.setattr(
            cricket_mod,
            "get_settings",
            lambda: Settings(
                environment="production",
                secret_key="prod-secret-key-that-is-at-least-32-chars-long",
                admin_bootstrap_password=reset_pw,
                admin_bootstrap_reset_token="",
            ),
        )
        ensure_demo_seed(db)
        db.expire_all()
        assert verify_password("OldAdminPass!123", db.scalar(select(User).where(User.username == "chief_admin")).password_hash)
        assert _marker_hashes(db) == []

        # Short/invalid token (< 32 chars) is rejected safely
        monkeypatch.setattr(
            cricket_mod,
            "get_settings",
            lambda: Settings(
                environment="production",
                secret_key="prod-secret-key-that-is-at-least-32-chars-long",
                admin_bootstrap_password=reset_pw,
                admin_bootstrap_reset_token="too-short",
            ),
        )
        ensure_demo_seed(db)
        db.expire_all()
        assert verify_password("OldAdminPass!123", db.scalar(select(User).where(User.username == "chief_admin")).password_hash)
        assert _marker_hashes(db) == []

        # Valid token resets admin once and stores ONLY SHA-256(token)
        monkeypatch.setattr(
            cricket_mod,
            "get_settings",
            lambda: Settings(
                environment="production",
                secret_key="prod-secret-key-that-is-at-least-32-chars-long",
                admin_bootstrap_password=reset_pw,
                admin_bootstrap_reset_token=reset_token,
            ),
        )
        ensure_demo_seed(db)
        db.expire_all()
        admin = db.scalar(select(User).where(User.username == "chief_admin"))
        assert verify_password(reset_pw, admin.password_hash)
        assert admin.is_active is True

        # Simulate admin changing password after reset
        admin.password_hash = hash_password("LaterChangedPass!789")
        db.commit()
    finally:
        db.close()
        engine.dispose()

    # Simulate full process restart with new engine & session
    engine2 = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False, "timeout": 10},
    )
    Session2 = sessionmaker(bind=engine2)
    db2 = Session2()
    try:
        hashes = _marker_hashes(db2)
        assert hashes == [expected_token_hash]
        assert password_sha256 not in hashes
        assert reset_token not in hashes

        # Same token must NOT reset password again after restart
        ensure_demo_seed(db2)
        db2.expire_all()
        admin = db2.scalar(select(User).where(User.username == "chief_admin"))
        assert verify_password("LaterChangedPass!789", admin.password_hash)
        assert not verify_password(reset_pw, admin.password_hash)
        assert len(list(db2.scalars(select(User).where(User.role == "admin")))) == 1

        fan = db2.scalar(select(User).where(User.username == "regular_fan"))
        assert fan.role == "fan"
        assert verify_password("FanPass!123", fan.password_hash)
    finally:
        db2.close()
        engine2.dispose()


def test_production_bootstrap_reset_rolls_back_password_and_marker_on_db_failure(tmp_path, monkeypatch):
    import app.services.cricket as cricket_mod

    _, engine, Session = _make_prod_session(tmp_path)
    db = Session()
    try:
        db.add(
            User(
                username="chief_admin",
                email="chief@krikbuzz.live",
                password_hash=hash_password("OldAdminPass!123"),
                role="admin",
                is_active=True,
            )
        )
        db.commit()

        monkeypatch.setattr(
            cricket_mod,
            "get_settings",
            lambda: Settings(
                environment="production",
                secret_key="prod-secret-key-that-is-at-least-32-chars-long",
                admin_bootstrap_password="NewAdminPass!456",
                admin_bootstrap_reset_token="b" * 40,
            ),
        )

        def fail_commit():
            raise RuntimeError("Simulated DB commit failure")

        monkeypatch.setattr(db, "commit", fail_commit)
        with pytest.raises(RuntimeError, match="Simulated DB commit failure"):
            ensure_demo_seed(db)

        db.expire_all()
        admin = db.scalar(select(User).where(User.username == "chief_admin"))
        assert verify_password("OldAdminPass!123", admin.password_hash)
        assert _marker_hashes(db) == []
    finally:
        db.close()
        engine.dispose()


def test_production_bootstrap_concurrent_startup_consumes_token_once(tmp_path, monkeypatch):
    import threading
    import app.services.cricket as cricket_mod

    _, engine, Session = _make_prod_session(tmp_path)
    seed_db = Session()
    try:
        seed_db.add(
            User(
                username="chief_admin",
                email="chief@krikbuzz.live",
                password_hash=hash_password("OldAdminPass!123"),
                role="admin",
                is_active=True,
            )
        )
        seed_db.commit()
    finally:
        seed_db.close()

    monkeypatch.setattr(
        cricket_mod,
        "get_settings",
        lambda: Settings(
            environment="production",
            secret_key="prod-secret-key-that-is-at-least-32-chars-long",
            admin_bootstrap_password="ConcurrentPass!456",
            admin_bootstrap_reset_token="c" * 40,
        ),
    )

    barrier = threading.Barrier(2)

    def run_startup():
        s = Session()
        try:
            barrier.wait(timeout=5)
            ensure_demo_seed(s)
        finally:
            s.close()

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(run_startup)
            f2 = pool.submit(run_startup)
            f1.result()
            f2.result()

        check_db = Session()
        try:
            admin = check_db.scalar(select(User).where(User.role == "admin"))
            assert verify_password("ConcurrentPass!456", admin.password_hash)
            assert len(_marker_hashes(check_db)) == 1
            assert check_db.get(Match, "demo") is not None
            assert check_db.scalar(select(func.count()).select_from(Ball).where(Ball.match_id == "demo")) == 7
        finally:
            check_db.close()
    finally:
        engine.dispose()


def test_production_bootstrap_aborts_when_multiple_admins_exist(tmp_path, monkeypatch, caplog):
    import app.services.cricket as cricket_mod

    _, engine, Session = _make_prod_session(tmp_path)
    db = Session()
    try:
        db.add(User(username="admin1", email="a1@krikbuzz.live", password_hash=hash_password("PassOne!123"), role="admin"))
        db.add(User(username="admin2", email="a2@krikbuzz.live", password_hash=hash_password("PassTwo!123"), role="admin"))
        db.commit()

        monkeypatch.setattr(
            cricket_mod,
            "get_settings",
            lambda: Settings(
                environment="production",
                secret_key="prod-secret-key-that-is-at-least-32-chars-long",
                admin_bootstrap_password="OverridePass!999",
                admin_bootstrap_reset_token="d" * 40,
            ),
        )
        with caplog.at_level(logging.WARNING, logger="app.services.cricket"):
            ensure_demo_seed(db)

        assert any("ADMIN_BOOTSTRAP_RESET_TOKEN aborted: found 2 admin accounts" in rec.message for rec in caplog.records)
        db.expire_all()
        assert verify_password("PassOne!123", db.scalar(select(User).where(User.username == "admin1")).password_hash)
        assert verify_password("PassTwo!123", db.scalar(select(User).where(User.username == "admin2")).password_hash)
        assert _marker_hashes(db) == []
    finally:
        db.close()
        engine.dispose()


@pytest.mark.skipif(
    not os.environ.get("TEST_POSTGRES_URL"),
    reason=(
        "TEST_POSTGRES_URL not configured; SQLite concurrency tests do not prove "
        "PostgreSQL READ COMMITTED behavior."
    ),
)
def test_postgres_concurrent_startup_consumes_reset_token_once(monkeypatch):
    """Run ONLY against a dedicated disposable PostgreSQL test database.

    WARNING: TEST_POSTGRES_URL MUST point to a dedicated disposable test database
    (never production). This test creates schema tables if missing and does NOT
    drop them afterward, so the target database may retain the created schema.
    It temporarily inserts one uniquely identified test admin account and one
    reset-token marker, and deletes only those records in its finally block.
    It refuses to run if any admin account already exists in the target database.
    """
    import threading
    import uuid
    from sqlalchemy import inspect
    import app.services.cricket as cricket_mod

    pg_url = os.environ["TEST_POSTGRES_URL"].strip()
    if pg_url.startswith("postgresql://") and "+psycopg" not in pg_url:
        pg_url = pg_url.replace("postgresql://", "postgresql+psycopg://", 1)

    engine = create_engine(pg_url, pool_pre_ping=True, future=True)
    Session = sessionmaker(bind=engine)

    run_id = uuid.uuid4().hex[:10]
    test_username = f"pg_test_admin_{run_id}"
    test_email = f"{test_username}@example.test"
    token = f"pg_{run_id}_" + "e" * 32
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    test_admin_id: int | None = None

    try:
        Base.metadata.create_all(bind=engine)

        seed_db = Session()
        try:
            existing_admin_count = int(
                seed_db.scalar(select(func.count()).select_from(User).where(User.role == "admin")) or 0
            )
            assert existing_admin_count == 0, (
                "TEST_POSTGRES_URL must point to an empty/disposable test database with no existing admin accounts."
            )

            test_admin = User(
                username=test_username,
                email=test_email,
                password_hash=hash_password("OldPgTestPass!123"),
                role="admin",
                is_active=True,
            )
            seed_db.add(test_admin)
            seed_db.commit()
            test_admin_id = test_admin.id
        except Exception:
            seed_db.rollback()
            raise
        finally:
            seed_db.close()

        monkeypatch.setattr(
            cricket_mod,
            "get_settings",
            lambda: Settings(
                environment="production",
                secret_key="prod-secret-key-that-is-at-least-32-chars-long",
                admin_bootstrap_password="NewPgTestResetPass!456",
                admin_bootstrap_reset_token=token,
            ),
        )

        barrier = threading.Barrier(2)

        def run_startup():
            s = Session()
            try:
                barrier.wait(timeout=5)
                ensure_demo_seed(s)
            except Exception:
                s.rollback()
                raise
            finally:
                s.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(run_startup)
            f2 = pool.submit(run_startup)
            f1.result()
            f2.result()

        check_db = Session()
        try:
            admin = check_db.get(User, test_admin_id)
            assert admin is not None
            assert admin.username == test_username
            assert verify_password("NewPgTestResetPass!456", admin.password_hash)
            assert admin.is_active is True

            admin_count = int(
                check_db.scalar(select(func.count()).select_from(User).where(User.role == "admin")) or 0
            )
            assert admin_count == 1

            rows = list(
                check_db.execute(
                    select(cricket_mod._BOOTSTRAP_RESET_MARKERS.c.token_hash).where(
                        cricket_mod._BOOTSTRAP_RESET_MARKERS.c.token_hash == token_hash
                    )
                ).scalars().all()
            )
            assert rows == [token_hash]
        finally:
            check_db.close()
    finally:
        cleanup_db = None
        try:
            cleanup_db = Session()
            table_names = set(inspect(engine).get_table_names())
            if cricket_mod._BOOTSTRAP_RESET_MARKERS.name in table_names:
                cleanup_db.execute(
                    cricket_mod._BOOTSTRAP_RESET_MARKERS.delete().where(
                        cricket_mod._BOOTSTRAP_RESET_MARKERS.c.token_hash == token_hash
                    )
                )
            if User.__table__.name in table_names:
                if test_admin_id is not None:
                    user_to_remove = cleanup_db.scalar(
                        select(User).where(User.id == test_admin_id, User.username == test_username)
                    )
                else:
                    user_to_remove = cleanup_db.scalar(
                        select(User).where(User.username == test_username, User.email == test_email)
                    )
                if user_to_remove is not None:
                    cleanup_db.delete(user_to_remove)
            cleanup_db.commit()
        except Exception:
            if cleanup_db is not None:
                cleanup_db.rollback()
            raise
        finally:
            try:
                if cleanup_db is not None:
                    cleanup_db.close()
            finally:
                engine.dispose()
