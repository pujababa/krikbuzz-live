def test_pwa_manifest_and_icons(client):
    manifest_res = client.get("/manifest.webmanifest")
    assert manifest_res.status_code == 200
    assert "application/manifest+json" in manifest_res.headers.get("content-type", "")
    manifest = manifest_res.json()
    assert manifest["name"]
    assert manifest["short_name"]
    assert manifest["start_url"] == "/"
    assert manifest["display"] == "standalone"
    assert manifest["theme_color"] == "#10b981"
    assert manifest["background_color"] == "#090e1a"
    assert len(manifest["icons"]) >= 2

    for icon in manifest["icons"]:
        icon_res = client.get(icon["src"])
        assert icon_res.status_code == 200
        assert icon_res.content.startswith(b"\x89PNG\r\n\x1a\n")


def test_service_worker_and_security_exclusions(client):
    sw_res = client.get("/sw.js")
    assert sw_res.status_code == 200
    assert sw_res.headers.get("service-worker-allowed") == "/"
    sw_text = sw_res.text
    assert "CACHE_VERSION" in sw_text
    assert "/api/auth/" in sw_text
    assert "/api/admin/" in sw_text
    assert "Authorization" in sw_text


def test_offline_db_and_html_shell(client, fan_token):
    db_res = client.get("/static/offline-db.js")
    assert db_res.status_code == 200
    assert "KrikbuzzOfflineDB" in db_res.text
    assert "indexedDB" in db_res.text

    # Unauthenticated GET / redirects to /login
    unauth_res = client.get("/", follow_redirects=False)
    assert unauth_res.status_code == 302
    assert unauth_res.headers["location"] == "/login"

    index_res = client.get("/", headers={"Authorization": f"Bearer {fan_token}"})
    assert index_res.status_code == 200
    html = index_res.text
    assert "/manifest.webmanifest" in html
    assert "/static/offline-db.js" in html
    assert 'id="net-status"' in html
    assert 'id="offline-banner"' in html
    assert 'id="btn-install-pwa"' in html
    assert "app-sidebar" in html
    for tab in (
        "live",
        "commentary",
        "scorecard",
        "analytics",
        "predictions",
        "leaderboard",
        "chat",
        "ask",
        "players",
        "profile",
        "favourites",
    ):
        assert f'data-tab="{tab}"' in html
        assert f'id="tab-{tab}"' in html


def test_wicket_notifications_and_voice_ask_controls(client, fan_token):
    index_res = client.get("/", headers={"Authorization": f"Bearer {fan_token}"})
    assert index_res.status_code == 200
    html = index_res.text
    assert 'id="btn-wicket-alerts"' in html
    assert 'id="btn-voice-ask"' in html
    assert 'id="btn-voice-speak"' in html
    assert 'id="voice-ask-status"' in html

    js_res = client.get("/static/app.js")
    assert js_res.status_code == 200
    js = js_res.text
    # Permission-gated, opt-in browser notifications with dedup tag/seenToasts
    assert "Notification.requestPermission" in js
    assert 'Notification.permission !== "granted"' in js
    assert "state.seenToasts.has(key)" in js
    assert "maybeSendWicketNotification(key, message)" in js
    # Optional Voice Ask with graceful fallback and grounded-only speech guard
    assert "window.SpeechRecognition || window.webkitSpeechRecognition" in js
    assert "res.grounded === true && res.answered === true" in js
    assert "Voice input unavailable in this browser" in js
