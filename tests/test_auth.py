def test_health(client):
    resp = client.get("/api/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"


def test_signup_login_and_duplicate(client):
    signup = client.post(
        "/api/auth/signup",
        json={
            "username": "virat_fan",
            "email": "virat@example.com",
            "password": "secret123",
            "role": "fan",
        },
    )
    assert signup.status_code == 201
    body = signup.json()
    assert body["user"]["username"] == "virat_fan"
    assert body["user"]["role"] == "fan"
    assert body["access_token"]

    dup_user = client.post(
        "/api/auth/signup",
        json={
            "username": "virat_fan",
            "email": "other@example.com",
            "password": "secret123",
        },
    )
    assert dup_user.status_code == 409

    dup_email = client.post(
        "/api/auth/signup",
        json={
            "username": "another_fan",
            "email": "virat@example.com",
            "password": "secret123",
        },
    )
    assert dup_email.status_code == 409

    bad_email = client.post(
        "/api/auth/signup",
        json={
            "username": "good_user",
            "email": "not-an-email",
            "password": "secret123",
        },
    )
    assert bad_email.status_code == 422

    admin_signup_blocked = client.post(
        "/api/auth/signup",
        json={
            "username": "sneaky_admin",
            "email": "sneaky@example.com",
            "password": "secret123",
            "role": "admin",
        },
    )
    assert admin_signup_blocked.status_code == 422

    login = client.post(
        "/api/auth/login",
        json={"username": "virat_fan", "password": "secret123"},
    )
    assert login.status_code == 200
    assert login.json()["access_token"]

    bad_login = client.post(
        "/api/auth/login",
        json={"username": "virat_fan", "password": "wrong"},
    )
    assert bad_login.status_code == 401


def test_admin_simulate_authorization(client, fan_token, admin_token):
    unauth = client.post("/api/matches/demo/simulate", json={"action": "step"})
    assert unauth.status_code == 401

    fan_res = client.post(
        "/api/matches/demo/simulate",
        json={"action": "step"},
        headers={"Authorization": f"Bearer {fan_token}"},
    )
    assert fan_res.status_code == 403

    admin_res = client.post(
        "/api/matches/demo/simulate",
        json={"action": "step"},
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert admin_res.status_code == 200
    assert admin_res.json()["status"] == "ball_delivered"


def test_login_page_and_assets(client):
    page = client.get("/login")
    assert page.status_code == 200
    assert "Every Ball. Every Moment. Every Insight." in page.text
    assert "Welcome Back" in page.text
    assert "toggle-pw" in page.text
    assert "pw-strength-fill" in page.text

    assert client.get("/static/login.css").status_code == 200
    assert client.get("/static/login.js").status_code == 200


def test_signup_username_rules_match_frontend_and_backend(client):
    # Valid usernames: letters, numbers, underscores, dots, hyphens (3-50 chars)
    for idx, uname in enumerate(("puja_nayak", "puja.27")):
        res = client.post(
            "/api/auth/signup",
            json={
                "username": uname,
                "email": f"user{idx}@example.com",
                "password": "password123",
                "role": "fan",
            },
        )
        assert res.status_code == 201, res.text
        assert res.json()["user"]["username"] == uname

    # Invalid username with space -> 422
    bad = client.post(
        "/api/auth/signup",
        json={
            "username": "Puja Rani",
            "email": "pujarani@example.com",
            "password": "password123",
            "role": "fan",
        },
    )
    assert bad.status_code == 422

    # Frontend login.js uses the exact same regex and clears #signup-username-error
    js_text = client.get("/static/login.js").text
    assert "/^[a-zA-Z0-9_.-]{3,50}$/" in js_text
    assert "signup-username-error" in js_text


def test_server_side_auth_redirects_and_logout(client, fan_token, admin_token):
    # 1. Unauthenticated / and /admin redirect to /login
    root_unauth = client.get("/", follow_redirects=False)
    assert root_unauth.status_code == 302
    assert root_unauth.headers["location"] == "/login"

    admin_unauth = client.get("/admin", follow_redirects=False)
    assert admin_unauth.status_code == 302
    assert admin_unauth.headers["location"] == "/login"

    # 2. Fan login sets kb_session cookie; / redirects to 200 dashboard, /login redirects to /, /admin redirects to /
    login_res = client.post(
        "/api/auth/login",
        json={"username": "fan_test", "password": "password123"},
    )
    assert login_res.status_code == 200
    assert "kb_session" in login_res.cookies

    assert client.get("/", follow_redirects=False).status_code == 200
    login_when_authed = client.get("/login", follow_redirects=False)
    assert login_when_authed.status_code == 302
    assert login_when_authed.headers["location"] == "/"

    admin_as_fan = client.get("/admin", follow_redirects=False)
    assert admin_as_fan.status_code == 302
    assert admin_as_fan.headers["location"] == "/"

    # 3. Logout clears kb_session cookie and / redirects to /login again
    logout_res = client.post("/api/auth/logout")
    assert logout_res.status_code == 200
    assert client.get("/", follow_redirects=False).status_code == 302

    # 4. Admin login grants access to /admin
    client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
    assert client.get("/admin", follow_redirects=False).status_code == 200


def test_unauthorized_fan_apis_and_websocket_rejected(client):
    import pytest

    protected_gets = [
        "/api/matches",
        "/api/matches/demo",
        "/api/matches/demo/balls?since=0",
        "/api/matches/demo/analytics",
        "/api/matches/demo/leaderboard",
        "/api/matches/demo/chat",
        "/api/leaderboard/global",
        "/api/matches/demo/lab/replay",
        "/api/matches/demo/lab/battles",
        "/api/players/Virat%20Kohli/intelligence",
    ]
    for path in protected_gets:
        assert client.get(path).status_code == 401, path

    assert client.post("/api/matches/demo/ask", json={"question": "Score?"}).status_code == 401
    assert client.post("/api/matches/demo/ai-summary").status_code == 401
    assert client.post("/api/matches/demo/lab/report").status_code == 401

    with pytest.raises(Exception):
        with client.websocket_connect("/ws?matchId=demo&since=0"):
            pass
