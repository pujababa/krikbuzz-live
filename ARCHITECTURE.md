# Architecture — Krikbuzz Live

## System Overview

Krikbuzz Live is a modular monolithic real-time application built on FastAPI, SQLAlchemy 2.0, Alembic, and native ASGI WebSockets, serving a zero-build Vanilla JS/CSS/HTML5 PWA frontend.

```
[Browser / Mobile PWA]
   ├── HTTP/REST (Auth, Matches, Analytics, Predictions, Chat, AI, Admin)
   ├── WebSocket (/ws?matchId=demo&since=N)
   └── Offline Layer (Service Worker /sw.js + IndexedDB krikbuzz-offline-v1)
          │
          ▼
[FastAPI Application]
   ├── app/routers/auth.py       (JWT + bcrypt + Profile & Badges)
   ├── app/routers/fan.py        (Global Leaderboard + Favourites)
   ├── app/routers/matches.py    (Matches, Analytics, Predictions, Chat, AI, Simulate)
   ├── app/routers/lab.py        (Match Intelligence Lab: Replay, What-If, Battles, Reports)
   ├── app/routers/admin.py      (Admin Users, Chat Moderation, System Stats)
   ├── app/routers/ws.py         (Authenticated WS: missed-ball replay + live subscription)
   ├── app/services/cricket.py   (Innings state, analytics, partnerships, win prob, scoring)
   ├── app/services/intelligence_lab.py (Replay reconstruction, What-If, player history & battles)
   ├── app/services/simulator.py (Delivery generation, auto-play loop, DB persistence)
   ├── app/services/ws_manager.py(Per-match WS registry, seq dedup, Redis Pub/Sub + fallback)
   └── app/services/ai.py        (Gemini API + grounded Ask/Summary/Player Analysis + moderation)
          │
          ├──► [Redis Pub/Sub] (Optional: krikbuzz:match:{id}, safe local fallback)
          └──► [SQLAlchemy + Alembic] ──► SQLite (local) / PostgreSQL (production)
```

## Database Schema & Relationships

- `users`: `id`, `username` (unique), `email` (unique), `password_hash`, `role` (`fan` | `admin`), `avatar_url`, `bio`, `is_active`, `created_at`.
- `matches`: `id`, `title`, `format`, `venue`, `status`, `team_a`, `team_a_short`, `team_b`, `team_b_short`, `batting_team`, `bowling_team`, `total_overs`, `current_innings`, `target`, `created_at`.
- `balls`: `id`, `match_id` (FK -> `matches.id`), `seq`, `innings`, `over_number`, `ball_in_over`, `over_display`, `striker`, `non_striker`, `bowler`, `runs_off_bat`, `extras`, `extra_type`, `is_legal`, `is_wicket`, `wicket_type`, `dismissed_player`, `commentary`, `ai_commentary`, `created_at`.
  - Unique `(match_id, seq)`; composite indexes `(match_id, seq)` and `(match_id, innings, over_number)`.
- `predictions`: `id`, `match_id` (FK), `user_id` (FK), `innings`, `over_number`, `bucket`, `points_awarded`, `actual_runs`, `created_at`.
  - Unique `(match_id, user_id, innings, over_number)` (`uq_prediction_match_user_innings_over`); composite index `(match_id, innings, over_number)`.
- `chat_messages`: `id`, `match_id` (FK), `user_id` (FK), `username`, `message`, `created_at`.
  - Composite index `(match_id, created_at)`.
- `match_favourites`: `id`, `user_id` (FK), `match_id` (FK), `created_at`.
  - Unique `(user_id, match_id)`.
- `player_match_stats`: `id`, `match_id` (FK -> `matches.id`), `innings`, `player_name`, `bat_runs`, `bat_balls`, `bat_fours`, `bat_sixes`, `bat_is_out`, `bat_strike_rate`, `bowl_legal_balls`, `bowl_runs`, `bowl_wickets`, `bowl_economy`, `updated_at`.
  - Unique `(match_id, innings, player_name)` (`uq_player_match_innings_stat`); index `ix_pms_player_name`.

## Key Architectural Decisions

1. **Monotonic Sequence Numbers (`seq`), Auth & Replay-Safe WebSockets**:
   - Every delivery in `balls` has a unique `(match_id, seq)` constraint.
   - `WS /ws?matchId=demo&since=N` authenticates via `?token=<jwt>`, `Authorization: Bearer <jwt>`, or the `HttpOnly` `kb_session` cookie (`get_ws_user`) before accepting the connection.
   - On connect, the server streams all persisted balls with `seq > N` in ascending order before registering the socket in `ConnectionManager` with `last_sent_seq`.
   - Live broadcasts skip any `ball` event with `seq <= last_sent_seq`, preventing duplicates during reconnects.

2. **Multi-Instance Scaling & Always-Live Demo Simulator**:
   - Each `ConnectionManager` has a unique `instance_id`.
   - `broadcast()` delivers locally immediately via `asyncio.gather` (with a `2.0s` per-socket timeout and stale socket cleanup) and publishes to `krikbuzz:match:{match_id}` if Redis is connected.
   - Remote instances ignore messages from their own `instance_id` and fan out remote events to their local sockets.
   - If `REDIS_URL` is unset or Redis fails/disconnects, the manager falls back to local in-memory broadcasting without crashing while retrying connection in the background.
   - On startup (`AUTO_START_DEMO_SIMULATOR=true`), `app/main.py` starts the always-live `demo` simulator (`3.0s` interval, `loop_forever=True`). When a match finishes, `rollover_match_cycle` resets the match for the next cycle while preserving monotonically increasing `seq` via `_LAST_SEQ_BY_MATCH`. When Redis is connected, `_acquire_or_renew_sim_lock` (`krikbuzz:sim_lock:{match_id}`, 10s TTL) prevents duplicate simulators across instances.

3. **Cricket Rules & Analytics Engine (`app/services/cricket.py`)**:
   - Legal deliveries (`wide` and `noball` excluded) determine `legal_balls` and `overs = f"{legal_balls // 6}.{legal_balls % 6}"`.
   - Scorecards, over progression, CRR/RRR, partnerships, fall of wickets, and win probability are deterministically derived from persisted `Ball` rows.

4. **Grounded AI & Anti-Hallucination Strategy (`app/services/ai.py`)**:
   - AI commentary runs asynchronously via `asyncio.create_task` after DB commit and WS broadcast so AI latency never blocks ball delivery.
   - `Ask the Match`, `AI Match Summary`, and `AI Player Analysis` serialize only verified DB records into prompts, validate structured outputs, refuse out-of-scope questions, and fall back deterministically when `GEMINI_API_KEY` is unset or Gemini times out.

5. **PWA & Offline Scorecard Synchronization**:
   - `/sw.js` caches only public app-shell assets (`krikbuzz-shell-v1`) and explicitly excludes `/api/auth/*`, `/api/admin/*`, `/api/favourites`, `/predictions`, `/chat`, and `Authorization`-bearing requests.
   - `static/offline-db.js` stores public match/scorecard/ball/analytics snapshots in IndexedDB (`krikbuzz-offline-v1`) with `cachedAt` timestamps, clearly labeled `CACHED` when offline, and reconciles via `?since={lastSeq}` upon reconnect.

## Known Limitations & Future Improvements

- Chat rate limiting and moderation logs are process-local in-memory structures; moving them to Redis sorted sets/streams would share state across multiple workers.
- Automated headless browser (Playwright) E2E tests for IndexedDB and Service Worker offline transitions can be added in CI to complement the current Pytest + 50-client WebSocket load test suite.
