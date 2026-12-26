# Krikbuzz Live — AI-Powered Cricket Match Centre

A production-grade, real-time, installable PWA cricket match centre built with **FastAPI**, **SQLAlchemy 2.0**, **Alembic**, **Native WebSockets** (with optional **Redis Pub/Sub**), **Gemini AI**, and a responsive **HTML5/CSS3/Vanilla JS** dashboard.

- **GitHub Repository**: https://github.com/pujababa/krikbuzz-live
- **Live Deployment**: https://krikbuzz-live-h3bx.onrender.com

## Features & Workspaces

The application provides **11 core fan workspaces** plus the **Krikbuzz Match Intelligence Lab** and a dedicated **Admin Control Centre (`/admin`)**:

1. **Match Centre (`live`)**: Broadcast-style live scoreboard, recent-ball strip, current batters/bowler, run progression preview, next-over prediction, and live activity.
2. **Live Commentary (`commentary`)**: Ball-by-ball timeline with event badges (`WICKET`, `FOUR`, `SIX`, `EXTRA`) and asynchronous AI commentary.
3. **Full Scorecard (`scorecard`)**: Innings-switching batting and bowling tables, extras, partnerships, and fall of wickets.
4. **Match Analytics (`analytics`)**: Worm comparison chart, Manhattan over-by-over chart, run rate & chase pressure, turning points, and explainable deterministic win probability.
5. **Predictions (`predictions`)**: Over-wise fan predictions that lock once an over starts, enforce 1 prediction per user per innings per over, and award **10 pts** (exact bucket) or **3 pts** (adjacent bucket). Standard non-overlapping buckets are `0-5`, `6-10`, `11-15`, and `16+` *(legacy `11+` is also accepted by the API for compatibility: `10 pts` for `>= 11`, `3 pts` for `6-10`, `0 pts` for `0-5`)*.
6. **Leaderboard (`leaderboard`)**: Match-level and paginated global fan leaderboards.
7. **Fan Chat (`chat`)**: Real-time fan chat with sliding-window rate limiting (5 messages / 10s -> `HTTP 429`) and abuse moderation (`HTTP 422`).
8. **AI Match Assistant (`ask`)**: Grounded `Ask the Match`, AI match summary (3 highlights), tactical brief, and head-to-head comparison using persisted match data only.
9. **Player Insights (`players`)**: Per-match player performance cards, AI player analysis, and cross-match **Historical Player Trends & Consistency** (`player_match_stats`).
10. **My Profile (`profile`)**: Fan profile customization (bio/avatar) and activity-earned achievement badges.
11. **Favourites (`favourites`)**: Saved favourite matches and searchable match directory (`?q=&status=`).
12. **Match Intelligence Lab (`lab`)**: Interactive ball-by-ball Match Replay (`1x/2x/4x`), read-only What-If Simulation Engine, Batter-vs-Bowler Player Battles (`match` & `historical` scopes), and AI Match Report Studio with PDF export.
- **Admin Control Centre (`/admin`)**: Protected server-side via `require_admin` for match management, simulator controls, user activation/deactivation, chat moderation, and System Command Center telemetry.
- **Installable PWA & Offline Scorecard**: `manifest.webmanifest`, service worker (`/sw.js`), and IndexedDB snapshot caching with explicit `ONLINE`/`OFFLINE` and `CACHED` freshness indicators (never caching auth tokens or private data).

## Technology Stack

- **Backend**: Python 3.14, FastAPI, Uvicorn, SQLAlchemy 2.0, Alembic, PyJWT, bcrypt, httpx, redis-py
- **Database**: SQLite (local development) / PostgreSQL via `psycopg` (production)
- **Realtime**: Native ASGI WebSockets + optional Redis Pub/Sub
- **AI**: Google Gemini API (`gemini-2.5-flash` by default) with deterministic DB-grounded fallbacks
- **Frontend**: HTML5, CSS3, Vanilla JavaScript, IndexedDB, Service Worker
- **Testing**: Pytest, pytest-asyncio, websockets, Playwright

## Architecture Overview

- **`app/main.py`**: FastAPI application factory, lifespan startup/shutdown (DB init, demo seeding, WebSocket manager, `demo` simulator), CORS, and static/PWA route serving.
- **`app/models.py` & `alembic/`**: Normalized SQLAlchemy ORM models (`User`, `Match`, `Ball`, `Prediction`, `ChatMessage`, `MatchFavourite`, `PlayerMatchStat`) and Alembic migrations (`0001` -> `0004`, including `0004_prediction_innings`).
- **`app/services/cricket.py` & `simulator.py`**: Legal-ball over math (`0.1`–`0.5`, `1.0`), wides/no-balls handling, monotonic `seq` generation, prediction settlement, and always-live `demo` match loop.
- **`app/services/ws_manager.py` & `app/routers/ws.py`**: Ordered missed-ball replay (`?since={seq}`) before live delivery, plus optional Redis Pub/Sub fan-out with automatic in-memory fallback.
- **`app/services/ai.py`**: Non-blocking Gemini integration with timeouts, bounded retry, and deterministic database-grounded fallbacks.
- **`app/services/intelligence_lab.py`**: Replay reconstruction, read-only What-If simulation, historical player aggregation, and batter-vs-bowler battle analytics.

