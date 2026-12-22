import asyncio
from sqlalchemy.orm import sessionmaker


def test_advanced_cricket_intelligence_metrics(client, admin_token):
    headers = {"Authorization": f"Bearer {admin_token}"}
    # Deliver a wicket ball so turning_points & wicket_impacts populate
    res = client.post(
        "/api/matches/demo/simulate",
        json={"action": "custom", "runs_off_bat": 0, "is_wicket": True, "wicket_type": "caught"},
        headers=headers,
    )
    assert res.status_code == 200

    analytics = client.get("/api/matches/demo/analytics", headers=headers).json()
    assert analytics["shot_data_available"] is False
    assert analytics["win_probability"]["is_estimate"] is True
    assert "methodology" in analytics["win_probability"]
    assert len(analytics["win_prob_timeline"]) == 2

    mom = analytics["momentum"]
    assert mom is not None
    assert mom["trend"] in ("surging", "steady", "stalling")
    assert len(mom["series"]) == 2

    dist = analytics["run_distribution"]
    assert dist["fours"] >= 1
    assert dist["sixes"] >= 1
    assert dist["boundary_pct"] > 0

    assert len(analytics["wicket_impacts"]) == 1
    assert analytics["wicket_impacts"][0]["impact_score"] > 0
    assert len(analytics["turning_points"]) >= 1


def test_ai_tactical_and_player_comparison(client, fan_token):
    headers = {"Authorization": f"Bearer {fan_token}"}
    tac = client.post("/api/matches/demo/ai-tactical", headers=headers)
    assert tac.status_code == 200
    body = tac.json()
    assert body["grounded"] is True
    assert body["source"] == "match_data"
    assert len(body["tactical_recommendations"]) >= 1

    cmp_res = client.post(
        "/api/matches/demo/ai-compare",
        json={"player_a": "Virat Kohli", "player_b": "Rohit Sharma"},
        headers=headers,
    )
    assert cmp_res.status_code == 200
    cmp_body = cmp_res.json()
    assert cmp_body["grounded"] is True
    assert "Virat Kohli" in cmp_body["comparison"]
    assert "Rohit Sharma" in cmp_body["comparison"]


def test_concurrent_delivery_processing_produces_unique_monotonic_seqs(client, test_db_engine):
    from app.services.simulator import deliver_next_ball

    Session = sessionmaker(bind=test_db_engine)

    async def _one_delivery():
        db = Session()
        try:
            ev, _ = await deliver_next_ball(db, "demo")
            return ev.seq if ev else None
        finally:
            db.close()

    async def _run():
        return await asyncio.gather(*(_one_delivery() for _ in range(5)))

    seqs = asyncio.run(_run())
    assert all(s is not None for s in seqs)
    assert sorted(seqs) == [8, 9, 10, 11, 12]
