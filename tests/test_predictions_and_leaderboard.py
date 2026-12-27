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
        json={"over_number": 2, "bucket": "11+"},
        headers=fan_headers,
    )
    assert dup_pred.status_code == 409

    # Legacy buckets ("11-15", "16+") must be rejected with HTTP 422
    for legacy_bucket in ("11-15", "16+"):
        bad_bucket = client.post(
            "/api/matches/demo/predictions",
            json={"over_number": 3, "bucket": legacy_bucket},
            headers=fan_headers,
        )
        assert bad_bucket.status_code == 422

    # Second fan predicts adjacent bucket "11+" for over 2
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
            json={"over_number": 2, "bucket": "11+"},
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

    # Exact boundaries: 0-5, 6-10, and 11+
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


def test_predictions_same_over_across_different_innings(client, fan_token, admin_token):
    fan_headers = {"Authorization": f"Bearer {fan_token}"}
    admin_headers = {"Authorization": f"Bearer {admin_token}"}

    # Predict innings 1, over 2
    p1 = client.post(
        "/api/matches/demo/predictions",
        json={"innings": 1, "over_number": 2, "bucket": "6-10"},
        headers=fan_headers,
    )
    assert p1.status_code == 201
    assert p1.json()["innings"] == 1

    # Same user can also predict innings 2, over 2 without conflicting
    p2 = client.post(
        "/api/matches/demo/predictions",
        json={"innings": 2, "over_number": 2, "bucket": "11+"},
        headers=fan_headers,
    )
    assert p2.status_code == 201
    assert p2.json()["innings"] == 2

    # Duplicate innings 2, over 2 still blocked with 409
    dup = client.post(
        "/api/matches/demo/predictions",
        json={"innings": 2, "over_number": 2, "bucket": "0-5"},
        headers=fan_headers,
    )
    assert dup.status_code == 409

    # Move match to innings 2; innings 1 predictions become locked
    client.patch("/api/matches/demo", json={"current_innings": 2}, headers=admin_headers)
    locked_inn1 = client.post(
        "/api/matches/demo/predictions",
        json={"innings": 1, "over_number": 3, "bucket": "0-5"},
        headers=fan_headers,
    )
    assert locked_inn1.status_code == 400

    # Complete over 1 of innings 2 (6 balls -> 12 runs, bucket 11+) and verify innings 2 settlement
    # First predict innings 2, over 1 as 11+ (before any innings 2 balls are bowled)
    p_inn2_o1 = client.post(
        "/api/matches/demo/predictions",
        json={"innings": 2, "over_number": 1, "bucket": "11+"},
        headers=fan_headers,
    )
    assert p_inn2_o1.status_code == 201

    for _ in range(6):
        client.post(
            "/api/matches/demo/simulate",
            json={"action": "custom", "runs_off_bat": 2},
            headers=admin_headers,
        )

    preds = client.get("/api/matches/demo/predictions", headers=fan_headers).json()
    by_inn_over = {(p["innings"], p["over_number"]): p for p in preds}
    assert by_inn_over[(2, 1)]["points_awarded"] == 10
    assert by_inn_over[(2, 1)]["actual_runs"] == 12
    # Innings 1 over 2 prediction remains untouched/unsettled
    assert by_inn_over[(1, 2)]["points_awarded"] is None