## Local Installation & Startup

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env
alembic upgrade head
uvicorn app.main:app --reload
```

Open `http://127.0.0.1:8000` (Fan Match Centre) or `http://127.0.0.1:8000/admin` (Admin Control Centre).

**Local Demo Credentials** *(seeded only outside production, i.e., when `ENVIRONMENT` is not `production`)*:
- Fan: `fan_demo` / `fan123`
- Admin: `admin` / `admin123`

**AI Usage & Fallback**:
- When `GEMINI_API_KEY` is configured on the server, live commentary, moderation, `Ask the Match`, match summaries, player analysis, and match reports use the Google Gemini API (`GEMINI_MODEL`) grounded in persisted database statistics.
- When `GEMINI_API_KEY` is not configured or the Gemini API is unavailable, all AI endpoints automatically fall back to deterministic database-grounded responses (`source: "match_data"`) without inventing statistics or blocking live ball delivery.

## Environment Variables

Copy `.env.example` to `.env` and fill in values as needed (never commit `.env`):

| Variable | Description | Placeholder / Default |
|---|---|---|
| `APP_NAME` | Application display name | `Krikbuzz Live` |
| `ENVIRONMENT` | `development` or `production` | `development` |
| `SECRET_KEY` | Strong random JWT signing key (`>= 32` chars in production) | `<your-32-plus-char-random-secret>` |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | JWT expiration in minutes | `1440` |
| `DATABASE_URL` | SQLite locally or PostgreSQL URL in production | `sqlite:///./krikbuzz_live.db` |
| `REDIS_URL` | Optional Redis connection URL for multi-instance WS Pub/Sub | `<optional-redis-url>` |
| `GEMINI_API_KEY` | Optional server-side Gemini API key | `<optional-gemini-api-key>` |
| `GEMINI_MODEL` | Gemini model identifier | `gemini-2.5-flash` |
| `CORS_ORIGINS` | Comma-separated allowed origins in production | `https://your-app.onrender.com` |
| `ADMIN_BOOTSTRAP_PASSWORD` | Initial admin password used only in production if no admin exists | `<strong-admin-password>` |
| `ADMIN_BOOTSTRAP_RESET_TOKEN` | Optional one-time 32–256 char random token for production admin password reset (SHA-256 hash stored in DB) | `<optional-one-time-reset-token>` |
| `AUTO_START_DEMO_SIMULATOR` | Auto-start the 3s `demo` match simulator | `true` |

## API Endpoints

| Method | Endpoint | Auth | Purpose |
|---|---|---|---|
| `GET` | `/api/health` | Public | Health check (`status`, `app`, `environment`) |
| `POST` | `/api/auth/signup` | Public | Register fan account (`role` forced to `fan`), returns JWT + `user` |
| `POST` | `/api/auth/login` | Public | Authenticate by username or email, returns JWT + sets `HttpOnly` cookie |
| `GET` | `/api/matches` | User | List/search matches (`?q=&status=`) |
| `GET` | `/api/matches/{id}/balls?since={seq}` | User | Returns `{"balls": [...]}` strictly after `seq` in ascending order |
| `WS` | `/ws?matchId={id}&since={seq}` | User | Ordered missed-ball replay followed by live `ball`, `scoreboard`, `commentary_update`, `chat` events |
| `POST` | `/api/matches/{id}/predictions` | User | Submit over prediction (`0-5`, `6-10`, `11-15`, `16+`; also accepts `11+` for compatibility); locks when over starts |
| `GET` | `/api/matches/{id}/leaderboard` | User | Per-match prediction leaderboard (active users only) |
| `POST` | `/api/matches/{id}/chat` | User | Send live fan chat (5 msgs / 10s rolling window -> `429` + `Retry-After`; moderation -> `422`) |
| `POST` | `/api/matches/{id}/ask` | User | Grounded `Ask the Match` with `source`, `snapshot_seq`, `snapshot_at` |
| `POST` | `/api/matches/{id}/simulate` | Admin | Start/stop/step/custom/reset simulation (`require_admin`) |
| `POST` | `/api/matches/{id}/ai-summary` | User | Match/innings summary with 3 grounded highlights (optional `?innings=1\|2`) |
| `POST` | `/api/matches/{id}/lab/report/pdf` | User | Export grounded AI match report as downloadable PDF |

## API Health & WebSocket Functionality

