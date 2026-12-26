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
- `admin_bootstrap_resets`: `token_hash` (SHA-256 of one-time `ADMIN_BOOTSTRAP_RESET_TOKEN`, PK) — ensures one-time production admin password resets cannot replay across restarts.

## Frontend / Backend Communication

- **REST (JSON over HTTPS)**: All authenticated API requests attach `Authorization: Bearer <jwt>` (and `HttpOnly` `kb_session` cookie on browser navigation routes `/`, `/login`, `/admin`). Responses return `cache: "no-store"` on the client for live consistency.
- **WebSocket (`/ws?matchId={id}&since={seq}`)**: Bi-directional persistent connection carrying `ball`, `scoreboard`, `commentary_update`, `chat`, `chat_deleted`, `pong`, and `error` JSON frames.
- **Authentication & Authorization**: `bcrypt` password hashing, `HS256` JWTs (`SECRET_KEY` enforced `>= 32` chars in production), `get_current_user` for fan routes, `get_ws_user` before accepting sockets, and `require_admin` server-side for `/api/matches/{id}/simulate`, match management, and `/api/admin/*`.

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

4. **Grounded AI, Moderation & Anti-Hallucination Strategy (`app/services/ai.py`)**:
   - **Ball Commentary**: Runs asynchronously via `asyncio.create_task` after DB commit and WS broadcast so AI latency never blocks live ball delivery. Prompt contains only the stored `Ball` row fields; failures/timeouts fall back to deterministic `AI Insight:` text.
   - **Ask the Match / Summary / Player Analysis**: Serializes only persisted DB records (`Match`, `Ball`, computed analytics) into prompts. Uses word-boundary regex (`_has_keyword`) for refusal topics and fallback routing so unsupported questions return `answered: false` without inventing statistics. Responses include `source` (`gemini_match_data` vs `match_data`), `snapshot_seq`, and `snapshot_at`.
   - **Chat Moderation**: Combines deterministic abuse regexes (`ABUSIVE_PATTERNS`) with optional Gemini `ALLOW`/`BLOCK` classification, returning `HTTP 422` without consuming the user's rolling chat rate-limit slot.

5. **PWA & Offline Scorecard Synchronization**:
   - `/sw.js` caches only public app-shell assets (`krikbuzz-shell-v1`) and explicitly excludes `/api/auth/*`, `/api/admin/*`, `/api/favourites`, `/predictions`, `/chat`, and `Authorization`-bearing requests.
   - `static/offline-db.js` stores public match/scorecard/ball/analytics snapshots in IndexedDB (`krikbuzz-offline-v1`) with `cachedAt` timestamps, clearly labeled `CACHED` when offline, and reconciles via `?since={lastSeq}` upon reconnect.

## Technical Trade-offs

- **Zero-build Vanilla JS frontend vs. React/Next.js**: Faster cold loads, zero bundler overhead, and simpler deployment inside FastAPI; trade-off is manual DOM rendering discipline.
- **Native ASGI WebSockets vs. Socket.IO**: Lightweight standard protocol with exact `seq` replay semantics and zero client library weight; trade-off is writing custom reconnect/replay logic.
- **Stateless HS256 JWTs + `is_active` check**: Simple horizontal verification with no session store read for token signature; trade-off is logout alone cannot revoke a copied token (admin deactivation blocks immediately).
- **In-memory sliding-window chat rate limiter**: Atomic slot reservation on a single asyncio event loop with zero external dependencies; trade-off is state is process-local (not shared across multiple workers without Redis).
- **Single-page Helvetica PDF generator**: Zero heavy binary dependencies (`weasyprint`/`reportlab`); trade-off is `latin-1` encoding requiring Unicode punctuation normalization (`_pdf_escape`).

## Scaling Discussion (100,000 Concurrent Fans)

A single Render Free instance handles 50 concurrent WebSocket fans comfortably (verified passively with `48.30 ms` average fan-out spread). Scaling to **100,000 concurrent fans** would require:

1. **Horizontal WebSocket Gateway Tier**: Run multiple stateless WS gateway nodes (e.g., 20–50 nodes × 2,000–5,000 sockets each, tuned for OS file descriptors and memory) behind an L4/L7 load balancer supporting sticky/upgrade routing.
2. **Distributed Fan-Out**: Replace direct single-broker Redis Pub/Sub with **Redis Cluster / Streams** or **Kafka / NATS** for durable partitioned event distribution (`match_id` as partition key) so slow consumers never back-pressure producers.
3. **Read-Replica & Edge Caching for Replay**: Serve `GET /api/matches/{id}/balls?since={seq}` and scorecards from PostgreSQL read replicas + Redis sorted sets (`ZRANGEBYSCORE` on `seq`) with short CDN caching for cold reconnect bursts.
4. **Single-Writer Simulator & Shared Rate Limiting**: Elect a single match writer using distributed locks (already prototyped via `krikbuzz:sim_lock:{match_id}`) and move `_CHAT_RATE_WINDOW` into Redis Lua scripts/sorted sets.
5. **Async AI Worker Queue**: Move Gemini commentary generation and moderation calls onto a bounded worker pool (Celery/ARQ/SQS) with circuit breakers so traffic spikes never exhaust API quotas or event-loop threads.

## Known Limitations & Future Improvements

- Chat rate limiting and moderation logs are process-local in-memory structures; moving them to Redis sorted sets/streams would share state across multiple workers.
- Stateless JWTs have no server-side revocation list on logout/password change (admin account deactivation immediately blocks REST and new WS connections).
- Automated headless browser (Playwright) E2E tests for IndexedDB and Service Worker offline transitions can be added in CI to complement the current Pytest + 50-client WebSocket load test suite.
