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