def test_prediction_locks_on_wide_start_and_zero_point_leaderboard(client, fan_token, admin_token):
    fan_headers = {"Authorization": f"Bearer {fan_token}"}
    admin_headers = {"Authorization": f"Bearer {admin_token}"}

    # Fan predicts 0-5 for over 2
    assert (
        client.post(
            "/api/matches/demo/predictions",
            json={"over_number": 2, "bucket": "0-5"},
            headers=fan_headers,
        ).status_code
        == 201
    )

    # Bowling a wide as first delivery of over 2 keeps legal_balls=6 but MUST lock over 2
    wide_res = client.post(
        "/api/matches/demo/simulate",
        json={"action": "custom", "runs_off_bat": 0, "extra_type": "wide", "extras": 1},
        headers=admin_headers,
    )
    assert wide_res.status_code == 200

    fan2 = client.post(
        "/api/auth/signup",
        json={"username": "late_fan", "email": "late@example.com", "password": "password123"},
    ).json()
    late_res = client.post(
        "/api/matches/demo/predictions",
        json={"over_number": 2, "bucket": "11+"},
        headers={"Authorization": f"Bearer {fan2['access_token']}"},
    )
    assert late_res.status_code == 400

    # Complete over 2 with 6 boundaries (1 + 24 = 25 runs, bucket 11+) -> 0-5 scores 0 pts
    for _ in range(6):
        client.post(
            "/api/matches/demo/simulate",
            json={"action": "custom", "runs_off_bat": 4},
            headers=admin_headers,
        )

    lb = client.get("/api/matches/demo/leaderboard", headers=fan_headers).json()
    assert lb[0]["username"] == "fan_test"
    assert lb[0]["total_points"] == 0
    assert lb[0]["exact_hits"] == 0
    assert lb[0]["adjacent_hits"] == 0


def test_completed_match_prediction_rejected(client, fan_token, admin_token):
    fan_headers = {"Authorization": f"Bearer {fan_token}"}
    admin_headers = {"Authorization": f"Bearer {admin_token}"}

    # Mark match completed even though future overs remain unbowled
    patch_res = client.patch("/api/matches/demo", json={"status": "completed"}, headers=admin_headers)
    assert patch_res.status_code == 200

    res = client.post(
        "/api/matches/demo/predictions",
        json={"over_number": 5, "bucket": "6-10"},
        headers=fan_headers,
    )
    assert res.status_code == 400
    assert "completed" in res.json()["detail"].lower()


def test_prediction_history_ordered_by_innings_then_over_desc(client, fan_token):
    fan_headers = {"Authorization": f"Bearer {fan_token}"}

    # Submit out-of-order predictions across innings 1 and 2
    assert client.post("/api/matches/demo/predictions", json={"innings": 1, "over_number": 2, "bucket": "0-5"}, headers=fan_headers).status_code == 201
    assert client.post("/api/matches/demo/predictions", json={"innings": 2, "over_number": 2, "bucket": "6-10"}, headers=fan_headers).status_code == 201
    assert client.post("/api/matches/demo/predictions", json={"innings": 1, "over_number": 5, "bucket": "11+"}, headers=fan_headers).status_code == 201
    assert client.post("/api/matches/demo/predictions", json={"innings": 2, "over_number": 4, "bucket": "6-10"}, headers=fan_headers).status_code == 201

    preds = client.get("/api/matches/demo/predictions", headers=fan_headers).json()
    assert [(p["innings"], p["over_number"]) for p in preds] == [
        (2, 4),
        (2, 2),
        (1, 5),
        (1, 2),
    ]


def test_prediction_endpoints_require_authentication(client):
    post_res = client.post(
        "/api/matches/demo/predictions",
        json={"over_number": 2, "bucket": "6-10"},
    )
    assert post_res.status_code == 401

    get_res = client.get("/api/matches/demo/predictions")
    assert get_res.status_code == 401


