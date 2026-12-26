def test_lab_replay_reconstructs_exact_seq_without_mutating_live_state(client, admin_token):
    headers = {"Authorization": f"Bearer {admin_token}"}
    # Deliver 1 extra ball (seq 8)
    client.post(
        "/api/matches/demo/simulate",
        json={"action": "custom", "runs_off_bat": 6},
        headers=headers,
    )
    # Replay at seq 2 (seeded: ball 1=0, ball 2=4 -> total 4/0 in 0.2 ov)
    r2 = client.get("/api/matches/demo/lab/replay?seq=2", headers=headers)
    assert r2.status_code == 200
    b2 = r2.json()
    assert b2["is_replay"] is True
    assert b2["current_seq"] == 2
    assert b2["state"]["runs"] == 4
    assert b2["state"]["overs"] == "0.2"

    # Live match state must remain untouched (15 + 6 = 21)
    live = client.get("/api/matches/demo", headers=headers).json()
    assert live["runs"] == 21


def test_lab_what_if_simulation_read_only(client, fan_token):
    headers = {"Authorization": f"Bearer {fan_token}"}
    res = client.post(
        "/api/matches/demo/lab/what-if",
        json={
            "base_seq": 7,
            "hypothetical_runs": 18,
            "hypothetical_wickets": 2,
            "hypothetical_overs": 1.0,
        },
        headers=headers,
    )
    assert res.status_code == 200
    body = res.json()
    assert body["is_simulated"] is True
    assert body["actual"]["runs"] == 15
    assert body["actual"]["wickets"] == 0
    assert body["simulated"]["runs"] == 33
    assert body["simulated"]["wickets"] == 2
    assert body["simulated"]["overs"] == "2.0"
    assert len(body["assumptions"]) >= 3

    # Persisted match state remains 15/0
    live = client.get("/api/matches/demo", headers=headers).json()
    assert live["runs"] == 15
    assert live["wickets"] == 0

    # Historical delivery override: change seq #7 (was 1 run) -> hypothetical 'wicket'
    ovr = client.post(
        "/api/matches/demo/lab/what-if",
        json={
            "override_seq": 7,
            "override_outcome": "wicket",
        },
        headers=headers,
    )
    assert ovr.status_code == 200
    ob = ovr.json()
    assert ob["is_simulated"] is True
    assert ob["actual"]["runs"] == 15
    assert ob["actual"]["wickets"] == 0
    assert ob["simulated"]["runs"] == 14
    assert ob["simulated"]["wickets"] == 1
    assert any("Overrode historical delivery seq #7" in a for a in ob["assumptions"])

    # Persisted match state still untouched
    live_after = client.get("/api/matches/demo", headers=headers).json()
    assert live_after["runs"] == 15
    assert live_after["wickets"] == 0


def test_lab_player_battles_and_filters(client, fan_token):
    headers = {"Authorization": f"Bearer {fan_token}"}
    res = client.get("/api/matches/demo/lab/battles", headers=headers)
    assert res.status_code == 200
    body = res.json()
    assert body["historical_available"] is False
    assert len(body["battles"]) >= 2

    filtered = client.get("/api/matches/demo/lab/battles?batter=Virat%20Kohli", headers=headers)
    assert filtered.status_code == 200
    f_battles = filtered.json()["battles"]
    assert len(f_battles) == 1
    assert f_battles[0]["batter"] == "Virat Kohli"
    assert f_battles[0]["runs"] == 9
    assert f_battles[0]["balls"] == 3


def test_lab_ai_report_and_pdf_export(client, fan_token):
    headers = {"Authorization": f"Bearer {fan_token}"}
    rep = client.post("/api/matches/demo/lab/report", headers=headers)
    assert rep.status_code == 200
    body = rep.json()
    assert body["grounded"] is True
    assert body["source"] == "match_data"
    assert "15/0" in body["score_line"]
    assert len(body["turning_points"]) >= 1
    assert len(body["top_performers"]) >= 1

    pdf_res = client.post("/api/matches/demo/lab/report/pdf", headers=headers)
    assert pdf_res.status_code == 200
    assert pdf_res.headers["content-type"] == "application/pdf"
    assert pdf_res.content.startswith(b"%PDF-1.4")
    # Em-dash after player names must normalize to ASCII '-', never '?'
    assert b"Virat Kohli ?" not in pdf_res.content
    assert b"Virat Kohli - " in pdf_res.content


def test_admin_command_center_authorization_and_telemetry(client, fan_token, admin_token):
    assert client.get("/api/admin/command-center").status_code == 401
    assert (
        client.get(
            "/api/admin/command-center",
            headers={"Authorization": f"Bearer {fan_token}"},
        ).status_code
        == 403
    )

    cc = client.get(
        "/api/admin/command-center",
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert cc.status_code == 200
    data = cc.json()
    assert data["api_health"] == "ok"
    assert data["database_connected"] is True
    assert data["database_latency_ms"] >= 0.0
    assert data["redis_mode"] in ("redis_pubsub", "local_fallback", "single_instance_local")
    assert data["background_tasks_count"] >= 0