- **Health Check**: `GET /api/health` returns `{"status": "ok", "app": "Krikbuzz Live", "environment": "..."}`.
- **WebSocket**: `WS /ws?matchId=demo&since=0`
  - Replays persisted balls with `seq > since` in ascending order before delivering live events.
  - Every ball event includes `"type": "ball"` and monotonically increasing integer `"seq"`.

## Testing Instructions

```powershell
# Run full backend & integration suite (85 tests; 2 opt-in integration tests skipped unless TEST_POSTGRES_URL / TEST_REDIS_URL are set)
pytest -v

# Run 50-client WebSocket load test against a running server
python tests/load_test_websocket.py
```

Latest verified local test runs:
- **Pytest**: **83 passed, 2 skipped, 4 warnings in 86.45s** (`pytest -q`) *(the 2 skipped tests are the opt-in PostgreSQL concurrency test and opt-in real Redis multi-instance test when `TEST_POSTGRES_URL` / `TEST_REDIS_URL` are not configured)*
- **Authenticated 50-Client WebSocket Load Test (local)**: 50 concurrent clients, `300/300` deliveries received, `0` missing, `0` duplicates, `0` out-of-order events, `replay_verified: true`, average latency `38.92 ms`, median `40.24 ms`, P95 `42.77 ms`, max `43.35 ms`.

Latest verified production WebSocket test (December 26, 2026 — passive, `tests/live_websocket_test.py`):
- **50 Concurrent Clients**:
  - Connected: `50/50`
  - Expected balls: `9` (total expected deliveries: `450`)
  - Missing events: `0`
  - Duplicate events: `0`
  - Out-of-order clients: `0`
  - Connection failures: `0`
  - Read errors: `0`
  - Server error events: `0`
  - Replay verification: `PASS`
  - Fan-out spread *(exact, measured via client monotonic clock as `max - min` receive time across all 50 clients per `seq`)*: average `48.30 ms`, P95 `119.99 ms`
  - Estimated end-to-end latency *(client UTC receive time minus server ball `created_at`)*: average `491.42 ms`, P95 `2259.84 ms`
- **Measurement note**: Fan-out spread is unaffected by clock differences and confirms tight simultaneous delivery across all 50 connected clients. Estimated end-to-end latency is sensitive to client/server clock skew, Render free-tier scheduling jitter, and public internet round-trip variance, and should not be treated as a strict server-side SLA. This verification covers 50 concurrent clients only.

## Deployment on Render

`render.yaml` defines the Web Service and managed PostgreSQL database (`krikbuzz-db`):
- **Build Command**: `pip install -r requirements.txt`
- **Start Command**: `alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port $PORT --proxy-headers --forwarded-allow-ips="*" --ws-ping-interval 20 --ws-ping-timeout 20`
- **Health Check Path**: `/api/health`
- Set `ADMIN_BOOTSTRAP_PASSWORD`, `CORS_ORIGINS`, and optional `GEMINI_API_KEY` / `REDIS_URL` in the Render dashboard.

## AI Tool Usage Log

- **Development assistance**: AI coding tools (Antigravity / Gemini) were used to accelerate code audits, architecture documentation, concurrency/security hardening, and automated test generation. All critical paths (auth, WebSocket replay, prediction locking, chat rate limiting, AI grounding, and production deployment config) were audited against actual source code and verified with Pytest and passive live WebSocket tests.
- **Runtime AI (`app/services/ai.py`)**: Uses Google Gemini API (`GEMINI_MODEL`) strictly server-side when `GEMINI_API_KEY` is configured for live ball commentary, chat moderation, `Ask the Match`, summaries, player analysis, and match reports, with deterministic database-grounded fallbacks (`source: "match_data"`) when unavailable.

## Known Limitations

- Chat rate limiting (`_CHAT_RATE_WINDOW`) and admin moderation logs are process-local in-memory structures (single-worker safe on Render Free; shared multi-worker state requires Redis).
- Stateless JWTs are not revoked by `/api/auth/logout` alone; immediate invalidation requires admin account deactivation (`is_active = false`) or rotating `SECRET_KEY`.
- The live passive WebSocket verification covers **50 concurrent clients** (not 100,000); horizontal scaling architecture is documented in `ARCHITECTURE.md`.
- Opt-in PostgreSQL concurrency test (`test_postgres_concurrent_startup_consumes_reset_token_once`) and real Redis multi-instance integration test (`test_real_redis_multi_instance_integration`) require `TEST_POSTGRES_URL` / `TEST_REDIS_URL` pointing to disposable test instances.
- Optional **Voice Ask the Match** (`SpeechRecognition` / `webkitSpeechRecognition` + grounded-only `speechSynthesis`) is implemented in the **AI Match Assistant (`#tab-ask`)** tab and depends on browser support and user-granted microphone permission.
