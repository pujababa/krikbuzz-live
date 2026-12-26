import asyncio
import app.services.ai as ai_service


def test_ai_summary_has_three_highlights_and_grounded_stats(client, fan_token):
    res = client.post("/api/matches/demo/ai-summary", headers={"Authorization": f"Bearer {fan_token}"})
    assert res.status_code == 200
    body = res.json()
    assert body["match_id"] == "demo"
    assert body["grounded"] is True
    assert len(body["highlights"]) == 3
    assert "15/0" in body["summary"]
    assert body["match_situation"]
    assert len(body["key_insights"]) >= 1


def test_ai_player_analysis_batter_bowler_and_unknown(client, fan_token):
    headers = {"Authorization": f"Bearer {fan_token}"}
    bat_res = client.post(
        "/api/matches/demo/ai-player-analysis",
        json={"player_name": "Virat Kohli", "role": "auto"},
        headers=headers,
    )
    assert bat_res.status_code == 200
    bat_body = bat_res.json()
    assert bat_body["role"] == "batter"
    assert bat_body["batting"]["runs"] == 9
    assert bat_body["batting"]["balls"] == 3
    assert bat_body["grounded"] is True

    bowl_res = client.post(
        "/api/matches/demo/ai-player-analysis",
        json={"player_name": "Mitchell Starc", "role": "bowler"},
        headers=headers,
    )
    assert bowl_res.status_code == 200
    bowl_body = bowl_res.json()
    assert bowl_body["role"] == "bowler"
    assert bowl_body["bowling"]["overs"] == "1.0"
    assert bowl_body["bowling"]["runs"] == 15

    missing_res = client.post(
        "/api/matches/demo/ai-player-analysis",
        json={"player_name": "Unknown Player", "role": "auto"},
        headers=headers,
    )
    assert missing_res.status_code == 404


def test_ask_the_match_partnerships_and_refusal(client, fan_token):
    headers = {"Authorization": f"Bearer {fan_token}"}
    p_res = client.post(
        "/api/matches/demo/ask",
        json={"question": "What are the partnerships so far?"},
        headers=headers,
    )
    assert p_res.status_code == 200
    assert p_res.json()["answered"] is True
    assert "15" in p_res.json()["answer"]

    refusal_res = client.post(
        "/api/matches/demo/ask",
        json={"question": "What is the weather forecast at the stadium?"},
        headers=headers,
    )
    assert refusal_res.status_code == 200
    assert refusal_res.json()["grounded"] is True
    assert refusal_res.json()["answered"] is False


