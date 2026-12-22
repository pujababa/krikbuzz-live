def test_matches_and_balls_since(client, fan_token):
    headers = {"Authorization": f"Bearer {fan_token}"}
    matches = client.get("/api/matches", headers=headers)
    assert matches.status_code == 200
    data = matches.json()
    assert any(m["id"] == "demo" for m in data)

    all_balls_payload = client.get("/api/matches/demo/balls?since=0", headers=headers).json()
    assert isinstance(all_balls_payload, dict) and "balls" in all_balls_payload
    all_balls = all_balls_payload["balls"]
    assert len(all_balls) == 7
    assert [b["seq"] for b in all_balls] == [1, 2, 3, 4, 5, 6, 7]
    assert all(b["type"] == "ball" for b in all_balls)

    missed = client.get("/api/matches/demo/balls?since=4", headers=headers).json()["balls"]
    assert [b["seq"] for b in missed] == [5, 6, 7]


def test_wide_and_noball_do_not_increment_legal_balls(client, admin_token):
    headers = {"Authorization": f"Bearer {admin_token}"}
    before = client.get("/api/matches/demo", headers=headers).json()
    assert before["overs"] == "1.0"
    assert before["legal_balls"] == 6
    runs_before = before["runs"]

    # Bowl a wide (+1 extra)
    wide_res = client.post(
        "/api/matches/demo/simulate",
        json={"action": "custom", "runs_off_bat": 0, "extra_type": "wide", "extras": 1},
        headers=headers,
    )
    assert wide_res.status_code == 200
    wide_ball = wide_res.json()["ball"]
    assert wide_ball["is_legal"] is False
    assert wide_ball["seq"] == 8

    after_wide = client.get("/api/matches/demo", headers=headers).json()
    assert after_wide["legal_balls"] == 6
    assert after_wide["overs"] == "1.0"
    assert after_wide["runs"] == runs_before + 1

    # Bowl a no-ball with 4 off the bat (+1 extra + 4 bat = 5)
    nb_res = client.post(
        "/api/matches/demo/simulate",
        json={"action": "custom", "runs_off_bat": 4, "extra_type": "noball", "extras": 1},
        headers=headers,
    )
    assert nb_res.status_code == 200
    assert nb_res.json()["ball"]["is_legal"] is False
    assert nb_res.json()["ball"]["seq"] == 9

    after_nb = client.get("/api/matches/demo", headers=headers).json()
    assert after_nb["legal_balls"] == 6
    assert after_nb["overs"] == "1.0"
    assert after_nb["runs"] == runs_before + 6

    # Bowl a legal dot ball -> overs becomes 1.1
    legal_res = client.post(
        "/api/matches/demo/simulate",
        json={"action": "custom", "runs_off_bat": 0},
        headers=headers,
    )
    assert legal_res.status_code == 200
    after_legal = client.get("/api/matches/demo", headers=headers).json()
    assert after_legal["legal_balls"] == 7
    assert after_legal["overs"] == "1.1"


def test_match_cycle_rollover_preserves_monotonic_seq(client, admin_token, test_db_engine):
    from sqlalchemy.orm import sessionmaker
    from app.services.simulator import rollover_match_cycle

    Session = sessionmaker(bind=test_db_engine)
    db = Session()
    try:
        rollover_match_cycle(db, "demo")
    finally:
        db.close()

    # After rollover, next ball seq must continue monotonically (> 7)
    res = client.post(
        "/api/matches/demo/simulate",
        json={"action": "custom", "runs_off_bat": 4},
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert res.status_code == 200
    assert res.json()["ball"]["seq"] == 8