def test_per_match_leaderboard_excludes_inactive_users(client, fan_token, admin_token):
    fan_headers = {"Authorization": f"Bearer {fan_token}"}
    admin_headers = {"Authorization": f"Bearer {admin_token}"}

    fan2 = client.post(
        "/api/auth/signup",
        json={
            "username": "inactive_fan",
            "email": "inactive_fan@example.com",
            "password": "password123",
            "role": "fan",
        },
    ).json()
    fan2_headers = {"Authorization": f"Bearer {fan2['access_token']}"}
    fan2_id = fan2["user"]["id"]

    # Both fans submit predictions for over 2 and settle it (6 dot balls -> 0-5)
    assert (
        client.post(
            "/api/matches/demo/predictions",
            json={"over_number": 2, "bucket": "0-5"},
            headers=fan_headers,
        ).status_code
        == 201
    )
    assert (
        client.post(
            "/api/matches/demo/predictions",
            json={"over_number": 2, "bucket": "0-5"},
            headers=fan2_headers,
        ).status_code
        == 201
    )
    for _ in range(6):
        client.post(
            "/api/matches/demo/simulate",
            json={"action": "custom", "runs_off_bat": 0},
            headers=admin_headers,
        )

    # Both appear initially on per-match leaderboard
    lb_before = client.get("/api/matches/demo/leaderboard", headers=fan_headers).json()
    assert {row["username"] for row in lb_before} == {"fan_test", "inactive_fan"}

    # Deactivate fan2 as admin
    deact = client.patch(
        f"/api/admin/users/{fan2_id}",
        json={"is_active": False},
        headers=admin_headers,
    )
    assert deact.status_code == 200

    # Per-match leaderboard now excludes inactive_fan, matching global leaderboard
    lb_after = client.get("/api/matches/demo/leaderboard", headers=fan_headers).json()
    assert [row["username"] for row in lb_after] == ["fan_test"]
    assert lb_after[0]["rank"] == 1

    global_lb = client.get("/api/leaderboard/global", headers=fan_headers).json()
    assert [row["username"] for row in global_lb["items"]] == ["fan_test"]


def test_global_leaderboard_aggregates_across_multiple_matches(client, fan_token, admin_token):
    fan_headers = {"Authorization": f"Bearer {fan_token}"}
    admin_headers = {"Authorization": f"Bearer {admin_token}"}

    # Exact hit in demo match over 2 (6 dot balls = 0 runs -> "0-5" = 10 pts)
    assert (
        client.post(
            "/api/matches/demo/predictions",
            json={"over_number": 2, "bucket": "0-5"},
            headers=fan_headers,
        ).status_code
        == 201
    )
    for _ in range(6):
        client.post(
            "/api/matches/demo/simulate",
            json={"action": "custom", "runs_off_bat": 0},
            headers=admin_headers,
        )

    # Create a second match
    cm = client.post(
        "/api/matches",
        json={
            "id": "match-two",
            "title": "Australia vs England",
            "venue": "MCG",
            "team_a": "Australia",
            "team_a_short": "AUS",
            "team_b": "England",
            "team_b_short": "ENG",
            "batting_team": "Australia",
            "bowling_team": "England",
            "total_overs": 20,
            "status": "live",
        },
        headers=admin_headers,
    )
    assert cm.status_code == 201

    # Adjacent hit in match-two over 1 (6 singles = 6 runs -> predicted "0-5" = 3 pts)
    assert (
        client.post(
            "/api/matches/match-two/predictions",
            json={"over_number": 1, "bucket": "0-5"},
            headers=fan_headers,
        ).status_code
        == 201
    )
    for _ in range(6):
        client.post(
            "/api/matches/match-two/simulate",
            json={"action": "custom", "runs_off_bat": 1},
            headers=admin_headers,
        )

    # Per-match leaderboards remain isolated
    demo_lb = client.get("/api/matches/demo/leaderboard", headers=fan_headers).json()
    m2_lb = client.get("/api/matches/match-two/leaderboard", headers=fan_headers).json()
    assert demo_lb[0]["total_points"] == 10
    assert m2_lb[0]["total_points"] == 3

    # Global leaderboard sums across both matches
    global_lb = client.get("/api/leaderboard/global", headers=fan_headers).json()
    row = next(r for r in global_lb["items"] if r["username"] == "fan_test")
    assert row["total_points"] == 13
    assert row["predictions_count"] == 2
    assert row["exact_hits"] == 1
    assert row["adjacent_hits"] == 1
