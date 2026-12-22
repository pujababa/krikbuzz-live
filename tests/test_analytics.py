from sqlalchemy import select
from app.models import Ball, Match


def test_analytics_from_persisted_balls_and_wickets(client, admin_token):
    headers = {"Authorization": f"Bearer {admin_token}"}
    res = client.get("/api/matches/demo/analytics", headers=headers)
    assert res.status_code == 200
    data = res.json()

    assert data["match_id"] == "demo"
    assert data["available_innings"] == [1]
    assert data["selected_innings"] == 1
    assert len(data["over_progression"]) == 1
    over1 = data["over_progression"][0]
    assert over1["over_number"] == 1
    assert over1["runs"] == 15
    assert over1["cumulative_runs"] == 15
    assert over1["crr"] == 15.0

    assert len(data["partnerships"]) == 1
    assert data["partnerships"][0]["runs"] == 15
    assert data["partnerships"][0]["active"] is True
    assert data["fall_of_wickets"] == []

    wp = data["win_probability"]
    assert round(wp["batting_win_pct"] + wp["bowling_win_pct"], 1) == 100.0

    # Deliver a wicket ball in over 2
    sim = client.post(
        "/api/matches/demo/simulate",
        json={
            "action": "custom",
            "runs_off_bat": 0,
            "is_wicket": True,
            "wicket_type": "bowled",
            "commentary": "Clean bowled!",
        },
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert sim.status_code == 200

    after = client.get("/api/matches/demo/analytics", headers=headers).json()
    assert len(after["over_progression"]) == 2
    assert len(after["fall_of_wickets"]) == 1
    fow = after["fall_of_wickets"][0]
    assert fow["wicket_number"] == 1
    assert fow["score"] == "15/1"
    assert "bowled" in fow["dismissal"]
    assert after["partnerships"][0]["active"] is False


def test_analytics_multi_innings_and_rrr(client, fan_token, test_db_engine):
    from sqlalchemy.orm import sessionmaker

    Session = sessionmaker(bind=test_db_engine)
    db = Session()
    try:
        match = db.get(Match, "demo")
        match.current_innings = 2
        match.target = 16
        match.batting_team = "Australia"
        match.bowling_team = "India"
        max_seq = max(b.seq for b in db.scalars(select(Ball).where(Ball.match_id == "demo")))
        db.add(
            Ball(
                match_id="demo",
                seq=max_seq + 1,
                innings=2,
                over_number=1,
                ball_in_over=1,
                over_display="0.1",
                striker="Travis Head",
                non_striker="Mitchell Marsh",
                bowler="Jasprit Bumrah",
                runs_off_bat=4,
                extras=0,
                is_legal=True,
                is_wicket=False,
                commentary="FOUR to start the chase!",
            )
        )
        db.commit()
    finally:
        db.close()

    headers = {"Authorization": f"Bearer {fan_token}"}
    inn2 = client.get("/api/matches/demo/analytics?innings=2", headers=headers).json()
    assert inn2["available_innings"] == [1, 2]
    assert inn2["selected_innings"] == 2
    assert inn2["innings_scorecard"]["runs"] == 4
    assert inn2["over_progression"][0]["rrr"] is not None
    assert "Chasing 16" in inn2["win_probability"]["basis"]

    inn1 = client.get("/api/matches/demo/analytics?innings=1", headers=headers).json()
    assert inn1["selected_innings"] == 1
    assert inn1["innings_scorecard"]["runs"] == 15
