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
