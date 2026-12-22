import asyncio
import json
from types import SimpleNamespace

import httpx
from sqlalchemy.orm import sessionmaker

from app.config import Settings
from app.models import Ball, Match
from app.services import ai as ai_service
from app.services.intelligence_lab import sync_player_match_stats
from app.services.ws_manager import ConnectionManager


def _seed_two_matches(engine):
    Session = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    db = Session()
    try:
        m2 = Match(
            id="hist-m2",
            title="IND vs AUS — 2nd T20",
            format="T20",
            venue="Melbourne Cricket Ground",
            status="live",
            team_a="India",
            team_a_short="IND",
            team_b="Australia",
            team_b_short="AUS",
            batting_team="India",
            bowling_team="Australia",
            total_overs=20,
            current_innings=1,
        )
        db.add(m2)
        db.commit()

        b1 = Ball(
            match_id="demo",
            seq=101,
            innings=1,
            over_number=0,
            ball_in_over=1,
            over_display="0.1",
            is_legal=True,
            striker="V. Kohli",
            non_striker="R. Sharma",
            bowler="M. Starc",
            runs_off_bat=4,
            extras=0,
            extra_type=None,
            is_wicket=False,
            commentary="Crisp cover drive for four.",
        )
        b2 = Ball(
            match_id="hist-m2",
            seq=1,
            innings=1,
            over_number=0,
            ball_in_over=1,
            over_display="0.1",
            is_legal=True,
            striker="V. Kohli",
            non_striker="R. Sharma",
            bowler="M. Starc",
            runs_off_bat=6,
            extras=0,
            extra_type=None,
            is_wicket=False,
            commentary="Lofted over long-off for six.",
        )
        b3 = Ball(
            match_id="hist-m2",
            seq=2,
            innings=1,
            over_number=0,
            ball_in_over=2,
            over_display="0.2",
            is_legal=True,
            striker="V. Kohli",
            non_striker="R. Sharma",
            bowler="M. Starc",
            runs_off_bat=0,
            extras=0,
            extra_type=None,
            is_wicket=True,
            wicket_type="caught",
            dismissed_player="V. Kohli",
            commentary="Caught at mid-off!",
        )
        db.add_all([b1, b2, b3])
        db.commit()

        sync_player_match_stats(db, "demo")
        sync_player_match_stats(db, "hist-m2")
    finally:
        db.close()


def test_historical_player_intelligence_aggregation_and_battles(client, fan_token, test_db_engine):
    _seed_two_matches(test_db_engine)
    headers = {"Authorization": f"Bearer {fan_token}"}

    res = client.get("/api/players/V. Kohli/intelligence", headers=headers)
    assert res.status_code == 200
    data = res.json()
    assert data["player_name"] == "V. Kohli"
    assert data["matches_played"] == 2
    assert data["innings_count"] == 2
    assert data["total_bat_runs"] == 10
    assert data["total_bat_balls"] == 3
    assert "2 match(es)" in data["sample_size_label"]
    assert "3 balls faced" in data["sample_size_label"]
    assert len(data["match_trends"]) == 2

    bowl_res = client.get("/api/players/M. Starc/intelligence", headers=headers)
    assert bowl_res.status_code == 200
    bdata = bowl_res.json()
    assert bdata["matches_played"] == 2
    assert bdata["total_bowl_wickets"] == 1
    assert bdata["total_bowl_runs"] == 10

    bat_res = client.get("/api/matches/demo/lab/battles?scope=historical&batter=V.%20Kohli&bowler=M.%20Starc", headers=headers)
    assert bat_res.status_code == 200
    bat_json = bat_res.json()
    assert bat_json["scope"] == "historical"
    assert bat_json["historical_available"] is True
    assert bat_json["sample_matches_count"] >= 2
    assert len(bat_json["battles"]) == 1
    row = bat_json["battles"][0]
    assert row["runs"] == 10
    assert row["balls"] == 3
    assert row["wickets"] == 1


def test_historical_player_intelligence_missing_data(client, fan_token):
    res = client.get("/api/players/NonExistentPlayer99/intelligence", headers={"Authorization": f"Bearer {fan_token}"})
    assert res.status_code == 200
    data = res.json()
    assert data["matches_played"] == 0
    assert data["total_bat_runs"] == 0
    assert data["sample_size_label"] == "0 matches · 0 balls"
    assert data["data_coverage_label"] == "No persisted history"


def test_ai_report_configured_gemini_and_malformed_fallback(client, fan_token, monkeypatch):
    monkeypatch.setattr(ai_service, "get_settings", lambda: Settings(gemini_api_key="test-key", gemini_model="gemini-2.5-flash"))
    headers = {"Authorization": f"Bearer {fan_token}"}

    async def _fake_call_gemini_ok(*args, **kwargs):
        return json.dumps(
            {
                "summary": "Grounded summary from Gemini.",
                "highlights": ["H1", "H2", "H3"],
                "match_situation": "Balanced contest.",
                "key_insights": ["Insight 1"],
            }
        )

    monkeypatch.setattr(ai_service, "_call_gemini", _fake_call_gemini_ok)
    res_ok = client.post("/api/matches/demo/lab/report", headers=headers)
    assert res_ok.status_code == 200
    body_ok = res_ok.json()
    assert body_ok["source"] == "gemini_match_data"
    assert body_ok["summary"] == "Grounded summary from Gemini."
    assert body_ok["grounded"] is True

    async def _fake_call_gemini_bad(*args, **kwargs):
        return "not-valid-json{{"

    monkeypatch.setattr(ai_service, "_call_gemini", _fake_call_gemini_bad)
    res_fb = client.post("/api/matches/demo/lab/report", headers=headers)
    assert res_fb.status_code == 200
    body_fb = res_fb.json()
    assert body_fb["source"] == "match_data"
    assert body_fb["grounded"] is True
    assert len(body_fb["turning_points"]) >= 1
    assert len(body_fb["tactical_observations"]) >= 1


def test_call_gemini_retries_on_transient_503(monkeypatch):
    monkeypatch.setattr(ai_service, "get_settings", lambda: Settings(gemini_api_key="test-key", gemini_model="gemini-2.5-flash"))
    calls = {"count": 0}

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def post(self, url, json=None):
            calls["count"] += 1
            if calls["count"] == 1:
                return SimpleNamespace(status_code=503, json=lambda: {})
            return SimpleNamespace(
                status_code=200,
                json=lambda: {"candidates": [{"content": {"parts": [{"text": "Recovered response"}]}}]},
            )

    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)
    out = asyncio.run(ai_service._call_gemini("hello", max_retries=1))
    assert calls["count"] == 2
    assert out == "Recovered response"


def test_redis_reconnect_metrics_on_failure():
    async def _run():
        mgr = ConnectionManager(redis_url="redis://127.0.0.1:6399/0")
        ok = await mgr._connect_redis()
        assert ok is False
        metrics = mgr.performance_metrics()
        assert metrics["redis_reconnect_attempts"] == 1
        assert metrics["redis_last_error"] is not None

    asyncio.run(_run())
