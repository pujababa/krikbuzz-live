def test_chat_moderation_and_rate_limit(client, fan_token):
    headers = {"Authorization": f"Bearer {fan_token}"}

    # Abusive message -> 422
    abusive = client.post(
        "/api/matches/demo/chat",
        json={"message": "You are such an idiot!"},
        headers=headers,
    )
    assert abusive.status_code == 422

    # 5 valid messages succeed, 6th within 10s -> 429
    for i in range(5):
        res = client.post(
            "/api/matches/demo/chat",
            json={"message": f"Go India! Message {i + 1}"},
            headers=headers,
        )
        assert res.status_code == 201

    rate_limited = client.post(
        "/api/matches/demo/chat",
        json={"message": "6th message too fast"},
        headers=headers,
    )
    assert rate_limited.status_code == 429


def test_ask_the_match_grounded(client, fan_token):
    res = client.post(
        "/api/matches/demo/ask",
        json={"question": "What is the current score?"},
        headers={"Authorization": f"Bearer {fan_token}"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["grounded"] is True
    # Seeded demo has 15/0 in 1.0 overs
    assert "15/0" in body["answer"]
    assert "1.0" in body["answer"]


def test_chat_auth_persistence_realtime_isolation_and_window_reset(
    client, fan_token, admin_token, test_db_engine, monkeypatch
):
    from sqlalchemy.orm import sessionmaker
    from app.models import Match
    import app.routers.matches as matches_router

    # 1. Unauthenticated GET & POST chat -> 401
    assert client.get("/api/matches/demo/chat").status_code == 401
    assert client.post("/api/matches/demo/chat", json={"message": "hello"}).status_code == 401

    # Create a second match for isolation verification
    Session = sessionmaker(bind=test_db_engine)
    db = Session()
    try:
        db.add(
            Match(
                id="other-match",
                title="ENG vs NZ",
                format="T20",
                venue="Lord's",
                status="live",
                team_a="England",
                team_a_short="ENG",
                team_b="New Zealand",
                team_b_short="NZ",
                batting_team="England",
                bowling_team="New Zealand",
                total_overs=20,
                current_innings=1,
            )
        )
        db.commit()
    finally:
        db.close()

    fan_headers = {"Authorization": f"Bearer {fan_token}"}
    admin_headers = {"Authorization": f"Bearer {admin_token}"}

    # 2. Realtime WS delivery to same match & isolation from other-match
    with client.websocket_connect(f"/ws?matchId=demo&since=7&token={fan_token}") as ws_demo:
        with client.websocket_connect(f"/ws?matchId=other-match&since=0&token={admin_token}") as ws_other:
            res = client.post(
                "/api/matches/demo/chat",
                json={"message": "What a shot!"},
                headers=fan_headers,
            )
            assert res.status_code == 201
            evt = ws_demo.receive_json()
            assert evt["type"] == "chat"
            assert evt["message"]["message"] == "What a shot!"
            assert evt["message"]["match_id"] == "demo"

            # Verify other-match did NOT receive demo's chat (send ping -> first msg is pong)
            ws_other.send_text("ping")
            other_evt = ws_other.receive_json()
            assert other_evt["type"] == "pong"

    # 3. DB persistence & match isolation on GET
    demo_msgs = client.get("/api/matches/demo/chat", headers=fan_headers).json()
    assert any(m["message"] == "What a shot!" for m in demo_msgs)
    other_msgs = client.get("/api/matches/other-match/chat", headers=fan_headers).json()
    assert other_msgs == []

    # 4. Rate limit is per-user and resets after 10 seconds
    fake_now = [1000.0]
    monkeypatch.setattr(matches_router.time, "monotonic", lambda: fake_now[0])
    matches_router._CHAT_RATE_WINDOW.clear()

    for i in range(5):
        assert (
            client.post("/api/matches/demo/chat", json={"message": f"msg {i}"}, headers=fan_headers).status_code
            == 201
        )
    assert client.post("/api/matches/demo/chat", json={"message": "6th"}, headers=fan_headers).status_code == 429

    # Different user is NOT blocked by fan_token's rate limit
    assert (
        client.post("/api/matches/demo/chat", json={"message": "admin msg"}, headers=admin_headers).status_code
        == 201
    )

    # Advance clock past 10 seconds -> fan_token can post again
    fake_now[0] += 10.1
    assert (
        client.post("/api/matches/demo/chat", json={"message": "after 10s"}, headers=fan_headers).status_code
        == 201
    )
