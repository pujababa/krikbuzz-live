def test_prediction_locking_uniqueness_and_scoring(client, fan_token, admin_token):
    fan_headers = {"Authorization": f"Bearer {fan_token}"}
    admin_headers = {"Authorization": f"Bearer {admin_token}"}

    # Over 1 is already completed in seeded demo -> locked
    locked_over1 = client.post(
        "/api/matches/demo/predictions",
        json={"over_number": 1, "bucket": "6-10"},
        headers=fan_headers,
    )
    assert locked_over1.status_code == 400

    # Over 2 has not started yet -> allowed
    ok_pred = client.post(
        "/api/matches/demo/predictions",
        json={"over_number": 2, "bucket": "6-10"},
        headers=fan_headers,
    )
    assert ok_pred.status_code == 201

    # Duplicate prediction for over 2 by same user -> 409
    dup_pred = client.post(
        "/api/matches/demo/predictions",
        json={"over_number": 2, "bucket": "11-15"},
        headers=fan_headers,
    )
    assert dup_pred.status_code == 409

    # Second fan predicts adjacent bucket "11-15" for over 2
    fan2_signup = client.post(
        "/api/auth/signup",
        json={
            "username": "fan_two",
            "email": "fan_two@example.com",
            "password": "password123",
            "role": "fan",
        },
    ).json()
    fan2_headers = {"Authorization": f"Bearer {fan2_signup['access_token']}"}
    assert (
        client.post(
            "/api/matches/demo/predictions",
            json={"over_number": 2, "bucket": "11-15"},
            headers=fan2_headers,
        ).status_code
        == 201
    )

    # Deliver 1 legal ball in over 2 -> over 2 is now started & locked for new predictions
    client.post(
        "/api/matches/demo/simulate",
        json={"action": "custom", "runs_off_bat": 4},
        headers=admin_headers,
    )
    fan3_signup = client.post(
        "/api/auth/signup",
        json={
            "username": "fan_three",
            "email": "fan_three@example.com",
            "password": "password123",
            "role": "fan",
        },
    ).json()
    locked_over2 = client.post(
        "/api/matches/demo/predictions",
        json={"over_number": 2, "bucket": "6-10"},
        headers={"Authorization": f"Bearer {fan3_signup['access_token']}"},
    )
    assert locked_over2.status_code == 400

    # Complete over 2 with 5 more balls totaling 4 + 4 + 0 + 0 + 0 + 0 = 8 runs (bucket "6-10")
    client.post(
        "/api/matches/demo/simulate",
        json={"action": "custom", "runs_off_bat": 4},
        headers=admin_headers,
    )
    for _ in range(4):
        client.post(
            "/api/matches/demo/simulate",
            json={"action": "custom", "runs_off_bat": 0},
            headers=admin_headers,
        )

    lb = client.get("/api/matches/demo/leaderboard").json()
    by_user = {row["username"]: row for row in lb}
    assert by_user["fan_test"]["total_points"] == 10
    assert by_user["fan_test"]["exact_hits"] == 1
    assert by_user["fan_two"]["total_points"] == 3
    assert by_user["fan_two"]["adjacent_hits"] == 1


def test_prediction_bucket_boundaries():
    from app.services.cricket import score_prediction

    # Exact boundaries: 0-5, 6-10, 11-15, 16+, and 11+
    assert score_prediction("0-5", 0) == 10
    assert score_prediction("0-5", 5) == 10
    assert score_prediction("0-5", 6) == 3
    assert score_prediction("0-5", 11) == 0

    assert score_prediction("6-10", 5) == 3
    assert score_prediction("6-10", 6) == 10
    assert score_prediction("6-10", 10) == 10
    assert score_prediction("6-10", 11) == 3

    assert score_prediction("11+", 11) == 10
    assert score_prediction("11+", 24) == 10
    assert score_prediction("11+", 10) == 3
    assert score_prediction("11+", 5) == 0
