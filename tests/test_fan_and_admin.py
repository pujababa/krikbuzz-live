def test_profile_permissions_and_badges(client, fan_token, admin_token):
    assert client.get("/api/auth/profile").status_code == 401

    fan_headers = {"Authorization": f"Bearer {fan_token}"}
    prof = client.get("/api/auth/profile", headers=fan_headers)
    assert prof.status_code == 200
    assert prof.json()["badges"] == []

    # Reject attempts to self-promote role or change is_active (extra="forbid" -> 422)
    bad_role = client.patch(
        "/api/auth/profile",
        json={"bio": "hi", "role": "admin"},
        headers=fan_headers,
    )
    assert bad_role.status_code == 422

    bad_url = client.patch(
        "/api/auth/profile",
        json={"avatar_url": "javascript:alert(1)"},
        headers=fan_headers,
    )
    assert bad_url.status_code == 422

    ok_upd = client.patch(
        "/api/auth/profile",
        json={"bio": "Die-hard cricket fan", "avatar_url": "https://example.com/a.png"},
        headers=fan_headers,
    )
    assert ok_upd.status_code == 200
    assert ok_upd.json()["bio"] == "Die-hard cricket fan"
    assert ok_upd.json()["role"] == "fan"

    # Submit a prediction and settle over 2 -> earns First Prediction & Accurate Predictor badges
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
            headers={"Authorization": f"Bearer {admin_token}"},
        )

    updated_prof = client.get("/api/auth/profile", headers=fan_headers).json()
    badge_codes = {b["code"] for b in updated_prof["badges"]}
    assert "first_prediction" in badge_codes
    assert "accurate_predictor" in badge_codes


def test_favourites_ownership_search_and_global_leaderboard(client, fan_token, admin_token):
    fan_headers = {"Authorization": f"Bearer {fan_token}"}
    admin_headers = {"Authorization": f"Bearer {admin_token}"}

    # Add favourite, duplicate -> 409
    assert client.post("/api/matches/demo/favourite", headers=fan_headers).status_code == 201
    assert client.post("/api/matches/demo/favourite", headers=fan_headers).status_code == 409
    assert len(client.get("/api/favourites", headers=fan_headers).json()) == 1

    # Another user cannot delete fan_test's favourite (ownership check)
    assert client.delete("/api/matches/demo/favourite", headers=admin_headers).status_code == 404
    assert len(client.get("/api/favourites", headers=fan_headers).json()) == 1

    assert client.delete("/api/matches/demo/favourite", headers=fan_headers).status_code == 204
    assert len(client.get("/api/favourites", headers=fan_headers).json()) == 0

    # Match search & filter
    assert len(client.get("/api/matches?q=India&status=live", headers=fan_headers).json()) == 1
    assert len(client.get("/api/matches?q=NonExistentTeam", headers=fan_headers).json()) == 0

    # Global leaderboard pagination
    client.post(
        "/api/matches/demo/predictions",
        json={"over_number": 2, "bucket": "0-5"},
        headers=fan_headers,
    )
    for _ in range(6):
        client.post(
            "/api/matches/demo/simulate",
            json={"action": "custom", "runs_off_bat": 0},
            headers=admin_headers,
        )
    glb = client.get("/api/leaderboard/global?limit=5&offset=0", headers=fan_headers)
    assert glb.status_code == 200
    assert glb.json()["total"] >= 1
    assert glb.json()["items"][0]["total_points"] == 10


def test_admin_endpoints_authorization_and_operations(client, fan_token, admin_token):
    fan_headers = {"Authorization": f"Bearer {fan_token}"}
    admin_headers = {"Authorization": f"Bearer {admin_token}"}

    # Fan is blocked (403) from all admin operations
    assert client.get("/api/admin/stats", headers=fan_headers).status_code == 403
    assert client.get("/api/admin/users", headers=fan_headers).status_code == 403
    assert (
        client.post(
            "/api/matches",
            json={
                "id": "m2",
                "title": "ENG vs SA",
                "venue": "Lords",
                "team_a": "England",
                "team_a_short": "ENG",
                "team_b": "South Africa",
                "team_b_short": "SA",
                "batting_team": "England",
                "bowling_team": "South Africa",
            },
            headers=fan_headers,
        ).status_code
        == 403
    )

    # Admin creates and updates a match
    cm = client.post(
        "/api/matches",
        json={
            "id": "eng-sa-1",
            "title": "England vs South Africa",
            "venue": "Lords",
            "team_a": "England",
            "team_a_short": "ENG",
            "team_b": "South Africa",
            "team_b_short": "SA",
            "batting_team": "England",
            "bowling_team": "South Africa",
            "total_overs": 20,
            "status": "upcoming",
        },
        headers=admin_headers,
    )
    assert cm.status_code == 201
    um = client.patch(
        "/api/matches/eng-sa-1",
        json={"status": "live"},
        headers=admin_headers,
    )
    assert um.status_code == 200
    assert um.json()["status"] == "live"

    # Admin cannot deactivate the last active admin
    users = client.get("/api/admin/users", headers=admin_headers).json()
    admin_user = next(u for u in users if u["username"] == "admin")
    fan_user = next(u for u in users if u["username"] == "fan_test")

    last_admin_block = client.patch(
        f"/api/admin/users/{admin_user['id']}",
        json={"is_active": False},
        headers=admin_headers,
    )
    assert last_admin_block.status_code == 400

    # Admin can deactivate fan_test, blocking their login
    deact = client.patch(
        f"/api/admin/users/{fan_user['id']}",
        json={"is_active": False},
        headers=admin_headers,
    )
    assert deact.status_code == 200
    assert deact.json()["is_active"] is False

    blocked_login = client.post(
        "/api/auth/login",
        json={"username": "fan_test", "password": "password123"},
    )
    assert blocked_login.status_code == 403

    # Reactivate fan_test, post a chat message, then admin deletes it
    client.patch(
        f"/api/admin/users/{fan_user['id']}",
        json={"is_active": True},
        headers=admin_headers,
    )
    msg = client.post(
        "/api/matches/demo/chat",
        json={"message": "Hello everyone!"},
        headers=fan_headers,
    )
    assert msg.status_code == 201
    msg_id = msg.json()["id"]

    del_res = client.delete(f"/api/admin/chat/{msg_id}", headers=admin_headers)
    assert del_res.status_code == 200

    stats = client.get("/api/admin/stats", headers=admin_headers)
    assert stats.status_code == 200
    assert stats.json()["total_matches"] >= 2
    assert stats.json()["moderation_actions_count"] >= 1
    assert client.get("/admin").status_code == 200