def test_ai_failure_never_blocks_ball_delivery(client, admin_token, monkeypatch):
    async def broken_gemini(*_args, **_kwargs):
        raise RuntimeError("Simulated Gemini outage")

    monkeypatch.setattr(ai_service, "_call_gemini", broken_gemini)

    sim_res = client.post(
        "/api/matches/demo/simulate",
        json={"action": "custom", "runs_off_bat": 4, "commentary": "Cover drive for four!"},
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert sim_res.status_code == 200
    assert sim_res.json()["status"] == "ball_delivered"
    assert sim_res.json()["ball"]["seq"] == 8

    # Verify background task doesn't crash even if Gemini fails
    ball_id = sim_res.json()["ball"]["id"]
    asyncio.run(ai_service.generate_ai_commentary_task(ball_id, "demo"))


def test_ai_commentary_persists_grounded_data_and_gemini_paths(client, admin_token, test_db_engine, monkeypatch):
    import json
    from types import SimpleNamespace
    import httpx
    from sqlalchemy.orm import sessionmaker
    from app.config import Settings
    from app.models import Ball

    # 1. Slow/hanging Gemini never blocks ball delivery endpoint
    async def slow_gemini(*_args, **_kwargs):
        await asyncio.sleep(0.5)
        return "AI Live: Crisp boundary!"

    monkeypatch.setattr(ai_service, "_call_gemini", slow_gemini)
    sim_res = client.post(
        "/api/matches/demo/simulate",
        json={"action": "custom", "runs_off_bat": 6, "commentary": "Launched over long-on!"},
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert sim_res.status_code == 200
    ball_id = sim_res.json()["ball"]["id"]

    # 2. Commentary task uses stored ball data & persists ai_commentary
    captured_prompts = []

    async def grounded_gemini(prompt, **_kwargs):
        captured_prompts.append(prompt)
        return "AI Broadcast: Kohli dispatches Starc over long-on for six!"

    monkeypatch.setattr(ai_service, "_call_gemini", grounded_gemini)
    asyncio.run(ai_service.generate_ai_commentary_task(ball_id, "demo"))
    assert len(captured_prompts) == 1
    assert "Josh Hazlewood" in captured_prompts[0]
    assert "Virat Kohli" in captured_prompts[0]
    assert "1.1" in captured_prompts[0]

    Session = sessionmaker(bind=test_db_engine)
    db = Session()
    try:
        ball = db.get(Ball, ball_id)
        assert ball is not None
        assert ball.ai_commentary == "AI Broadcast: Kohli dispatches Starc over long-on for six!"
    finally:
        db.close()

    # 3. Real _call_gemini timeout & non-retryable 400 error handling
    monkeypatch.undo()
    monkeypatch.setattr(ai_service, "get_settings", lambda: Settings(gemini_api_key="test-key", gemini_model="gemini-2.5-flash"))

    class TimeoutClient:
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def post(self, *args, **kwargs):
            raise httpx.ReadTimeout("timed out")

    monkeypatch.setattr(httpx, "AsyncClient", TimeoutClient)
    assert asyncio.run(ai_service._call_gemini("hi", max_retries=1)) is None

    class BadStatusClient:
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def post(self, *args, **kwargs):
            return SimpleNamespace(status_code=400, json=lambda: {})

    monkeypatch.setattr(httpx, "AsyncClient", BadStatusClient)
    assert asyncio.run(ai_service._call_gemini("hi", max_retries=1)) is None


def test_ask_summary_and_moderation_with_configured_gemini_and_malformed_json(client, fan_token, monkeypatch):
    from app.config import Settings

    monkeypatch.setattr(ai_service, "get_settings", lambda: Settings(gemini_api_key="test-key", gemini_model="gemini-2.5-flash"))
    headers = {"Authorization": f"Bearer {fan_token}"}

    # 1. Ask the Match uses Gemini with stored match context when configured
    seen = []

    async def fake_ask_gemini(prompt, **_kwargs):
        seen.append(prompt)
        return "India are 21/0 in 1.1 overs based on recorded data."

    monkeypatch.setattr(ai_service, "_call_gemini", fake_ask_gemini)
    ask_ok = client.post("/api/matches/demo/ask", json={"question": "What is the score?"}, headers=headers)
    assert ask_ok.status_code == 200
    assert ask_ok.json()["source"] == "gemini_match_data"
    assert ask_ok.json()["answered"] is True
    assert "India" in seen[0]

    # 2. Unanswerable question is refused BEFORE calling Gemini
    seen.clear()
    refused = client.post("/api/matches/demo/ask", json={"question": "What is the pitch report and toss?"}, headers=headers)
    assert refused.status_code == 200
    assert refused.json()["answered"] is False
    assert refused.json()["grounded"] is True
    assert seen == []

    # 3. Malformed JSON in ai-summary falls back cleanly to match_data
    async def bad_json_gemini(*_args, **_kwargs):
        return "{not-valid-json"

    monkeypatch.setattr(ai_service, "_call_gemini", bad_json_gemini)
    summ = client.post("/api/matches/demo/ai-summary", headers=headers)
    assert summ.status_code == 200
    assert summ.json()["source"] == "match_data"
    assert len(summ.json()["highlights"]) == 3

    # 4. Gemini chat moderation BLOCK -> HTTP 422, ALLOW -> HTTP 201
    async def block_gemini(*_args, **_kwargs):
        return "BLOCK"

    monkeypatch.setattr(ai_service, "_call_gemini", block_gemini)
    blocked_chat = client.post("/api/matches/demo/chat", json={"message": "hostile taunt"}, headers=headers)
    assert blocked_chat.status_code == 422

    async def allow_gemini(*_args, **_kwargs):
        return "ALLOW"

    monkeypatch.setattr(ai_service, "_call_gemini", allow_gemini)
    allowed_chat = client.post("/api/matches/demo/chat", json={"message": "Great batting!"}, headers=headers)
    assert allowed_chat.status_code == 201


def test_unexpected_gemini_exception_persists_and_broadcasts_fallback_commentary(
    client, admin_token, test_db_engine, monkeypatch
):
    from sqlalchemy.orm import sessionmaker
    from app.models import Ball

    async def boom_gemini(*_args, **_kwargs):
        raise RuntimeError("Unexpected Gemini crash")

    broadcast_events = []

    async def fake_broadcast(match_id, payload):
        broadcast_events.append((match_id, payload))

    monkeypatch.setattr(ai_service, "_call_gemini", boom_gemini)
    monkeypatch.setattr(ai_service.ws_manager, "broadcast", fake_broadcast)

    sim_res = client.post(
        "/api/matches/demo/simulate",
        json={"action": "custom", "runs_off_bat": 4, "commentary": "Crisp drive!"},
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert sim_res.status_code == 200
    ball_id = sim_res.json()["ball"]["id"]
    broadcast_events.clear()

    asyncio.run(ai_service.generate_ai_commentary_task(ball_id, "demo"))

    Session = sessionmaker(bind=test_db_engine)
    db = Session()
    try:
        ball = db.get(Ball, ball_id)
        assert ball is not None
        assert ball.ai_commentary is not None
        assert ball.ai_commentary.startswith("AI Insight:")
        expected = ball.ai_commentary
    finally:
        db.close()

    assert len(broadcast_events) == 1
    assert broadcast_events[0][0] == "demo"
    assert broadcast_events[0][1]["type"] == "commentary_update"
    assert broadcast_events[0][1]["ball_id"] == ball_id
    assert broadcast_events[0][1]["ai_commentary"] == expected


def test_ask_the_match_word_boundary_keyword_matching(client, fan_token):
    headers = {"Authorization": f"Bearer {fan_token}"}

    # Substring traps must NOT falsely match "out", "rr", or "rain"
    for trap_q in (
        "Tell me about this game without guessing",
        "What is happening without a break",
        "Describe the current situation",
        "Use your brain here",
        "When does the train leave?",
    ):
        res = client.post("/api/matches/demo/ask", json={"question": trap_q}, headers=headers)
        assert res.status_code == 200
        body = res.json()
        assert body["grounded"] is True
        assert body["answered"] is False, f"Unexpected match for: {trap_q}"
        assert "not available in the match database" not in body["answer"]

    # Standalone keywords still match correctly
    out_res = client.post("/api/matches/demo/ask", json={"question": "Is anyone out yet?"}, headers=headers)
    assert out_res.status_code == 200
    assert out_res.json()["answered"] is True
    assert "wickets" in out_res.json()["answer"].lower()

    rr_res = client.post("/api/matches/demo/ask", json={"question": "What is the RR?"}, headers=headers)
    assert rr_res.status_code == 200
    assert rr_res.json()["answered"] is True
    assert "run rate" in rr_res.json()["answer"].lower()

    # Unsupported standalone keyword remains refused
    rain_res = client.post("/api/matches/demo/ask", json={"question": "Will it rain later?"}, headers=headers)
    assert rain_res.status_code == 200
    assert rain_res.json()["answered"] is False
    assert "not available in the match database" in rain_res.json()["answer"].lower()


def test_ask_the_match_returns_fresh_snapshot_metadata_across_requests(client, fan_token, admin_token):
    from datetime import datetime

    fan_headers = {"Authorization": f"Bearer {fan_token}"}
    admin_headers = {"Authorization": f"Bearer {admin_token}"}

    first_res = client.post(
        "/api/matches/demo/ask",
        json={"question": "What is the current score?"},
        headers=fan_headers,
    )
    assert first_res.status_code == 200
    first = first_res.json()
    assert isinstance(first["snapshot_seq"], int)
    assert first["snapshot_at"]
    datetime.fromisoformat(first["snapshot_at"])
    assert "15/0" in first["answer"]

    sim_res = client.post(
        "/api/matches/demo/simulate",
        json={"action": "custom", "runs_off_bat": 4, "commentary": "Fresh boundary!"},
        headers=admin_headers,
    )
    assert sim_res.status_code == 200
    new_seq = sim_res.json()["ball"]["seq"]

    second_res = client.post(
        "/api/matches/demo/ask",
        json={"question": "What is the current score?"},
        headers=fan_headers,
    )
    assert second_res.status_code == 200
    second = second_res.json()
    assert isinstance(second["snapshot_seq"], int)
    assert second["snapshot_seq"] == new_seq
    assert second["snapshot_seq"] > first["snapshot_seq"]
    assert second["snapshot_at"]
    datetime.fromisoformat(second["snapshot_at"])
    assert "19/0" in second["answer"]


def test_ask_the_match_current_batters_and_bowler(client, fan_token, admin_token):
    fan_headers = {"Authorization": f"Bearer {fan_token}"}
    admin_headers = {"Authorization": f"Bearer {admin_token}"}

    # Simulate one ball in over 2 so Josh Hazlewood becomes the current bowler
    # while Mitchell Starc still has over 1 bowled.
    sim_res = client.post(
        "/api/matches/demo/simulate",
        json={"action": "custom", "runs_off_bat": 0, "commentary": "Dot ball to start over 2."},
        headers=admin_headers,
    )
    assert sim_res.status_code == 200
    latest_bowler = sim_res.json()["ball"]["bowler"]
    assert latest_bowler == "Josh Hazlewood"

    # 1. Combined question returns BOTH active batters (with striker marker) AND current bowler
    both_res = client.post(
        "/api/matches/demo/ask",
        json={"question": "Who are the two current batters and who is the current bowler?"},
        headers=fan_headers,
    )
    assert both_res.status_code == 200
    both_body = both_res.json()
    assert both_body["answered"] is True
    assert both_body["grounded"] is True
    assert "Rohit Sharma" in both_body["answer"]
    assert "Virat Kohli" in both_body["answer"]
    assert "on strike" in both_body["answer"]
    assert "Josh Hazlewood" in both_body["answer"]
    assert "Top scorer so far" not in both_body["answer"]

    # 2. Current batters only
    bat_res = client.post(
        "/api/matches/demo/ask",
        json={"question": "Who are the current batters?"},
        headers=fan_headers,
    )
    assert bat_res.status_code == 200
    bat_answer = bat_res.json()["answer"]
    assert "Rohit Sharma" in bat_answer
    assert "Virat Kohli" in bat_answer
    assert "on strike" in bat_answer
    assert "Top scorer so far" not in bat_answer

    # 3. Current bowler only returns the latest delivery's bowler (not a different wicket leader)
    wkt_res = client.post(
        "/api/matches/demo/simulate",
        json={"action": "custom", "runs_off_bat": 0, "is_wicket": True, "wicket_type": "bowled"},
        headers=admin_headers,
    )
    assert wkt_res.status_code == 200
    # Complete over 2 (4 more legal balls) and bowl 1 ball of over 3 with Pat Cummins (0 wickets)
    for _ in range(5):
        r = client.post(
            "/api/matches/demo/simulate",
            json={"action": "custom", "runs_off_bat": 1},
            headers=admin_headers,
        )
        assert r.status_code == 200
        last_bowler = r.json()["ball"]["bowler"]
    assert last_bowler == "Pat Cummins"

    bowl_res = client.post(
        "/api/matches/demo/ask",
        json={"question": "Who is the current bowler?"},
        headers=fan_headers,
    )
    assert bowl_res.status_code == 200
    assert "Current bowler: Pat Cummins" in bowl_res.json()["answer"]

    # 4. Top scorer regression check still returns highest-run batter
    top_res = client.post(
        "/api/matches/demo/ask",
        json={"question": "Who is the top scorer?"},
        headers=fan_headers,
    )
    assert top_res.status_code == 200
    assert "Top scorer so far is" in top_res.json()["answer"]


def test_ask_the_match_current_batters_and_bowler_empty_match(client, fan_token, admin_token):
    fan_headers = {"Authorization": f"Bearer {fan_token}"}
    admin_headers = {"Authorization": f"Bearer {admin_token}"}

    # Create a brand new match with zero deliveries
    cm = client.post(
        "/api/matches",
        json={
            "id": "empty-ask-match",
            "title": "ENG vs PAK",
            "venue": "Lord's",
            "team_a": "England",
            "team_a_short": "ENG",
            "team_b": "Pakistan",
            "team_b_short": "PAK",
            "batting_team": "England",
            "bowling_team": "Pakistan",
            "total_overs": 20,
            "status": "upcoming",
        },
        headers=admin_headers,
    )
    assert cm.status_code == 201

    res = client.post(
        "/api/matches/empty-ask-match/ask",
        json={"question": "Who are the two current batters and who is the current bowler?"},
        headers=fan_headers,
    )
    assert res.status_code == 200
    ans = res.json()["answer"]
    assert res.json()["grounded"] is True
    assert "No active batters are currently recorded" in ans
    assert "No current bowler is recorded yet" in ans


def test_ai_innings_summary_normal_incomplete_and_empty(client, fan_token, admin_token):
    fan_headers = {"Authorization": f"Bearer {fan_token}"}
    admin_headers = {"Authorization": f"Bearer {admin_token}"}

    # 1. Normal innings 1 (seeded demo has 7 balls / 1.0 completed over, 15/0)
    res_inn1 = client.post("/api/matches/demo/ai-summary?innings=1", headers=fan_headers)
    assert res_inn1.status_code == 200
    body1 = res_inn1.json()
    assert body1["innings"] == 1
    assert body1["grounded"] is True
    assert body1["source"] == "match_data"
    assert len(body1["highlights"]) == 3
    assert "15/0" in body1["summary"]

    # 2. Empty innings 2 (zero deliveries recorded yet)
    res_empty = client.post("/api/matches/demo/ai-summary?innings=2", headers=fan_headers)
    assert res_empty.status_code == 200
    body_empty = res_empty.json()
    assert body_empty["innings"] == 2
    assert body_empty["grounded"] is True
    assert len(body_empty["highlights"]) == 3
    assert "0/0" in body_empty["summary"]
    assert "No wickets, boundaries, or extras recorded yet" in " ".join(body_empty["highlights"])

    # 3. Incomplete innings 1 (1 legal ball of over 2 delivered -> 1.1 overs)
    sim_res = client.post(
        "/api/matches/demo/simulate",
        json={"action": "custom", "runs_off_bat": 4, "commentary": "Crisp four to start over 2."},
        headers=admin_headers,
    )
    assert sim_res.status_code == 200
    res_inc = client.post("/api/matches/demo/ai-summary?innings=1", headers=fan_headers)
    assert res_inc.status_code == 200
    body_inc = res_inc.json()
    assert body_inc["innings"] == 1
    assert body_inc["grounded"] is True
    assert len(body_inc["highlights"]) == 3
    assert "19/0" in body_inc["summary"]
    assert "1.1" in body_inc["summary"]


def test_ask_the_match_leading_bowler_vs_top_scorer_and_current_bowler(client, fan_token, admin_token):
    fan_headers = {"Authorization": f"Bearer {fan_token}"}
    admin_headers = {"Authorization": f"Bearer {admin_token}"}

    # Make Josh Hazlewood take a wicket in over 2 (leading bowler), then advance
    # into over 3 with Pat Cummins bowling (current bowler, 0 wickets).
    wkt_res = client.post(
        "/api/matches/demo/simulate",
        json={"action": "custom", "runs_off_bat": 0, "is_wicket": True, "wicket_type": "caught"},
        headers=admin_headers,
    )
    assert wkt_res.status_code == 200
    assert wkt_res.json()["ball"]["bowler"] == "Josh Hazlewood"

    for _ in range(6):
        r = client.post(
            "/api/matches/demo/simulate",
            json={"action": "custom", "runs_off_bat": 1},
            headers=admin_headers,
        )
        assert r.status_code == 200
        current_bowler = r.json()["ball"]["bowler"]
    assert current_bowler == "Pat Cummins"

    # 1. Leading bowler returns bowling stats for wicket leader (Josh Hazlewood)
    lb_res = client.post(
        "/api/matches/demo/ask",
        json={"question": "Who is the leading bowler?"},
        headers=fan_headers,
    )
    assert lb_res.status_code == 200
    lb_ans = lb_res.json()["answer"]
    assert "Leading bowler is Josh Hazlewood" in lb_ans
    assert "Top scorer so far" not in lb_ans

    # 2. Top scorer still returns highest-run batter
    ts_res = client.post(
        "/api/matches/demo/ask",
        json={"question": "Who is the top scorer?"},
        headers=fan_headers,
    )
    assert ts_res.status_code == 200
    assert "Top scorer so far is" in ts_res.json()["answer"]

    # 3. Leading run scorer still returns highest-run batter
    lrs_res = client.post(
        "/api/matches/demo/ask",
        json={"question": "Who is the leading run scorer?"},
        headers=fan_headers,
    )
    assert lrs_res.status_code == 200
    assert "Top scorer so far is" in lrs_res.json()["answer"]

    # 4. Current bowler still returns the latest delivery's bowler (Pat Cummins)
    cb_res = client.post(
        "/api/matches/demo/ask",
        json={"question": "Who is the current bowler?"},
        headers=fan_headers,
    )
    assert cb_res.status_code == 200
    assert "Current bowler: Pat Cummins" in cb_res.json()["answer"]
