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
    monkeypatch.setattr(matches_router, "_monotonic", lambda: fake_now[0])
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


def test_chat_rate_limit_concurrent_burst_rolling_window_and_cross_match(
    client, fan_token, test_db_engine, monkeypatch
):
    import asyncio
    from sqlalchemy.orm import sessionmaker
    import app.routers.matches as matches_router
    from app.models import Match, User
    from app.schemas import ChatCreate

    # Create a second match for shared cross-match per-user quota checks
    Session = sessionmaker(bind=test_db_engine)
    db = Session()
    try:
        if db.get(Match, "match-quota-2") is None:
            db.add(
                Match(
                    id="match-quota-2",
                    title="IND vs SA",
                    format="T20",
                    venue="Eden Gardens",
                    status="live",
                    team_a="India",
                    team_a_short="IND",
                    team_b="South Africa",
                    team_b_short="SA",
                    batting_team="India",
                    bowling_team="South Africa",
                    total_overs=20,
                    current_innings=1,
                )
            )
            db.commit()
    finally:
        db.close()

    fan_headers = {"Authorization": f"Bearer {fan_token}"}
    fake_now = [2000.0]
    monkeypatch.setattr(matches_router, "_monotonic", lambda: fake_now[0])
    matches_router._CHAT_RATE_WINDOW.clear()

    # 1. Rolling-window partial expiry + shared per-user quota across matches
    # 2 messages at t=2000 in "demo"
    for i in range(2):
        r = client.post("/api/matches/demo/chat", json={"message": f"d-{i}"}, headers=fan_headers)
        assert r.status_code == 201

    # 3 messages at t=2006 in "match-quota-2" -> total 5 across both matches
    fake_now[0] = 2006.0
    for i in range(3):
        r = client.post("/api/matches/match-quota-2/chat", json={"message": f"m2-{i}"}, headers=fan_headers)
        assert r.status_code == 201

    # At t=2009, 6th message in either match -> 429 with Retry-After header
    fake_now[0] = 2009.0
    limited = client.post("/api/matches/demo/chat", json={"message": "blocked-at-9"}, headers=fan_headers)
    assert limited.status_code == 429
    assert int(limited.headers["retry-after"]) == 1

    # At t=2010.1, only the 2 messages from t=2000 have expired (3 from t=2006 remain)
    fake_now[0] = 2010.1
    assert client.post("/api/matches/demo/chat", json={"message": "slot-1"}, headers=fan_headers).status_code == 201
    assert client.post("/api/matches/match-quota-2/chat", json={"message": "slot-2"}, headers=fan_headers).status_code == 201

    # Next message is still rate-limited until t=2016.0
    still_limited = client.post("/api/matches/demo/chat", json={"message": "blocked-again"}, headers=fan_headers)
    assert still_limited.status_code == 429
    assert int(still_limited.headers["retry-after"]) == 6

    # 2. 6+ concurrent requests from the same user while moderation yields asynchronously
    matches_router._CHAT_RATE_WINDOW.clear()
    fake_now[0] = 3000.0

    async def slow_moderate(message: str):
        await asyncio.sleep(0.05)
        if "abusive" in message:
            return False, "Message blocked by moderation."
        return True, "ok"

    monkeypatch.setattr(matches_router, "moderate_chat_message", slow_moderate)

    async def run_burst():
        from types import SimpleNamespace

        db_sessions = [Session() for _ in range(8)]
        try:
            orm_user = db_sessions[0].query(User).filter(User.username == "fan_test").one()
            user_ref = SimpleNamespace(id=orm_user.id, username=orm_user.username)
            tasks = [
                matches_router.post_chat_message(
                    "demo",
                    ChatCreate(message=f"burst {i}"),
                    current_user=user_ref,
                    db=db_sessions[i],
                )
                for i in range(8)
            ]
            results = await asyncio.gather(*tasks, return_exceptions=True)
            ok_count = sum(1 for r in results if not isinstance(r, Exception))
            rl_errors = [r for r in results if isinstance(r, Exception)]
            assert ok_count == 5, f"Expected 5 allowed, got {ok_count}"
            assert len(rl_errors) == 3
            for err in rl_errors:
                assert err.status_code == 429
                assert int(err.headers["Retry-After"]) >= 1
        finally:
            for s in db_sessions:
                s.close()

    asyncio.run(run_burst())

    # 3. Moderation 422 must release its reserved slot and not consume valid quota
    matches_router._CHAT_RATE_WINDOW.clear()
    fake_now[0] = 4000.0
    rej = client.post("/api/matches/demo/chat", json={"message": "abusive content"}, headers=fan_headers)
    assert rej.status_code == 422
    assert len(matches_router._CHAT_RATE_WINDOW) >= 0
    for i in range(5):
        r = client.post("/api/matches/demo/chat", json={"message": f"clean {i}"}, headers=fan_headers)
        assert r.status_code == 201
    assert client.post("/api/matches/demo/chat", json={"message": "clean 5"}, headers=fan_headers).status_code == 429
