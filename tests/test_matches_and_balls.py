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


def test_byes_legbyes_wickets_run_rate_and_empty_since(client, admin_token):
    headers = {"Authorization": f"Bearer {admin_token}"}

    # Initial seeded state: 15/0 in 1.0 ov (6 legal balls, extras=1, seq=7, RR=15.0)
    init = client.get("/api/matches/demo", headers=headers).json()
    assert init["runs"] == 15
    assert init["wickets"] == 0
    assert init["legal_balls"] == 6
    assert init["overs"] == "1.0"
    assert init["extras_total"] == 1
    assert init["run_rate"] == 15.0

    # 1. Legbye (+2 extras, legal ball -> 17/0 in 1.1 ov, extras=3, RR=17/(7/6)=14.57)
    lb_res = client.post(
        "/api/matches/demo/simulate",
        json={"action": "custom", "runs_off_bat": 0, "extra_type": "legbye", "extras": 2},
        headers=headers,
    )
    assert lb_res.status_code == 200
    assert lb_res.json()["ball"]["is_legal"] is True
    assert lb_res.json()["ball"]["seq"] == 8

    after_lb = client.get("/api/matches/demo", headers=headers).json()
    assert after_lb["runs"] == 17
    assert after_lb["extras_total"] == 3
    assert after_lb["legal_balls"] == 7
    assert after_lb["overs"] == "1.1"
    assert after_lb["run_rate"] == round(17 / (7 / 6), 2)
    # Bowler in over 2 (Josh Hazlewood) should NOT be charged for legbyes
    jh = next(bw for bw in after_lb["bowlers"] if bw["name"] == "Josh Hazlewood")
    assert jh["runs"] == 0
    assert jh["overs"] == "0.1"

    # 2. Run out with 1 run completed -> 18/1 in 1.2 ov, bowler wickets remains 0
    ro_res = client.post(
        "/api/matches/demo/simulate",
        json={"action": "custom", "runs_off_bat": 1, "is_wicket": True, "wicket_type": "run out"},
        headers=headers,
    )
    assert ro_res.status_code == 200
    assert ro_res.json()["ball"]["seq"] == 9

    after_ro = client.get("/api/matches/demo", headers=headers).json()
    assert after_ro["runs"] == 18
    assert after_ro["wickets"] == 1
    assert after_ro["legal_balls"] == 8
    assert after_ro["overs"] == "1.2"
    assert after_ro["run_rate"] == round(18 / (8 / 6), 2)
    jh_after = next(bw for bw in after_ro["bowlers"] if bw["name"] == "Josh Hazlewood")
    assert jh_after["wickets"] == 0
    assert jh_after["runs"] == 1

    # 3. Bowled wicket -> 18/2 in 1.3 ov, bowler wickets becomes 1
    wkt_res = client.post(
        "/api/matches/demo/simulate",
        json={"action": "custom", "runs_off_bat": 0, "is_wicket": True, "wicket_type": "bowled"},
        headers=headers,
    )
    assert wkt_res.status_code == 200
    assert wkt_res.json()["ball"]["seq"] == 10

    after_wkt = client.get("/api/matches/demo", headers=headers).json()
    assert after_wkt["runs"] == 18
    assert after_wkt["wickets"] == 2
    assert after_wkt["legal_balls"] == 9
    assert after_wkt["overs"] == "1.3"
    assert after_wkt["run_rate"] == round(18 / 1.5, 2)
    jh_wkt = next(bw for bw in after_wkt["bowlers"] if bw["name"] == "Josh Hazlewood")
    assert jh_wkt["wickets"] == 1

    # 4. Replay since=7 returns [8, 9, 10] in order; since=10 returns empty {"balls": []}
    replay = client.get("/api/matches/demo/balls?since=7", headers=headers).json()
    assert [b["seq"] for b in replay["balls"]] == [8, 9, 10]
    empty = client.get("/api/matches/demo/balls?since=10", headers=headers).json()
    assert empty == {"balls": []}
