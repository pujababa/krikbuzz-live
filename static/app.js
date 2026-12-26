const state = {
  matchId: "demo",
  token: localStorage.getItem("kb_token") || null,
  user: JSON.parse(localStorage.getItem("kb_user") || "null"),
  match: null,
  balls: [],
  lastSeq: 0,
  selectedInnings: null,
  analytics: null,
  favourites: new Set(),
  seenToasts: new Set(JSON.parse(localStorage.getItem("kb_seen_alerts") || "[]")),
  alertsMuted: localStorage.getItem("kb_alerts_muted") === "true",
  wicketPushEnabled: localStorage.getItem("kb_wicket_push_enabled") === "true",
  voiceSpeakEnabled: localStorage.getItem("kb_voice_speak") === "true",
  settledPredIds: new Set(),
  isOffline: !navigator.onLine,
  cachedAt: null,
  deferredInstallPrompt: null,
  ws: null,
  reconnectTimer: null,
  lastDeliveryAt: null,
  reconnectDelay: 1000,
};

const $ = (id) => document.getElementById(id);

function formatApiError(detail, status) {
  if (!detail) return `Request failed (${status})`;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    return detail
      .map((item) => {
        if (typeof item === "string") return item;
        if (item && typeof item === "object") {
          const field = Array.isArray(item.loc) ? item.loc[item.loc.length - 1] : "";
          const msg = item.msg || JSON.stringify(item);
          return field && field !== "body" ? `${field}: ${msg}` : msg;
        }
        return String(item);
      })
      .join("; ");
  }
  if (typeof detail === "object") {
    return detail.message || detail.msg || JSON.stringify(detail);
  }
  return String(detail);
}

function setFeedback(el, msg, isError = false) {
  if (!el) return;
  el.textContent = msg;
  el.className = `feedback-msg ${isError ? "feedback-err" : "feedback-ok"}`;
}

async function apiFetch(path, options = {}) {
  const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
  if (state.token) {
    headers["Authorization"] = `Bearer ${state.token}`;
  }
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), options.timeoutMs || 10000);
  try {
    const resp = await fetch(path, { cache: "no-store", ...options, headers, signal: controller.signal });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      if (resp.status === 401 && !state.isOffline) {
        state.token = null;
        state.user = null;
        localStorage.removeItem("kb_token");
        localStorage.removeItem("kb_user");
        window.location.href = "/login";
      }
      const err = new Error(formatApiError(data.detail, resp.status));
      err.status = resp.status;
      throw err;
    }
    return data;
  } catch (err) {
    if (err.name === "AbortError") {
      throw new Error("Request timed out. Please check your connection.");
    }
    throw err;
  } finally {
    clearTimeout(timer);
  }
}

function updateNetworkUI() {
  const pill = $("net-status");
  const banner = $("offline-banner");
  const liveBadge = $("live-badge");
  if (pill) {
    pill.textContent = state.isOffline ? "OFFLINE" : "ONLINE";
    pill.className = `ws-pill ${state.isOffline ? "ws-disconnected" : "ws-connected"}`;
  }
  if (banner) {
    if (state.isOffline) {
      const ts = state.cachedAt ? new Date(state.cachedAt).toLocaleString() : "unknown";
      banner.textContent = state.match
        ? `Offline mode — Showing cached scorecard (last updated: ${ts}). Cached data may be stale and is not live.`
        : "Offline mode — No cached scorecard is available yet for this match.";
      banner.classList.remove("hidden");
    } else {
      banner.classList.add("hidden");
    }
  }
  if (liveBadge) {
    if (state.isOffline) {
      liveBadge.className = "live-badge badge-cached";
      liveBadge.innerHTML = "CACHED";
    } else {
      liveBadge.className = "live-badge";
      liveBadge.innerHTML = '<span class="live-dot"></span> LIVE';
    }
  }
}

async function persistOfflineSnapshot() {
  if (!window.KrikbuzzOfflineDB || !state.match) return;
  const nowIso = new Date().toISOString();
  state.cachedAt = nowIso;
  await window.KrikbuzzOfflineDB.saveMatchSnapshot(state.matchId, {
    match: state.match,
    balls: state.balls,
    analytics: state.analytics,
    lastSeq: state.lastSeq,
    cachedAt: nowIso,
  });
}

async function restoreOfflineSnapshot() {
  if (!window.KrikbuzzOfflineDB) return false;
  const snap = await window.KrikbuzzOfflineDB.loadMatchSnapshot(state.matchId);
  if (!snap || !snap.match) return false;
  state.match = snap.match;
  state.balls = Array.isArray(snap.balls) ? snap.balls : [];
  state.lastSeq = Number(snap.lastSeq || 0);
  state.cachedAt = snap.cachedAt || null;
  renderScoreboard();
  if (snap.analytics) {
    state.analytics = snap.analytics;
    renderInningsSwitchers(snap.analytics);
    renderWinProbability(snap.analytics);
    renderRunProgressionChart(snap.analytics);
    renderOverComparisonChart(snap.analytics);
    renderPartnershipsAndFow(snap.analytics);
    renderPlayerCards(snap.analytics);
    renderInningsScorecard(snap.analytics.innings_scorecard);
    populatePlayerSelect(snap.analytics);
  }
  updateNetworkUI();
  return true;
}

function persistSeenAlerts() {
  try {
    const arr = Array.from(state.seenToasts).slice(-150);
    localStorage.setItem("kb_seen_alerts", JSON.stringify(arr));
  } catch {
    // ignore storage quota errors
  }
}

function updateMuteAlertsUI() {
  const btn = $("btn-mute-alerts");
  if (!btn) return;
  btn.setAttribute("aria-pressed", String(state.alertsMuted));
  btn.textContent = state.alertsMuted ? "Alerts: Muted" : "Alerts: On";
}

function updateWicketPushUI() {
  const btn = $("btn-wicket-alerts");
  if (!btn) return;
  if (typeof window === "undefined" || !("Notification" in window)) {
    btn.classList.add("hidden");
    return;
  }
  const perm = Notification.permission;
  if (perm === "denied") {
    btn.disabled = true;
    btn.setAttribute("aria-pressed", "false");
    btn.textContent = "Notify: Blocked";
    return;
  }
  const active = state.wicketPushEnabled && perm === "granted";
  btn.disabled = false;
  btn.setAttribute("aria-pressed", String(active));
  btn.textContent = active ? "Notify: On" : "Notify: Off";
}

function maybeSendWicketNotification(key, message) {
  // Never send browser notifications without explicit opt-in and granted permission.
  if (
    !state.wicketPushEnabled ||
    state.alertsMuted ||
    typeof window === "undefined" ||
    !("Notification" in window) ||
    Notification.permission !== "granted"
  ) {
    return;
  }
  try {
    new Notification("Krikbuzz Live — Wicket!", {
      body: message,
      tag: key || undefined,
      icon: "/static/icons/icon-192.png",
    });
  } catch {
    // Ignore notification delivery errors on restricted environments
  }
}

function showToast(key, message, isWicket = false) {
  if (key && state.seenToasts.has(key)) return;
  if (key) {
    state.seenToasts.add(key);
    persistSeenAlerts();
  }
  if (state.alertsMuted) return;
  if (isWicket) {
    maybeSendWicketNotification(key, message);
  }
  const container = $("toast-container");
  if (!container) return;
  const div = document.createElement("div");
  div.className = `toast ${isWicket ? "toast-wicket" : ""}`;
  div.textContent = message;
  container.appendChild(div);
  setTimeout(() => div.remove(), 4500);
}

function evaluateSmartAlerts(ball) {
  if (!ball || !state.match) return;
  const matchTitle = state.match.title || state.matchId;
  const ctxPrefix = `[${matchTitle} · Inn ${ball.innings} · Over ${ball.over_display}]`;

  if (ball.is_wicket) {
    showToast(
      `wkt-${state.matchId}-i${ball.innings}-s${ball.seq}`,
      `${ctxPrefix} WICKET! ${ball.dismissed_player || ball.striker} (${ball.wicket_type || "out"}) b ${ball.bowler}`,
      true
    );
  } else if (ball.runs_off_bat === 6) {
    showToast(
      `six-${state.matchId}-i${ball.innings}-s${ball.seq}`,
      `${ctxPrefix} SIX! ${ball.striker} off ${ball.bowler}`
    );
  }

  // Batting milestone detection (50 / 100) from persisted innings deliveries
  const innBalls = state.balls.filter((b) => b.innings === ball.innings && b.striker === ball.striker);
  const totalBatRuns = innBalls.reduce((sum, b) => sum + (b.runs_off_bat || 0), 0);
  const prevBatRuns = totalBatRuns - (ball.runs_off_bat || 0);
  for (const milestone of [50, 100]) {
    if (prevBatRuns < milestone && totalBatRuns >= milestone) {
      showToast(
        `mile-${state.matchId}-i${ball.innings}-${ball.striker}-${milestone}`,
        `${ctxPrefix} MILESTONE! ${ball.striker} reaches ${totalBatRuns} runs (${innBalls.length}b)!`
      );
    }
  }

  // Close-chase detection from persisted target & remaining balls
  if (state.match.target != null && ball.innings === state.match.current_innings) {
    const curInnBalls = state.balls.filter((b) => b.innings === ball.innings);
    const curRuns = curInnBalls.reduce((s, b) => s + (b.runs_off_bat || 0) + (b.extras || 0), 0);
    const curLegal = curInnBalls.filter((b) => b.is_legal).length;
    const runsNeeded = state.match.target - curRuns;
    const ballsRem = (state.match.total_overs || 20) * 6 - curLegal;
    if (runsNeeded > 0 && runsNeeded <= 24 && ballsRem > 0 && ballsRem <= 24) {
      showToast(
        `chase-${state.matchId}-i${ball.innings}-o${ball.over_number}`,
        `${ctxPrefix} CLOSE CHASE! ${state.match.batting_team} need ${runsNeeded} off ${ballsRem} balls.`
      );
    }
  }
}

function updateAuthUI() {
  const authArea = $("auth-area");
  const adminPanel = $("admin-panel");
  if (state.user && state.token) {
    const adminLink = state.user.role === "admin"
      ? `<a href="/admin" class="btn btn-accent btn-sm" style="text-decoration:none">Admin Panel</a>`
      : "";
    authArea.innerHTML = `
      ${adminLink}
      <span class="user-chip">${escapeHtml(state.user.username)} (${escapeHtml(state.user.role)})</span>
      <a href="/logout" id="btn-logout" class="btn btn-secondary btn-sm" style="text-decoration:none">Logout</a>
    `;
    $("btn-logout").addEventListener("click", () => {
      if (state.ws) {
        try {
          state.ws.close();
        } catch {}
        state.ws = null;
      }
      state.token = null;
      state.user = null;
      state.favourites.clear();
      localStorage.removeItem("kb_token");
      localStorage.removeItem("kb_user");
    });
    if (state.user.role === "admin") {
      adminPanel.classList.remove("hidden");
    } else {
      adminPanel.classList.add("hidden");
    }
  } else {
    authArea.innerHTML = `<a href="/login" class="btn btn-primary btn-sm" style="text-decoration:none">Sign In / Join</a>`;
    adminPanel.classList.add("hidden");
  }
}

function escapeHtml(str) {
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function ballBadgeClass(b) {
  if (b.is_wicket) return "ball-W";
  if (b.extra_type === "wide" || b.extra_type === "noball") return "ball-E";
  if (b.runs_off_bat === 6) return "ball-6";
  if (b.runs_off_bat === 4) return "ball-4";
  return "";
}

function ballBadgeText(b) {
  if (b.is_wicket) return "W";
  if (b.extra_type === "wide") return `${b.extras}WD`;
  if (b.extra_type === "noball") return `${b.runs_off_bat + b.extras}NB`;
  return String(b.runs_off_bat + b.extras);
}

function renderScoreboard() {
  const m = state.match;
  if (!m) return;
  $("match-title").textContent = m.title;
  $("match-venue").textContent = m.venue;
  $("batting-short").textContent = m.team_a_short;
  $("batting-team").textContent = m.batting_team;
  $("score-runs-wickets").textContent = `${m.runs}/${m.wickets}`;
  $("score-overs").textContent = `(${m.overs} ov)`;
  $("metric-crr").textContent = m.run_rate.toFixed(2);
  $("metric-extras").textContent = String(m.extras_total);
  $("metric-bowling").textContent = m.team_b_short;
  $("seq-counter").textContent = String(state.lastSeq);
  $("sim-state-label").textContent = m.simulator_running ? "Simulator: Auto-Playing" : "Simulator: Stopped";

  const targetBox = $("metric-target-box");
  const targetVal = $("metric-target");
  if (targetBox && targetVal) {
    if (m.target !== null && m.target !== undefined) {
      targetBox.classList.remove("hidden");
      targetVal.textContent = m.required_run_rate !== null && m.required_run_rate !== undefined
        ? `${m.target} (${m.required_run_rate.toFixed(2)})`
        : String(m.target);
    } else {
      targetBox.classList.add("hidden");
    }
  }

  const nextPredOver = m.current_over_started ? m.current_over_number + 1 : m.current_over_number;
  $("quick-pred-over-badge").textContent = `Over ${nextPredOver}`;
  const predStatusEl = $("pred-deadline-status");
  if (predStatusEl) {
    predStatusEl.textContent = m.current_over_started
      ? `Over ${m.current_over_number} Locked · Next Open: Over ${nextPredOver}`
      : `Over ${m.current_over_number} Open`;
  }
  if ($("pred-over-input") && Number($("pred-over-input").value) < nextPredOver) {
    $("pred-over-input").value = String(nextPredOver);
  }

  const strip = $("recent-balls-strip");
  const recent = state.balls.slice(-12);
  strip.innerHTML = recent
    .map((b, idx) => {
      const isLatest = idx === recent.length - 1;
      return `<span class="ball-chip ${ballBadgeClass(b)} ${isLatest ? "ball-latest" : ""}" title="Seq ${b.seq} (${b.over_display})">${ballBadgeText(b)}</span>`;
    })
    .join("");

  renderCreaseAndLatest();
  renderScorecard();
  renderCommentary();
}

function renderCreaseAndLatest() {
  const m = state.match;
  if (!m) return;
  const activeBatters = (m.batters || []).filter((b) => !b.is_out);
  const topBowler = (m.bowlers || [])[m.bowlers.length - 1];
  const creaseHtml = [
    ...activeBatters.slice(0, 2).map(
      (b) => `
      <div class="crease-row">
        <span><strong>${escapeHtml(b.name)}${b.on_strike ? " *" : ""}</strong></span>
        <span>${b.runs} (${b.balls}b) · SR ${b.strike_rate}</span>
      </div>`
    ),
    topBowler
      ? `<div class="crease-row"><span>Bowler: <strong>${escapeHtml(topBowler.name)}</strong></span><span>${topBowler.overs}-${topBowler.maidens}-${topBowler.runs}-${topBowler.wickets}</span></div>`
      : "",
  ].join("");
  $("live-crease-body").innerHTML = creaseHtml || `<div class="muted-text">No active batters yet.</div>`;

  const latest = state.balls[state.balls.length - 1];
  if (latest) {
    $("live-latest-ball").innerHTML = `
      <div class="comm-top">
        <span class="comm-over">${escapeHtml(latest.over_display)}</span>
        <span class="ball-chip ${ballBadgeClass(latest)}">${ballBadgeText(latest)}</span>
        <span class="muted-text" style="margin:0">Seq #${latest.seq}</span>
      </div>
      <div>${escapeHtml(latest.commentary)}</div>
      ${latest.ai_commentary ? `<div class="ai-note">${escapeHtml(latest.ai_commentary)}</div>` : ""}
    `;
  }
}

function renderScorecard() {
  const m = state.match;
  if (!m) return;
  $("batting-table-body").innerHTML = (m.batters || [])
    .map(
      (b) => `
      <tr>
        <td>
          <strong>${escapeHtml(b.name)}${b.on_strike ? " *" : ""}</strong>
          ${b.is_out ? `<div class="muted-text" style="margin:0;font-size:0.75rem">${escapeHtml(b.dismissal || "out")}</div>` : ""}
        </td>
        <td><strong>${b.runs}</strong></td>
        <td>${b.balls}</td>
        <td>${b.fours}</td>
        <td>${b.sixes}</td>
        <td>${b.strike_rate.toFixed(1)}</td>
      </tr>`
    )
    .join("");

  $("bowling-table-body").innerHTML = (m.bowlers || [])
    .map(
      (bw) => `
      <tr>
        <td><strong>${escapeHtml(bw.name)}</strong></td>
        <td>${escapeHtml(bw.overs)}</td>
        <td>${bw.maidens}</td>
        <td>${bw.runs}</td>
        <td><strong>${bw.wickets}</strong></td>
        <td>${bw.economy.toFixed(2)}</td>
        <td>${bw.wides}</td>
        <td>${bw.noballs}</td>
      </tr>`
    )
    .join("");
}

function ballEventLabel(b) {
  if (b.is_wicket) return { text: "WICKET", cls: "evt-wicket" };
  if (b.runs_off_bat === 6) return { text: "MAXIMUM", cls: "evt-six" };
  if (b.runs_off_bat === 4) return { text: "BOUNDARY", cls: "evt-four" };
  if (b.extra_type) return { text: b.extra_type.toUpperCase(), cls: "evt-extra" };
  if (b.runs_off_bat + b.extras === 0) return { text: "DOT", cls: "evt-dot" };
  return { text: "RUNS", cls: "evt-run" };
}

function renderCommentary() {
  const feed = $("commentary-feed");
  const reversed = [...state.balls].reverse();
  if (!reversed.length) {
    feed.innerHTML = `<div class="muted-text">No deliveries recorded yet.</div>`;
    return;
  }
  feed.innerHTML = reversed
    .map((b) => {
      const evt = ballEventLabel(b);
      return `
      <div class="comm-item comm-timeline-item">
        <div class="comm-top">
          <span class="comm-over tabular">${escapeHtml(b.over_display)}</span>
          <span class="ball-chip ${ballBadgeClass(b)}">${ballBadgeText(b)}</span>
          <span class="evt-badge ${evt.cls}">${evt.text}</span>
          <span class="muted-text" style="margin:0">${escapeHtml(b.bowler)} to ${escapeHtml(b.striker)} · #${b.seq}</span>
        </div>
        <div class="comm-text">${escapeHtml(b.commentary)}</div>
        ${b.ai_commentary ? `<div class="ai-note">${escapeHtml(b.ai_commentary)}</div>` : ""}
      </div>`;
    })
    .join("");
}

function upsertBall(ballEvent) {
  const idx = state.balls.findIndex((b) => b.seq === ballEvent.seq);
  if (idx >= 0) {
    state.balls[idx] = ballEvent;
  } else {
    state.balls.push(ballEvent);
    state.balls.sort((a, b) => a.seq - b.seq);
  }
  state.lastSeq = Math.max(state.lastSeq, ballEvent.seq);
}

async function loadInitialMatch() {
  try {
    const detail = await apiFetch(`/api/matches/${state.matchId}`);
    state.match = detail;
    const ballsRes = await apiFetch(`/api/matches/${state.matchId}/balls?since=${state.lastSeq}`);
    const balls = Array.isArray(ballsRes) ? ballsRes : (ballsRes.balls || []);
    balls.forEach(upsertBall);
    if (balls.length) {
      state.lastDeliveryAt = new Date();
      updateConnectionMonitor(state.ws && state.ws.readyState === WebSocket.OPEN ? "connected" : "reconnecting");
    }
    state.isOffline = !navigator.onLine;
    renderScoreboard();
    updateFavButton();
    await loadAnalytics(state.selectedInnings);
    await persistOfflineSnapshot();
    updateNetworkUI();
  } catch (err) {
    state.isOffline = true;
    const restored = await restoreOfflineSnapshot();
    updateNetworkUI();
    if (!restored) {
      $("match-title").textContent = "Unable to load match (offline & no cache)";
    }
  }
}

async function searchMatches() {
  const q = ($("match-search-input")?.value || "").trim();
  const st = ($("match-status-filter")?.value || "").trim();
  const params = new URLSearchParams();
  if (q) params.set("q", q);
  if (st) params.set("status", st);
  const qs = params.toString() ? `?${params.toString()}` : "";
  try {
    const matches = await apiFetch(`/api/matches${qs}`);
    const list = $("match-pills-list");
    if (!matches.length) {
      list.innerHTML = `<span class="muted-text" style="margin:0">No matches matched your filter.</span>`;
      return;
    }
    list.innerHTML = matches
      .map(
        (m) => `<button type="button" class="match-pill ${m.id === state.matchId ? "active" : ""}" data-match-id="${escapeHtml(m.id)}">${escapeHtml(m.team_a_short)} vs ${escapeHtml(m.team_b_short)} (${escapeHtml(m.status)})</button>`
      )
      .join("");
    list.querySelectorAll(".match-pill").forEach((btn) => {
      btn.addEventListener("click", async () => {
        if (btn.dataset.matchId === state.matchId) return;
        state.matchId = btn.dataset.matchId;
        state.selectedInnings = null;
        state.balls = [];
        state.lastSeq = 0;
        state.wsHasConnected = false;
        if (state.ws) {
          closeWebSocketCleanly();
        }
        await searchMatches();
        await loadInitialMatch();
        await Promise.all([refreshLeaderboard(), refreshMyPredictions(), loadChatHistory()]);
        connectWebSocket();
      });
    });
    const dir = $("all-matches-directory");
    if (dir) {
      dir.innerHTML = matches
        .map(
          (m) => `<div class="mini-row"><span><strong>${escapeHtml(m.title)}</strong> (${escapeHtml(m.status)})</span><button type="button" class="btn btn-secondary btn-sm dir-open-match" data-match-id="${escapeHtml(m.id)}">Open</button></div>`
        )
        .join("");
      dir.querySelectorAll(".dir-open-match").forEach((b) => {
        b.addEventListener("click", () => {
          const pill = list.querySelector(`.match-pill[data-match-id="${b.dataset.matchId}"]`);
          if (pill) pill.click();
          activateTab("live");
        });
      });
    }
  } catch {
    // ignore
  }
}

function updateFavButton() {
  const btn = $("btn-toggle-fav");
  if (!btn) return;
  const isFav = state.favourites.has(state.matchId);
  btn.textContent = isFav ? "★ Favourited" : "☆ Favourite";
  btn.className = `btn ${isFav ? "btn-primary" : "btn-secondary"} btn-sm`;
}

async function refreshFavourites() {
  if (!state.token) {
    state.favourites.clear();
    updateFavButton();
    if ($("favourites-list")) $("favourites-list").textContent = "Sign in to save favourite matches.";
    return;
  }
  try {
    const favs = await apiFetch("/api/favourites");
    state.favourites = new Set(favs.map((m) => m.id));
    updateFavButton();
    const el = $("favourites-list");
    if (el) {
      el.innerHTML = favs.length
        ? favs
            .map(
              (m) => `<div class="mini-row"><span><strong>${escapeHtml(m.title)}</strong> (${escapeHtml(m.status)})</span><span>${m.runs}/${m.wickets} (${m.overs})</span></div>`
            )
            .join("")
        : `<div class="muted-text">No favourite matches saved yet.</div>`;
    }
  } catch (err) {
    const el = $("favourites-list");
    if (el) el.innerHTML = `<div class="feedback-err">${escapeHtml(err?.message || "Unable to load favourite matches.")}</div>`;
  }
}

async function refreshProfile() {
  const summaryEl = $("profile-summary");
  const formEl = $("profile-form");
  const badgesEl = $("badges-grid");
  if (!state.token) {
    if (summaryEl) summaryEl.textContent = "Sign in to view and customize your profile.";
    if (formEl) formEl.classList.add("hidden");
    if (badgesEl) badgesEl.innerHTML = `<div class="muted-text">Sign in to earn prediction and fan badges.</div>`;
    return;
  }
  try {
    const p = await apiFetch("/api/auth/profile");
    $("profile-role-badge").textContent = p.role.toUpperCase();
    const initials = escapeHtml((p.username || "U").slice(0, 2).toUpperCase());
    const avatarHtml = p.avatar_url
      ? `<img class="profile-avatar" src="${escapeHtml(p.avatar_url)}" alt="Avatar" />`
      : `<div class="profile-avatar">${initials}</div>`;
    summaryEl.innerHTML = `
      <div class="profile-header-box">
        ${avatarHtml}
        <div>
          <div><strong>${escapeHtml(p.username)}</strong> · <span class="muted-text">${escapeHtml(p.email)}</span></div>
          <div class="muted-text" style="margin:2px 0 0">${p.bio ? escapeHtml(p.bio) : "No bio yet."}</div>
          <div style="margin-top:4px;font-size:0.82rem"><strong>${p.total_points}</strong> pts · ${p.predictions_count} predictions · ${p.exact_hits} exact</div>
        </div>
      </div>
    `;
    $("profile-avatar-input").value = p.avatar_url || "";
    $("profile-bio-input").value = p.bio || "";
    formEl.classList.remove("hidden");

    badgesEl.innerHTML = (p.badges || []).length
      ? p.badges
          .map(
            (b) => `<div class="badge-card"><strong>★ ${escapeHtml(b.name)}</strong><span>${escapeHtml(b.description)}</span></div>`
          )
          .join("")
      : `<div class="muted-text">Submit predictions or chat to unlock achievement badges!</div>`;
  } catch (err) {
    const msg = escapeHtml(err?.message || "Unable to load your profile.");
    if (summaryEl) summaryEl.innerHTML = `<div class="feedback-err">${msg}</div>`;
    if (badgesEl) badgesEl.innerHTML = `<div class="feedback-err">${msg}</div>`;
  }
}

async function refreshGlobalLeaderboard() {
  try {
    const res = await apiFetch("/api/leaderboard/global?limit=20&offset=0");
    const tbody = $("global-leaderboard-body");
    if (!tbody) return;
    tbody.innerHTML = (res.items || []).length
      ? res.items
          .map(
            (e) => `
          <tr>
            <td>#${e.rank}</td>
            <td><strong>${escapeHtml(e.username)}</strong></td>
            <td><strong>${e.total_points}</strong></td>
            <td>${e.predictions_count}</td>
            <td>${e.exact_hits}</td>
          </tr>`
          )
          .join("")
      : `<tr><td colspan="5" class="muted-text">No global predictions yet.</td></tr>`;
  } catch (err) {
    const tbody = $("global-leaderboard-body");
    if (tbody) {
      tbody.innerHTML = `<tr><td colspan="5" class="feedback-err">${escapeHtml(err?.message || "Unable to load global leaderboard.")}</td></tr>`;
    }
  }
}

async function loadAnalytics(innings = null) {
  try {
    const qs = innings ? `?innings=${innings}` : "";
    const analytics = await apiFetch(`/api/matches/${state.matchId}/analytics${qs}`);
    state.analytics = analytics;
    state.selectedInnings = analytics.selected_innings;
    renderInningsSwitchers(analytics);
    renderWinProbability(analytics);
    renderRunProgressionChart(analytics);
    renderOverComparisonChart(analytics);
    renderWinProbTimeline(analytics);
    renderMomentumAndPressure(analytics);
    renderRunDistribution(analytics);
    renderTurningPoints(analytics);
    renderPartnershipsAndFow(analytics);
    renderPlayerCards(analytics);
    renderInningsScorecard(analytics.innings_scorecard);
    populatePlayerSelect(analytics);
    renderAiDataContext(analytics);
  } catch {
    // ignore transient analytics error
  }
}

function renderInningsSwitchers(analytics) {
  const targets = [$("analytics-innings-switcher"), $("scorecard-innings-switcher")];
  const html = analytics.available_innings
    .map(
      (inn) => `<button type="button" class="innings-btn ${inn === analytics.selected_innings ? "active" : ""}" data-innings="${inn}">Innings ${inn}</button>`
    )
    .join("");
  targets.forEach((el) => {
    if (!el) return;
    el.innerHTML = html;
    el.querySelectorAll(".innings-btn").forEach((btn) => {
      btn.addEventListener("click", () => loadAnalytics(Number(btn.dataset.innings)));
    });
  });
}

function renderInningsScorecard(sc) {
  if (!sc) return;
  const filterQ = ($("scorecard-filter")?.value || "").trim().toLowerCase();
  const extrasEl = $("scorecard-extras-line");
  if (extrasEl) {
    extrasEl.textContent = `Extras: ${sc.extras_total} · Total: ${sc.runs}/${sc.wickets} (${sc.overs} ov)`;
  }
  const batters = (sc.batters || []).filter((b) => !filterQ || b.name.toLowerCase().includes(filterQ));
  const bowlers = (sc.bowlers || []).filter((bw) => !filterQ || bw.name.toLowerCase().includes(filterQ));

  $("batting-table-body").innerHTML = batters.length
    ? batters
        .map(
          (b) => `
      <tr>
        <td>
          <strong>${escapeHtml(b.name)}${b.on_strike ? " *" : ""}</strong>
          ${b.is_out ? `<div class="muted-text" style="margin:0;font-size:0.75rem">${escapeHtml(b.dismissal || "out")}</div>` : ""}
        </td>
        <td><strong class="tabular">${b.runs}</strong></td>
        <td class="tabular">${b.balls}</td>
        <td class="tabular">${b.fours}</td>
        <td class="tabular">${b.sixes}</td>
        <td class="tabular">${b.strike_rate.toFixed(1)}</td>
      </tr>`
        )
        .join("")
    : `<tr><td colspan="6" class="muted-text">No batting data matching filter.</td></tr>`;

  $("bowling-table-body").innerHTML = bowlers.length
    ? bowlers
        .map(
          (bw) => `
      <tr>
        <td><strong>${escapeHtml(bw.name)}</strong></td>
        <td class="tabular">${escapeHtml(bw.overs)}</td>
        <td class="tabular">${bw.maidens}</td>
        <td class="tabular">${bw.runs}</td>
        <td><strong class="tabular">${bw.wickets}</strong></td>
        <td class="tabular">${bw.economy.toFixed(2)}</td>
        <td class="tabular">${bw.wides}</td>
        <td class="tabular">${bw.noballs}</td>
      </tr>`
        )
        .join("")
    : `<tr><td colspan="8" class="muted-text">No bowling data matching filter.</td></tr>`;
}

function renderWinProbability(analytics) {
  const wp = analytics.win_probability;
  $("win-prob-basis").textContent = `${wp.is_estimate ? "ESTIMATE · " : ""}${wp.basis}`;
  $("win-prob-widget").innerHTML = `
    <div class="win-prob-labels">
      <span style="color:var(--green-bright)">${escapeHtml(wp.batting_team)} ${wp.batting_win_pct.toFixed(1)}%</span>
      <span style="color:var(--blue)">${escapeHtml(wp.bowling_team)} ${wp.bowling_win_pct.toFixed(1)}%</span>
    </div>
    <div class="win-prob-bar" role="img" aria-label="Estimated win probability ${wp.batting_win_pct}% vs ${wp.bowling_win_pct}%">
      <div class="win-prob-bat" style="width:${wp.batting_win_pct}%"></div>
      <div class="win-prob-bowl" style="width:${wp.bowling_win_pct}%"></div>
    </div>
    ${wp.methodology ? `<p class="muted-text" style="margin-top:8px;margin-bottom:0;font-size:0.78rem">${escapeHtml(wp.methodology)}</p>` : ""}
  `;
}

function renderRunProgressionChart(analytics) {
  const pts = analytics.over_progression || [];
  const el = $("run-progression-chart");
  if (!pts.length) {
    el.innerHTML = `<div class="muted-text">No overs bowled yet.</div>`;
    return;
  }
  const w = 480;
  const h = 210;
  const pad = 28;
  const maxRuns = Math.max(...pts.map((p) => p.cumulative_runs), 10);
  const stepX = pts.length > 1 ? (w - pad * 2) / (pts.length - 1) : 0;

  const coords = pts.map((p, idx) => {
    const x = pts.length > 1 ? pad + idx * stepX : w / 2;
    const y = h - pad - (p.cumulative_runs / maxRuns) * (h - pad * 2);
    return { x, y, p };
  });

  const polyline = coords.map((c) => `${c.x.toFixed(1)},${c.y.toFixed(1)}`).join(" ");
  const dots = coords
    .map(
      (c) => `
      <circle cx="${c.x.toFixed(1)}" cy="${c.y.toFixed(1)}" r="${c.p.wickets > 0 ? 5.5 : 4}" fill="${c.p.wickets > 0 ? "#ef4444" : "#22c55e"}">
        <title>Over ${c.p.over_number}: ${c.p.cumulative_runs}/${c.p.cumulative_wickets} (CRR ${c.p.crr})</title>
      </circle>`
    )
    .join("");

  const svgHtml = `
    <svg class="svg-chart" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none">
      <line x1="${pad}" y1="${h - pad}" x2="${w - pad}" y2="${h - pad}" stroke="rgba(148,163,184,0.25)" />
      <line x1="${pad}" y1="${pad}" x2="${pad}" y2="${h - pad}" stroke="rgba(148,163,184,0.25)" />
      ${pts.length > 1 ? `<polyline fill="none" stroke="#10b981" stroke-width="3" points="${polyline}" />` : ""}
      ${dots}
      <text x="${pad}" y="16" fill="#94a3b8" font-size="11">${maxRuns} runs</text>
      <text x="${w - pad - 48}" y="${h - 8}" fill="#94a3b8" font-size="11">Overs 1–${pts[pts.length - 1].over_number}</text>
    </svg>
  `;
  el.innerHTML = svgHtml;
  const miniChart = $("live-mini-chart");
  if (miniChart) miniChart.innerHTML = svgHtml;
}

function renderOverComparisonChart(analytics) {
  const pts = analytics.over_progression || [];
  const el = $("over-comparison-chart");
  if (!pts.length) {
    el.innerHTML = `<div class="muted-text">No overs bowled yet.</div>`;
    return;
  }
  const latest = pts[pts.length - 1];
  $("crr-rrr-badge").textContent = latest.rrr !== null ? `CRR ${latest.crr} · RRR ${latest.rrr}` : `CRR ${latest.crr}`;

  const w = 480;
  const h = 210;
  const pad = 28;
  const maxOverRuns = Math.max(...pts.map((p) => p.runs), 6);
  const slotW = (w - pad * 2) / pts.length;
  const barW = Math.max(10, Math.min(34, slotW * 0.65));

  const bars = pts
    .map((p, idx) => {
      const barH = (p.runs / maxOverRuns) * (h - pad * 2);
      const x = pad + idx * slotW + (slotW - barW) / 2;
      const y = h - pad - barH;
      const fill = p.wickets > 0 ? "#f59e0b" : "#38bdf8";
      return `
        <rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${barW.toFixed(1)}" height="${Math.max(2, barH).toFixed(1)}" rx="4" fill="${fill}">
          <title>Over ${p.over_number}: ${p.runs} runs, ${p.wickets} wkt(s) · CRR ${p.crr}</title>
        </rect>
        <text x="${(x + barW / 2).toFixed(1)}" y="${h - 8}" text-anchor="middle" fill="#94a3b8" font-size="10">${p.over_number}</text>
      `;
    })
    .join("");

  el.innerHTML = `
    <svg class="svg-chart" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none">
      <line x1="${pad}" y1="${h - pad}" x2="${w - pad}" y2="${h - pad}" stroke="rgba(148,163,184,0.25)" />
      ${bars}
      <text x="${pad}" y="16" fill="#94a3b8" font-size="11">Max ${maxOverRuns}/ov</text>
    </svg>
  `;
}

function renderPartnershipsAndFow(analytics) {
  const parts = analytics.partnerships || [];
  $("partnerships-list").innerHTML = parts.length
    ? parts
        .map(
          (p) => `
        <div class="mini-row">
          <span><strong>Wkt ${p.wicket_number}:</strong> ${escapeHtml(p.batters.join(" & "))}${p.active ? " *" : ""}</span>
          <span><strong>${p.runs}</strong> (${p.balls}b)</span>
        </div>`
        )
        .join("")
    : `<div class="muted-text">No partnerships recorded yet.</div>`;

  const fows = analytics.fall_of_wickets || [];
  $("fow-list").innerHTML = fows.length
    ? fows
        .map(
          (f) => `
        <div class="mini-row">
          <span><strong>${escapeHtml(f.score)}</strong> · ${escapeHtml(f.player)} (${escapeHtml(f.over)} ov)</span>
          <span class="muted-text" style="margin:0">${escapeHtml(f.dismissal)}</span>
        </div>`
        )
        .join("")
    : `<div class="muted-text">No wickets fallen in this innings.</div>`;
}

function renderWinProbTimeline(analytics) {
  const el = $("win-prob-timeline-chart");
  if (!el) return;
  const pts = analytics.win_prob_timeline || [];
  if (!pts.length) {
    el.innerHTML = `<div class="muted-text">No overs bowled yet.</div>`;
    return;
  }
  const w = 480;
  const h = 210;
  const pad = 28;
  const stepX = pts.length > 1 ? (w - pad * 2) / (pts.length - 1) : 0;
  const coords = pts.map((p, idx) => {
    const x = pts.length > 1 ? pad + idx * stepX : w / 2;
    const y = h - pad - (p.batting_win_pct / 100.0) * (h - pad * 2);
    return { x, y, p };
  });
  const poly = coords.map((c) => `${c.x.toFixed(1)},${c.y.toFixed(1)}`).join(" ");
  const dots = coords
    .map(
      (c) => `<circle cx="${c.x.toFixed(1)}" cy="${c.y.toFixed(1)}" r="4" fill="#38bdf8"><title>Over ${c.p.over_number}: ${c.p.batting_win_pct}%</title></circle>`
    )
    .join("");
  el.innerHTML = `
    <svg class="svg-chart" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none">
      <line x1="${pad}" y1="${h / 2}" x2="${w - pad}" y2="${h / 2}" stroke="rgba(148,163,184,0.2)" stroke-dasharray="4 4" />
      <line x1="${pad}" y1="${h - pad}" x2="${w - pad}" y2="${h - pad}" stroke="rgba(148,163,184,0.25)" />
      ${pts.length > 1 ? `<polyline fill="none" stroke="#38bdf8" stroke-width="3" points="${poly}" />` : ""}
      ${dots}
      <text x="${pad}" y="16" fill="#94a3b8" font-size="11">100%</text>
      <text x="${pad}" y="${h / 2 - 4}" fill="#94a3b8" font-size="10">50%</text>
    </svg>
  `;
}

function renderMomentumAndPressure(analytics) {
  const badge = $("momentum-trend-badge");
  const cpBox = $("chase-pressure-box");
  const el = $("momentum-chart");
  const mom = analytics.momentum;
  if (badge && mom) {
    badge.textContent = `${mom.trend.toUpperCase()} (${mom.recent_run_rate} RPO)`;
  }
  if (cpBox) {
    const cp = analytics.chase_pressure;
    cpBox.innerHTML = cp
      ? `<div class="mini-row"><span>Chase Pressure: <strong>${escapeHtml(cp.pressure_level)} (${cp.pressure_index}/100)</strong></span><span class="muted-text" style="margin:0">${escapeHtml(cp.explanation)}</span></div>`
      : "";
  }
  if (!el || !mom || !(mom.series || []).length) {
    if (el) el.innerHTML = `<div class="muted-text">No momentum data yet.</div>`;
    return;
  }
  const pts = mom.series;
  const w = 480;
  const h = 180;
  const pad = 26;
  const midY = h / 2;
  const maxAbs = Math.max(...pts.map((p) => Math.abs(p.momentum_delta)), 5);
  const slotW = (w - pad * 2) / pts.length;
  const barW = Math.max(10, Math.min(30, slotW * 0.6));
  const bars = pts
    .map((p, idx) => {
      const mag = (Math.abs(p.momentum_delta) / maxAbs) * (h / 2 - pad);
      const x = pad + idx * slotW + (slotW - barW) / 2;
      const y = p.momentum_delta >= 0 ? midY - mag : midY;
      const fill = p.momentum_delta >= 0 ? "#10b981" : "#ef4444";
      return `<rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${barW.toFixed(1)}" height="${Math.max(2, mag).toFixed(1)}" rx="3" fill="${fill}"><title>Over ${p.over_number}: ${p.runs} runs, ${p.wickets} wkt(s) · Delta ${p.momentum_delta}</title></rect>`;
    })
    .join("");
  el.innerHTML = `
    <svg class="svg-chart" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none">
      <line x1="${pad}" y1="${midY}" x2="${w - pad}" y2="${midY}" stroke="rgba(148,163,184,0.3)" />
      ${bars}
    </svg>
  `;
}

function renderRunDistribution(analytics) {
  const el = $("run-distribution-heatmap");
  const badge = $("boundary-pct-badge");
  const d = analytics.run_distribution;
  if (!el || !d) return;
  if (badge) badge.textContent = `Boundary ${d.boundary_pct}%`;
  const cells = [
    ["Dots", d.dots, ""],
    ["1s", d.ones, d.ones >= 4 ? "heat-warm" : ""],
    ["2s", d.twos, ""],
    ["3s", d.threes, ""],
    ["4s", d.fours, d.fours > 0 ? "heat-warm" : ""],
    ["6s", d.sixes, d.sixes > 0 ? "heat-hot" : ""],
    ["Extras", d.extras_runs, ""],
  ];
  el.innerHTML = cells
    .map(([lbl, val, cls]) => `<div class="heat-cell ${cls}"><strong>${val}</strong><span>${lbl}</span></div>`)
    .join("");
}

function renderTurningPoints(analytics) {
  const el = $("turning-points-list");
  if (!el) return;
  const tps = [...(analytics.turning_points || [])].sort((a, b) => a.seq - b.seq);
  const wi = analytics.wicket_impacts || [];
  const wiByOver = new Map(wi.map((w) => [w.over, w]));
  const totalRuns = analytics.innings_scorecard?.runs || 0;

  const tpRows = tps.map((t) => {
    let why = `Impact ${t.impact_score}/100`;
    let replaySeq = t.seq;
    let replayOver = parseInt(String(t.over).split(".")[0], 10) || 1;
    if (t.event_type === "WICKET") {
      const wInfo = wiByOver.get(t.over);
      why = wInfo
        ? `Wicket #${wInfo.wicket_number} ended ${wInfo.player}'s ${wInfo.runs_scored} (${wInfo.balls_faced}b) stay · Impact ${t.impact_score}`
        : `Breakthrough wicket shifted innings momentum · Impact ${t.impact_score}`;
    } else if (t.event_type === "BIG_OVER") {
      replaySeq = 0;
      why = totalRuns > 0
        ? `High-scoring over accelerated scoring rate (${totalRuns} total runs) · Impact ${t.impact_score}`
        : `Momentum-shifting over · Impact ${t.impact_score}`;
    } else if (t.event_type === "SIX") {
      why = `Boundary six boosted run rate & batting momentum · Impact ${t.impact_score}`;
    }

    return `
      <div class="mini-row story-moment-row">
        <div>
          <div><span class="evt-badge ${t.event_type === "WICKET" ? "evt-wicket" : t.event_type === "SIX" ? "evt-six" : "evt-extra"}">${escapeHtml(t.event_type)}</span> <strong>${escapeHtml(t.over)} ov</strong> · ${escapeHtml(t.description)}</div>
          <div class="muted-text" style="font-size:0.78rem;margin-top:3px">${escapeHtml(why)}</div>
        </div>
        <button type="button" class="btn btn-secondary btn-sm tp-replay-btn" data-tp-seq="${replaySeq}" data-tp-over="${replayOver}">Replay</button>
      </div>`;
  });

  el.innerHTML = tpRows.join("") || `<div class="empty-state">No significant story moments detected yet.</div>`;
  el.querySelectorAll(".tp-replay-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const seq = Number(btn.dataset.tpSeq);
      const ov = Number(btn.dataset.tpOver);
      activateTab("lab");
      document.querySelector('.lab-sub-btn[data-lab="replay"]')?.click();
      await loadReplaySnapshot(null, state.selectedInnings);
      if (seq > 0) {
        await loadReplaySnapshot(seq, labState.replayInnings);
      } else {
        const firstPt = labState.replayTimeline.find((pt) => pt.over_number === ov);
        if (firstPt) await loadReplaySnapshot(firstPt.seq, labState.replayInnings);
      }
    });
  });
}

function populatePlayerSelect(analytics) {
  const selects = [$("player-select"), $("compare-player-a"), $("compare-player-b")];
  if (!analytics || !analytics.innings_scorecard) return;
  const names = new Set();
  (analytics.innings_scorecard.batters || []).forEach((b) => names.add(b.name));
  (analytics.innings_scorecard.bowlers || []).forEach((bw) => names.add(bw.name));
  selects.forEach((select, idx) => {
    if (!select) return;
    const current = select.value;
    const placeholder = idx === 0 ? "Select a player..." : idx === 1 ? "Player A..." : "Player B...";
    const options = [`<option value="">${placeholder}</option>`];
    names.forEach((name) => options.push(`<option value="${escapeHtml(name)}">${escapeHtml(name)}</option>`));
    select.innerHTML = options.join("");
    if (current && names.has(current)) select.value = current;
  });
}

function renderPlayerCards(analytics) {
  const sc = analytics?.innings_scorecard;
  if (!sc) return;
  const roleFilter = $("players-filter-role")?.value || "all";
  const batterCards = roleFilter === "bowlers" ? [] : (sc.batters || []).map(
    (b) => `
    <div class="player-stat-card">
      <h3>${escapeHtml(b.name)}${b.on_strike ? " *" : ""}</h3>
      <div class="tabular"><strong>${b.runs}</strong> (${b.balls}b) · SR ${b.strike_rate.toFixed(1)}</div>
      <div class="player-stat-sub tabular">4s: ${b.fours} · 6s: ${b.sixes}${b.is_out ? " · Out" : " · Not Out"}</div>
    </div>`
  );
  const bowlerCards = roleFilter === "batters" ? [] : (sc.bowlers || []).map(
    (bw) => `
    <div class="player-stat-card">
      <h3>${escapeHtml(bw.name)} (Bowl)</h3>
      <div class="tabular"><strong>${bw.wickets}/${bw.runs}</strong> (${escapeHtml(bw.overs)} ov)</div>
      <div class="player-stat-sub tabular">Econ: ${bw.economy.toFixed(2)} · WD: ${bw.wides} · NB: ${bw.noballs}</div>
    </div>`
  );
  $("player-cards-grid").innerHTML = [...batterCards, ...bowlerCards].join("") || `<div class="muted-text">No player stats yet.</div>`;
}

function renderAiDataContext(analytics) {
  const el = $("ai-data-context");
  if (!el || !analytics || !analytics.innings_scorecard) return;
  const sc = analytics.innings_scorecard;
  const topBat = sc.batters?.length ? [...sc.batters].sort((a, b) => b.runs - a.runs)[0] : null;
  const topBowl = sc.bowlers?.length ? [...sc.bowlers].sort((a, b) => b.wickets - a.wickets || a.runs - b.runs)[0] : null;
  el.innerHTML = `
    <div class="mini-row"><span>Innings ${sc.innings} Score</span><strong class="tabular">${sc.runs}/${sc.wickets} (${sc.overs} ov, RR ${sc.run_rate})</strong></div>
    <div class="mini-row"><span>Top Batter</span><span>${topBat ? `${escapeHtml(topBat.name)} · ${topBat.runs} (${topBat.balls})` : "None yet"}</span></div>
    <div class="mini-row"><span>Leading Bowler</span><span>${topBowl ? `${escapeHtml(topBowl.name)} · ${topBowl.wickets}/${topBowl.runs}` : "None yet"}</span></div>
    <div class="mini-row"><span>Partnerships / FOW</span><span class="tabular">${analytics.partnerships.length} stand(s) · ${analytics.fall_of_wickets.length} wkt(s)</span></div>
  `;
}

async function refreshLeaderboard() {
  try {
    const entries = await apiFetch(`/api/matches/${state.matchId}/leaderboard`);
    $("leaderboard-table-body").innerHTML = entries.length
      ? entries
          .map(
            (e) => `
          <tr>
            <td>#${e.rank}</td>
            <td><strong>${escapeHtml(e.username)}</strong></td>
            <td><strong>${e.total_points}</strong></td>
            <td>${e.predictions_count}</td>
            <td>${e.exact_hits}</td>
            <td>${e.adjacent_hits}</td>
          </tr>`
          )
          .join("")
      : `<tr><td colspan="6" class="muted-text">No predictions scored yet.</td></tr>`;

    $("mini-leaderboard").innerHTML = entries.length
      ? entries
          .slice(0, 4)
          .map((e) => `<div class="mini-row"><span>#${e.rank} ${escapeHtml(e.username)}</span><strong>${e.total_points} pts</strong></div>`)
          .join("")
      : `<div class="muted-text">Be the first to predict an over!</div>`;
  } catch (err) {
    const msg = escapeHtml(err?.message || "Unable to load leaderboard.");
    const tbody = $("leaderboard-table-body");
    const mini = $("mini-leaderboard");
    if (tbody) tbody.innerHTML = `<tr><td colspan="6" class="feedback-err">${msg}</td></tr>`;
    if (mini) mini.innerHTML = `<div class="feedback-err">${msg}</div>`;
  }
}

async function refreshMyPredictions() {
  if (!state.token) {
    $("my-predictions-list").textContent = "Sign in to view your predictions.";
    if ($("profile-predictions-list")) $("profile-predictions-list").textContent = "Sign in to view your prediction history.";
    return;
  }
  try {
    const preds = await apiFetch(`/api/matches/${state.matchId}/predictions`);
    const html = preds.length
      ? preds
          .map(
            (p) => `
          <div class="mini-row">
            <span>Inn ${p.innings ?? 1} · Over ${p.over_number} · <strong>${escapeHtml(p.bucket)}</strong></span>
            <span>${p.points_awarded !== null ? `${p.points_awarded} pts (actual: ${p.actual_runs})` : "Pending"}</span>
          </div>`
          )
          .join("")
      : `<div class="muted-text">No predictions submitted yet.</div>`;
    $("my-predictions-list").innerHTML = html;
    if ($("profile-predictions-list")) $("profile-predictions-list").innerHTML = html;
    preds.forEach((p) => {
      if (p.points_awarded !== null && !state.settledPredIds.has(p.id)) {
        state.settledPredIds.add(p.id);
        if (p.points_awarded > 0) {
          showToast(`pred-${p.id}`, `Over ${p.over_number} prediction settled: +${p.points_awarded} pts!`);
        }
      }
    });
  } catch (err) {
    const msg = escapeHtml(err?.message || "Unable to load your predictions.");
    const listEl = $("my-predictions-list");
    if (listEl) listEl.innerHTML = `<div class="feedback-err">${msg}</div>`;
    if ($("profile-predictions-list")) {
      $("profile-predictions-list").innerHTML = `<div class="feedback-err">${msg}</div>`;
    }
  }
}

function syncMiniChat() {
  const mini = $("live-mini-chat");
  const box = $("chat-messages");
  if (!mini || !box) return;
  const bubbles = Array.from(box.querySelectorAll(".chat-bubble")).slice(-3);
  mini.innerHTML = bubbles.length
    ? bubbles.map((b) => `<div class="mini-row" style="justify-content:flex-start;gap:8px">${b.innerHTML}</div>`).join("")
    : `<div class="muted-text">No fan chat messages yet. Say hello!</div>`;
}

async function loadChatHistory({ isReconnect = false } = {}) {
  const box = $("chat-messages");
  const reqMatchId = state.matchId;
  if (box && box.dataset.matchId !== reqMatchId) {
    box.innerHTML = "";
    box.dataset.matchId = reqMatchId;
  }
  if (box && !isReconnect && !box.querySelector(".chat-bubble")) {
    box.innerHTML = `<div class="muted-text chat-placeholder">Loading fan chat...</div>`;
  }
  try {
    const msgs = await apiFetch(`/api/matches/${reqMatchId}/chat`);
    if (state.matchId !== reqMatchId) return;
    if (box) {
      box.querySelectorAll(".chat-placeholder, .feedback-err").forEach((el) => el.remove());
      msgs.forEach(appendChatBubble);
      // Keep bubbles in deterministic chronological order by message ID
      const bubbles = Array.from(box.querySelectorAll(".chat-bubble"));
      bubbles.sort((a, b) => Number(a.dataset.msgId || 0) - Number(b.dataset.msgId || 0));
      bubbles.forEach((b) => box.appendChild(b));
      if (!bubbles.length) {
        box.innerHTML = `<div class="muted-text chat-placeholder">No fan chat messages yet. Say hello!</div>`;
      }
    }
    syncMiniChat();
  } catch (err) {
    if (state.matchId !== reqMatchId) return;
    const msg = escapeHtml(err?.message || "Unable to load fan chat messages.");
    if (box && !box.querySelector(".chat-bubble")) {
      box.innerHTML = `<div class="feedback-err">${msg}</div>`;
    }
    setFeedback($("chat-msg-feedback"), err?.message || "Unable to load fan chat messages.", true);
  }
}

function appendChatBubble(msg) {
  const box = $("chat-messages");
  if (!box || !msg) return;
  const idStr = String(msg.id ?? "");
  if (idStr) {
    const existing = Array.from(box.querySelectorAll(".chat-bubble")).some(
      (el) => el.dataset.msgId === idStr
    );
    if (existing) return;
  }
  box.querySelectorAll(".chat-placeholder, .feedback-err").forEach((el) => el.remove());
  const div = document.createElement("div");
  div.className = "chat-bubble";
  if (idStr) div.dataset.msgId = idStr;
  div.innerHTML = `<span class="chat-user">${escapeHtml(msg.username)}</span><span>${escapeHtml(msg.message)}</span>`;
  box.appendChild(div);
  box.scrollTop = box.scrollHeight;
  syncMiniChat();
}

function updateConnectionMonitor(status) {
  const pill = $("ws-status");
  const meta = $("ws-monitor-meta");
  if (pill) {
    if (status === "connected") {
      pill.textContent = "Connected";
      pill.className = "ws-pill ws-connected";
    } else if (status === "reconnecting") {
      pill.textContent = "Reconnecting";
      pill.className = "ws-pill ws-connecting";
    } else {
      pill.textContent = "Disconnected";
      pill.className = "ws-pill ws-disconnected";
    }
  }
  if (meta) {
    const timeStr = state.lastDeliveryAt ? state.lastDeliveryAt.toLocaleTimeString() : "—";
    meta.textContent = `Seq #${state.lastSeq} · ${timeStr}`;
  }
}

function closeWebSocketCleanly() {
  if (state.reconnectTimer) {
    clearTimeout(state.reconnectTimer);
    state.reconnectTimer = null;
  }
  if (state.ws) {
    state.ws.onopen = null;
    state.ws.onmessage = null;
    state.ws.onerror = null;
    state.ws.onclose = null;
    try {
      state.ws.close();
    } catch {}
    state.ws = null;
  }
}

function connectWebSocket() {
  closeWebSocketCleanly();
  if (state.isOffline) {
    updateConnectionMonitor("disconnected");
    return;
  }
  updateConnectionMonitor("reconnecting");

  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  const tokenParam = state.token ? `&token=${encodeURIComponent(state.token)}` : "";
  const url = `${proto}//${location.host}/ws?matchId=${encodeURIComponent(state.matchId)}&since=${state.lastSeq}${tokenParam}`;
  const ws = new WebSocket(url);
  state.ws = ws;

  ws.onopen = () => {
    const wasReconnect = Boolean(state.wsHasConnected);
    state.wsHasConnected = true;
    state.reconnectDelay = 1000;
    updateConnectionMonitor("connected");
    setFeedback($("chat-msg-feedback"), "");
    if (wasReconnect) {
      loadChatHistory({ isReconnect: true });
    }
  };

  ws.onerror = () => {
    updateConnectionMonitor("reconnecting");
    setFeedback($("chat-msg-feedback"), "Live connection error. Reconnecting to chat...", true);
  };

  ws.onmessage = async (evt) => {
    let data;
    try {
      data = JSON.parse(evt.data);
    } catch {
      setFeedback($("chat-msg-feedback"), "Received malformed live event from server.", true);
      return;
    }
    if (!data || typeof data !== "object") return;
    if (data.type === "error") {
      const detail = data.detail || "Live server reported a connection error.";
      updateConnectionMonitor("disconnected");
      setFeedback($("chat-msg-feedback"), detail, true);
      return;
    }
    if (data.type === "ball") {
      const isNew = !state.balls.some((b) => b.seq === data.seq);
      upsertBall(data);
      state.lastDeliveryAt = new Date();
      updateConnectionMonitor("connected");
      renderScoreboard();
      if (isNew) {
        evaluateSmartAlerts(data);
      }
      refreshLeaderboard();
      refreshGlobalLeaderboard();
      refreshMyPredictions();
      refreshProfile();
      await loadAnalytics(state.selectedInnings);
      await persistOfflineSnapshot();
    } else if (data.type === "scoreboard" && data.match) {
      state.match = data.match;
      renderScoreboard();
      await loadAnalytics(state.selectedInnings);
      await persistOfflineSnapshot();
    } else if (data.type === "commentary_update") {
      const target = state.balls.find((b) => b.seq === data.seq);
      if (target) {
        target.ai_commentary = data.ai_commentary;
        renderCreaseAndLatest();
        renderCommentary();
      }
    } else if (data.type === "chat" && data.message) {
      appendChatBubble(data.message);
    } else if (data.type === "chat_deleted" && data.id) {
      const el = document.querySelector(`.chat-bubble[data-msg-id="${data.id}"]`);
      if (el) el.remove();
      const box = $("chat-messages");
      if (box && !box.querySelector(".chat-bubble")) {
        box.innerHTML = `<div class="muted-text chat-placeholder">No fan chat messages yet. Say hello!</div>`;
      }
      syncMiniChat();
    }
  };

  ws.onclose = () => {
    state.ws = null;
    if (state.isOffline) {
      updateConnectionMonitor("disconnected");
      return;
    }
    updateConnectionMonitor("reconnecting");
    const delay = state.reconnectDelay;
    state.reconnectDelay = Math.min(state.reconnectDelay * 1.5, 10000);
    state.reconnectTimer = setTimeout(connectWebSocket, delay);
  };
}

// Navigation Tabs
function activateTab(tabName) {
  document.querySelectorAll(".nav-tab").forEach((t) => {
    const active = t.dataset.tab === tabName;
    t.classList.toggle("active", active);
    t.setAttribute("aria-selected", String(active));
  });
  document.querySelectorAll(".tab-panel").forEach((p) => {
    p.classList.toggle("active", p.id === `tab-${tabName}`);
  });
}

document.querySelectorAll(".nav-tab").forEach((btn) => {
  btn.addEventListener("click", () => activateTab(btn.dataset.tab));
  btn.addEventListener("keydown", (e) => {
    const tabs = Array.from(document.querySelectorAll(".nav-tab"));
    const idx = tabs.indexOf(btn);
    if (e.key === "ArrowDown" || e.key === "ArrowRight") {
      e.preventDefault();
      const next = tabs[(idx + 1) % tabs.length];
      next.focus();
      activateTab(next.dataset.tab);
    } else if (e.key === "ArrowUp" || e.key === "ArrowLeft") {
      e.preventDefault();
      const prev = tabs[(idx - 1 + tabs.length) % tabs.length];
      prev.focus();
      activateTab(prev.dataset.tab);
    }
  });
});

(function initSidebarCollapse() {
  const shell = $("app-shell");
  const btn = $("btn-toggle-sidebar");
  if (!shell || !btn) return;
  const saved = localStorage.getItem("kb_sidebar_collapsed") === "1";
  if (saved) {
    shell.classList.add("sidebar-collapsed");
    btn.setAttribute("aria-expanded", "false");
  }
  btn.addEventListener("click", () => {
    const collapsed = shell.classList.toggle("sidebar-collapsed");
    btn.setAttribute("aria-expanded", String(!collapsed));
    localStorage.setItem("kb_sidebar_collapsed", collapsed ? "1" : "0");
  });
})();

document.querySelectorAll("[data-jump]").forEach((btn) => {
  btn.addEventListener("click", () => activateTab(btn.dataset.jump));
});

// Auth Modal
function openAuthModal() {
  $("auth-modal").classList.remove("hidden");
  setFeedback($("auth-feedback"), "");
}

function closeAuthModal() {
  $("auth-modal").classList.add("hidden");
}

$("btn-close-auth").addEventListener("click", closeAuthModal);
document.querySelector(".modal-backdrop").addEventListener("click", closeAuthModal);

$("switch-login").addEventListener("click", () => {
  $("switch-login").classList.add("active");
  $("switch-signup").classList.remove("active");
  $("login-form").classList.remove("hidden");
  $("signup-form").classList.add("hidden");
  $("auth-modal-title").textContent = "Sign In to Krikbuzz Live";
});

$("switch-signup").addEventListener("click", () => {
  $("switch-signup").classList.add("active");
  $("switch-login").classList.remove("active");
  $("signup-form").classList.remove("hidden");
  $("login-form").classList.add("hidden");
  $("auth-modal-title").textContent = "Create Your Account";
});

$("login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const res = await apiFetch("/api/auth/login", {
      method: "POST",
      body: JSON.stringify({
        username: $("login-username").value.trim(),
        password: $("login-password").value,
      }),
    });
    state.token = res.access_token;
    state.user = res.user;
    localStorage.setItem("kb_token", res.access_token);
    localStorage.setItem("kb_user", JSON.stringify(res.user));
    updateAuthUI();
    refreshMyPredictions();
    refreshProfile();
    refreshFavourites();
    closeAuthModal();
  } catch (err) {
    setFeedback($("auth-feedback"), err.message, true);
  }
});

$("signup-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const res = await apiFetch("/api/auth/signup", {
      method: "POST",
      body: JSON.stringify({
        username: $("signup-username").value.trim(),
        email: $("signup-email").value.trim(),
        password: $("signup-password").value,
        role: "fan",
      }),
    });
    state.token = res.access_token;
    state.user = res.user;
    localStorage.setItem("kb_token", res.access_token);
    localStorage.setItem("kb_user", JSON.stringify(res.user));
    updateAuthUI();
    refreshMyPredictions();
    refreshProfile();
    refreshFavourites();
    closeAuthModal();
  } catch (err) {
    setFeedback($("auth-feedback"), err.message, true);
  }
});

// Predictions
async function submitPrediction(overNumber, bucket, feedbackEl) {
  if (!state.token) {
    openAuthModal();
    return;
  }
  try {
    await apiFetch(`/api/matches/${state.matchId}/predictions`, {
      method: "POST",
      body: JSON.stringify({ over_number: Number(overNumber), bucket }),
    });
    setFeedback(feedbackEl, `Prediction locked: Over ${overNumber} (${bucket})`);
    refreshMyPredictions();
    refreshLeaderboard();
  } catch (err) {
    setFeedback(feedbackEl, err.message, true);
  }
}

document.querySelectorAll("#quick-pred-buckets .bucket-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    const m = state.match;
    const overNum = m ? (m.current_over_started ? m.current_over_number + 1 : m.current_over_number) : 2;
    submitPrediction(overNum, btn.dataset.bucket, $("quick-pred-msg"));
  });
});

$("prediction-form").addEventListener("submit", (e) => {
  e.preventDefault();
  submitPrediction($("pred-over-input").value, $("pred-bucket-input").value, $("pred-form-msg"));
});

$("btn-refresh-lb").addEventListener("click", refreshLeaderboard);

// Chat
$("chat-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!state.token) {
    openAuthModal();
    return;
  }
  const input = $("chat-input");
  const text = input.value.trim();
  if (!text) return;
  try {
    await apiFetch(`/api/matches/${state.matchId}/chat`, {
      method: "POST",
      body: JSON.stringify({ message: text }),
    });
    input.value = "";
    setFeedback($("chat-msg-feedback"), "");
  } catch (err) {
    setFeedback($("chat-msg-feedback"), err.message, true);
  }
});

function aiSourceLabel(source) {
  return source === "gemini_match_data" ? "Gemini AI (Grounded)" : "Match Data (Fallback)";
}

function formatAskSnapshotMeta(res) {
  const parts = [];
  if (typeof res?.snapshot_seq === "number") {
    parts.push(`Seq #${res.snapshot_seq}`);
  }
  if (res?.snapshot_at) {
    const dt = new Date(res.snapshot_at);
    if (!Number.isNaN(dt.getTime())) {
      parts.push(dt.toLocaleTimeString());
    }
  }
  return parts.join(" · ");
}

// Ask the Match & AI Insights
$("btn-gen-tactical")?.addEventListener("click", async () => {
  const out = $("ai-tactical-output");
  if (!out) return;
  out.className = "";
  out.innerHTML = `<div class="muted-text">Analyzing match tactics...</div>`;
  try {
    const res = await apiFetch(`/api/matches/${state.matchId}/ai-tactical`, { method: "POST" });
    out.innerHTML = `
      <div style="margin-bottom:8px"><span class="pill-subtle">${escapeHtml(aiSourceLabel(res.source))}</span></div>
      <div><strong>${escapeHtml(res.situation_analysis)}</strong></div>
      <div class="ai-note" style="margin-top:8px">Turning Point: ${escapeHtml(res.turning_point_explanation)}</div>
      <ul style="margin:8px 0 0 18px;font-size:0.84rem">
        ${(res.tactical_recommendations || []).map((r) => `<li style="margin-bottom:4px">${escapeHtml(r)}</li>`).join("")}
      </ul>
      ${res.post_match_report ? `<div class="ai-note" style="margin-top:8px">${escapeHtml(res.post_match_report)}</div>` : ""}
    `;
  } catch (err) {
    out.innerHTML = `<div class="feedback-err">${escapeHtml(err.message)}</div>`;
  }
});

$("player-compare-form")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  const pa = $("compare-player-a").value;
  const pb = $("compare-player-b").value;
  const out = $("ai-compare-output");
  if (!pa || !pb || !out) return;
  out.className = "mt-12";
  out.innerHTML = `<div class="muted-text">Comparing ${escapeHtml(pa)} vs ${escapeHtml(pb)}...</div>`;
  try {
    const res = await apiFetch(`/api/matches/${state.matchId}/ai-compare`, {
      method: "POST",
      body: JSON.stringify({ player_a: pa, player_b: pb }),
    });
    out.innerHTML = `
      <div class="latest-ball-box">
        <div><strong>${escapeHtml(res.player_a)} vs ${escapeHtml(res.player_b)}</strong> <span class="pill-subtle">${escapeHtml(aiSourceLabel(res.source))}</span></div>
        <div class="ai-note">${escapeHtml(res.comparison)}</div>
      </div>
    `;
  } catch (err) {
    out.innerHTML = `<div class="feedback-err">${escapeHtml(err.message)}</div>`;
  }
});

$("btn-gen-summary").addEventListener("click", async () => {
  const out = $("ai-summary-output");
  out.className = "";
  out.innerHTML = `<div class="muted-text">Generating grounded match summary...</div>`;
  try {
    const res = await apiFetch(`/api/matches/${state.matchId}/ai-summary`, { method: "POST" });
    out.innerHTML = `
      <div style="margin-bottom:8px"><span class="pill-subtle">${escapeHtml(aiSourceLabel(res.source))}</span></div>
      <div><strong>${escapeHtml(res.summary)}</strong></div>
      <div class="ai-note" style="margin-top:8px">${escapeHtml(res.match_situation)}</div>
      <div style="margin-top:10px;font-size:0.84rem"><strong>Top 3 Highlights:</strong></div>
      <ol style="margin:6px 0 0 18px;font-size:0.85rem">
        ${(res.highlights || []).map((h) => `<li style="margin-bottom:4px">${escapeHtml(h)}</li>`).join("")}
      </ol>
      <ul style="margin:8px 0 0 18px;font-size:0.82rem;color:var(--text-muted)">
        ${(res.key_insights || []).map((k) => `<li>${escapeHtml(k)}</li>`).join("")}
      </ul>
    `;
  } catch (err) {
    out.innerHTML = `<div class="feedback-err">${escapeHtml(err.message)}</div>`;
  }
});

$("player-analysis-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const name = $("player-select").value;
  if (!name) return;
  const role = $("player-role-select").value;
  const out = $("ai-player-output");
  out.className = "mt-12";
  out.innerHTML = `<div class="muted-text">Analyzing ${escapeHtml(name)}...</div>`;
  try {
    const res = await apiFetch(`/api/matches/${state.matchId}/ai-player-analysis`, {
      method: "POST",
      body: JSON.stringify({ player_name: name, role }),
    });
    const batLine = res.batting
      ? `Batting: ${res.batting.runs} (${res.batting.balls}b), SR ${res.batting.strike_rate}, 4s:${res.batting.fours}, 6s:${res.batting.sixes}`
      : "";
    const bowlLine = res.bowling
      ? `Bowling: ${res.bowling.wickets}/${res.bowling.runs} (${res.bowling.overs} ov), Econ ${res.bowling.economy}`
      : "";
    out.innerHTML = `
      <div class="latest-ball-box">
        <div><strong>${escapeHtml(res.player_name)}</strong> <span class="pill-subtle">${escapeHtml(res.role)}</span> <span class="pill-subtle">${escapeHtml(aiSourceLabel(res.source))}</span></div>
        ${batLine ? `<div class="muted-text tabular" style="margin:4px 0 0">${escapeHtml(batLine)}</div>` : ""}
        ${bowlLine ? `<div class="muted-text tabular" style="margin:2px 0 0">${escapeHtml(bowlLine)}</div>` : ""}
        <div class="ai-note">${escapeHtml(res.analysis)}</div>
      </div>
    `;
  } catch (err) {
    out.innerHTML = `<div class="feedback-err">${escapeHtml(err.message)}</div>`;
  }
});

async function submitAsk(question) {
  const hist = $("ask-history");
  if (hist.querySelector(".muted-text")) {
    hist.innerHTML = "";
  }
  const pending = document.createElement("div");
  pending.className = "ask-item muted-text";
  pending.textContent = `Checking match database for: "${question}"...`;
  hist.prepend(pending);
  try {
    const res = await apiFetch(`/api/matches/${state.matchId}/ask`, {
      method: "POST",
      body: JSON.stringify({ question }),
    });
    pending.className = "ask-item";
    const snapMeta = formatAskSnapshotMeta(res);
    pending.innerHTML = `
      <div class="ask-q">Q: ${escapeHtml(question)} <span class="pill-subtle">${escapeHtml(aiSourceLabel(res.source))}</span>${snapMeta ? ` <span class="pill-subtle">${escapeHtml(snapMeta)}</span>` : ""}</div>
      <div>${escapeHtml(res.answer)}</div>
      ${res.answered === false ? `<div class="muted-text" style="margin-top:4px;font-size:0.75rem">Out of scope for stored match data</div>` : ""}
    `;
    // Only speak grounded, answered responses — never fabricate or speak unsupported answers.
    if (state.voiceSpeakEnabled && res.grounded === true && res.answered === true && res.answer) {
      speakGroundedAnswer(res.answer);
    }
  } catch (err) {
    pending.className = "ask-item feedback-err";
    pending.textContent = err.message;
  }
}

$("ask-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const q = $("ask-input").value.trim();
  if (!q) return;
  $("ask-input").value = "";
  submitAsk(q);
});

$("live-ask-form")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  const input = $("live-ask-input");
  const ansBox = $("live-ask-answer");
  const q = input.value.trim();
  if (!q || !ansBox) return;
  ansBox.classList.remove("hidden");
  ansBox.textContent = "Checking match database...";
  try {
    const res = await apiFetch(`/api/matches/${state.matchId}/ask`, {
      method: "POST",
      body: JSON.stringify({ question: q }),
    });
    const snapMeta = formatAskSnapshotMeta(res);
    ansBox.innerHTML = `<strong>${escapeHtml(aiSourceLabel(res.source))}${snapMeta ? ` (${escapeHtml(snapMeta)})` : ""}:</strong> ${escapeHtml(res.answer)}`;
    input.value = "";
  } catch (err) {
    ansBox.textContent = err.message;
  }
});

document.querySelectorAll(".prompt-chip").forEach((chip) => {
  chip.addEventListener("click", () => submitAsk(chip.dataset.q));
});

// Optional Voice Ask the Match (browser SpeechRecognition + SpeechSynthesis)
function speakGroundedAnswer(text) {
  if (typeof window === "undefined" || !("speechSynthesis" in window)) return;
  try {
    window.speechSynthesis.cancel();
    const utter = new SpeechSynthesisUtterance(String(text));
    utter.lang = "en-US";
    window.speechSynthesis.speak(utter);
  } catch {
    // Gracefully ignore synthesis errors
  }
}

function updateVoiceSpeakUI() {
  const btn = $("btn-voice-speak");
  if (!btn) return;
  if (typeof window === "undefined" || !("speechSynthesis" in window)) {
    btn.classList.add("hidden");
    return;
  }
  btn.setAttribute("aria-pressed", String(state.voiceSpeakEnabled));
  btn.textContent = state.voiceSpeakEnabled ? "Read: On" : "Read: Off";
}

$("btn-voice-speak")?.addEventListener("click", () => {
  state.voiceSpeakEnabled = !state.voiceSpeakEnabled;
  localStorage.setItem("kb_voice_speak", String(state.voiceSpeakEnabled));
  if (!state.voiceSpeakEnabled && typeof window !== "undefined" && "speechSynthesis" in window) {
    window.speechSynthesis.cancel();
  }
  updateVoiceSpeakUI();
});

(() => {
  const micBtn = $("btn-voice-ask");
  const statusEl = $("voice-ask-status");
  if (!micBtn) return;
  const SpeechRec = typeof window !== "undefined" ? (window.SpeechRecognition || window.webkitSpeechRecognition) : null;
  if (!SpeechRec) {
    micBtn.disabled = true;
    micBtn.title = "Voice input is not supported in this browser.";
    if (statusEl) statusEl.textContent = "Voice input unavailable in this browser; type your question above.";
    return;
  }
  let recognition = null;
  let listening = false;

  micBtn.addEventListener("click", () => {
    if (listening && recognition) {
      try { recognition.stop(); } catch {}
      return;
    }
    try {
      recognition = new SpeechRec();
      recognition.lang = "en-US";
      recognition.interimResults = false;
      recognition.maxAlternatives = 1;
      listening = true;
      micBtn.setAttribute("aria-pressed", "true");
      micBtn.textContent = "Listening...";
      if (statusEl) statusEl.textContent = "Listening for your cricket question...";

      recognition.onresult = (event) => {
        const transcript = event?.results?.[0]?.[0]?.transcript?.trim() || "";
        if (!transcript) {
          if (statusEl) statusEl.textContent = "No speech detected. Please try again.";
          return;
        }
        const input = $("ask-input");
        if (input) input.value = transcript;
        if (statusEl) statusEl.textContent = `Recognized: "${transcript}"`;
        submitAsk(transcript);
      };
      recognition.onerror = () => {
        if (statusEl) statusEl.textContent = "Microphone unavailable or permission denied; please type your question.";
      };
      recognition.onend = () => {
        listening = false;
        micBtn.setAttribute("aria-pressed", "false");
        micBtn.textContent = "Mic";
      };
      recognition.start();
    } catch {
      listening = false;
      micBtn.setAttribute("aria-pressed", "false");
      micBtn.textContent = "Mic";
      if (statusEl) statusEl.textContent = "Could not start voice input; please type your question.";
    }
  });
})();

// Admin Simulator Controls
async function triggerSimulate(payload) {
  try {
    const res = await apiFetch(`/api/matches/${state.matchId}/simulate`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
    if (res.status === "match_reset") {
      await loadInitialMatch();
      await refreshLeaderboard();
      await refreshMyPredictions();
    } else if (res.match) {
      $("sim-state-label").textContent = res.simulator_running ? "Simulator: Auto-Playing" : "Simulator: Stopped";
    }
  } catch (err) {
    showToast(null, err.message, true);
  }
}

$("btn-sim-step").addEventListener("click", () => triggerSimulate({ action: "step" }));
$("btn-sim-start").addEventListener("click", () => triggerSimulate({ action: "start", interval_seconds: 3.0 }));
$("btn-sim-stop").addEventListener("click", () => triggerSimulate({ action: "stop" }));
$("btn-sim-reset").addEventListener("click", () => triggerSimulate({ action: "reset" }));

$("custom-ball-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const extraType = $("custom-extra").value || null;
  triggerSimulate({
    action: "custom",
    runs_off_bat: Number($("custom-runs").value),
    extra_type: extraType,
    extras: extraType === "wide" || extraType === "noball" ? 1 : 0,
    is_wicket: $("custom-wicket").checked,
    commentary: $("custom-commentary").value.trim() || null,
  });
  $("custom-commentary").value = "";
  $("custom-wicket").checked = false;
});

$("btn-refresh-global-lb")?.addEventListener("click", refreshGlobalLeaderboard);
$("scorecard-filter")?.addEventListener("input", () => {
  if (state.analytics?.innings_scorecard) renderInningsScorecard(state.analytics.innings_scorecard);
});
$("players-filter-role")?.addEventListener("change", () => {
  if (state.analytics) renderPlayerCards(state.analytics);
});
$("btn-search-matches")?.addEventListener("click", searchMatches);
$("match-status-filter")?.addEventListener("change", searchMatches);
$("btn-toggle-fav")?.addEventListener("click", async () => {
  if (!state.token) {
    openAuthModal();
    return;
  }
  try {
    if (state.favourites.has(state.matchId)) {
      await apiFetch(`/api/matches/${state.matchId}/favourite`, { method: "DELETE" });
      showToast(null, "Removed from favourites.");
    } else {
      await apiFetch(`/api/matches/${state.matchId}/favourite`, { method: "POST" });
      showToast(null, "Added to favourites!");
    }
    await refreshFavourites();
  } catch (err) {
    showToast(null, err.message, true);
  }
});

$("profile-form")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await apiFetch("/api/auth/profile", {
      method: "PATCH",
      body: JSON.stringify({
        avatar_url: $("profile-avatar-input").value.trim(),
        bio: $("profile-bio-input").value.trim(),
      }),
    });
    setFeedback($("profile-feedback"), "Profile updated!");
    await refreshProfile();
  } catch (err) {
    setFeedback($("profile-feedback"), err.message, true);
  }
});

// Online / Offline & PWA Lifecycle
window.addEventListener("online", async () => {
  state.isOffline = false;
  updateNetworkUI();
  showToast(null, "Back online! Syncing latest scorecard...");
  await loadInitialMatch();
  if (!state.ws || state.ws.readyState !== WebSocket.OPEN) {
    connectWebSocket();
  }
});

window.addEventListener("offline", () => {
  state.isOffline = true;
  closeWebSocketCleanly();
  updateConnectionMonitor("disconnected");
  updateNetworkUI();
});

window.addEventListener("pagehide", closeWebSocketCleanly);
window.addEventListener("beforeunload", closeWebSocketCleanly);

$("btn-mute-alerts")?.addEventListener("click", () => {
  state.alertsMuted = !state.alertsMuted;
  localStorage.setItem("kb_alerts_muted", String(state.alertsMuted));
  updateMuteAlertsUI();
  updateWicketPushUI();
});

$("btn-wicket-alerts")?.addEventListener("click", async () => {
  if (typeof window === "undefined" || !("Notification" in window)) return;
  if (Notification.permission === "granted") {
    state.wicketPushEnabled = !state.wicketPushEnabled;
    localStorage.setItem("kb_wicket_push_enabled", String(state.wicketPushEnabled));
    updateWicketPushUI();
    return;
  }
  if (Notification.permission === "default") {
    try {
      const perm = await Notification.requestPermission();
      state.wicketPushEnabled = perm === "granted";
      localStorage.setItem("kb_wicket_push_enabled", String(state.wicketPushEnabled));
    } catch {
      state.wicketPushEnabled = false;
    }
    updateWicketPushUI();
  }
});

window.addEventListener("beforeinstallprompt", (e) => {
  e.preventDefault();
  state.deferredInstallPrompt = e;
  $("btn-install-pwa")?.classList.remove("hidden");
});

$("btn-install-pwa")?.addEventListener("click", async () => {
  if (!state.deferredInstallPrompt) return;
  state.deferredInstallPrompt.prompt();
  await state.deferredInstallPrompt.userChoice;
  state.deferredInstallPrompt = null;
  $("btn-install-pwa")?.classList.add("hidden");
});

function registerServiceWorker() {
  if (!("serviceWorker" in navigator)) return;
  navigator.serviceWorker
    .register("/sw.js")
    .then((reg) => {
      reg.addEventListener("updatefound", () => {
        const nw = reg.installing;
        if (!nw) return;
        nw.addEventListener("statechange", () => {
          if (nw.state === "installed" && navigator.serviceWorker.controller) {
            $("sw-update-banner")?.classList.remove("hidden");
            $("btn-sw-reload")?.addEventListener("click", () => {
              nw.postMessage({ type: "SKIP_WAITING" });
            });
          }
        });
      });
    })
    .catch(() => {});

  let refreshing = false;
  navigator.serviceWorker.addEventListener("controllerchange", () => {
    if (!refreshing) {
      refreshing = true;
      window.location.reload();
    }
  });
}

// Boot
(async function init() {
  registerServiceWorker();
  updateNetworkUI();
  updateMuteAlertsUI();
  updateWicketPushUI();
  updateVoiceSpeakUI();
  updateConnectionMonitor("reconnecting");
  if (!state.isOffline) {
    try {
      const me = await apiFetch("/api/auth/me");
      state.user = me;
      localStorage.setItem("kb_user", JSON.stringify(me));
    } catch {
      return;
    }
  }
  updateAuthUI();
  await searchMatches();
  await loadInitialMatch();
  await Promise.all([
    refreshLeaderboard(),
    refreshGlobalLeaderboard(),
    refreshMyPredictions(),
    refreshProfile(),
    refreshFavourites(),
    loadChatHistory(),
  ]);
  connectWebSocket();
})();

// --- Krikbuzz Match Intelligence Lab ---
const labState = {
  replayTimer: null,
  replayInnings: null,
  replayTimeline: [],
  replayIdx: 0,
};

function stopReplayTimer() {
  if (labState.replayTimer) {
    clearInterval(labState.replayTimer);
    labState.replayTimer = null;
  }
}

document.querySelectorAll(".lab-sub-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".lab-sub-btn").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    const target = btn.dataset.lab;
    document.querySelectorAll(".lab-subpanel").forEach((p) => {
      p.classList.toggle("hidden", p.id !== `lab-panel-${target}`);
    });
    if (target === "replay") loadReplaySnapshot();
    if (target === "whatif") populateWhatIfDeliveries();
    if (target === "battles") loadPlayerBattles();
  });
});

function populateWhatIfDeliveries() {
  const sel = $("whatif-override-seq");
  if (!sel) return;
  const current = sel.value;
  const opts = [`<option value="">None — Use Run/Wicket Deltas Below</option>`];
  (state.balls || []).forEach((b) => {
    const out = b.is_wicket ? "WKT" : `${b.runs_off_bat + b.extras}r`;
    opts.push(
      `<option value="${b.seq}">Seq #${b.seq} (${escapeHtml(b.over_display)}) · ${escapeHtml(b.bowler)} to ${escapeHtml(b.striker)} -> ${out}</option>`
    );
  });
  sel.innerHTML = opts.join("");
  if (current) sel.value = current;
}

document.querySelector('.nav-tab[data-tab="lab"]')?.addEventListener("click", () => {
  loadReplaySnapshot();
});

async function loadReplaySnapshot(seq = null, innings = labState.replayInnings) {
  try {
    const params = new URLSearchParams();
    if (seq !== null) params.set("seq", String(seq));
    if (innings !== null) params.set("innings", String(innings));
    const qs = params.toString() ? `?${params.toString()}` : "";
    const snap = await apiFetch(`/api/matches/${state.matchId}/lab/replay${qs}`);
    labState.replayInnings = snap.selected_innings;
    labState.replayTimeline = snap.timeline || [];

    const innWrap = $("lab-replay-innings");
    if (innWrap) {
      innWrap.innerHTML = snap.available_innings
        .map((inn) => `<button type="button" class="innings-btn ${inn === snap.selected_innings ? "active" : ""}" data-r-inn="${inn}">Innings ${inn}</button>`)
        .join("");
      innWrap.querySelectorAll("button").forEach((b) => {
        b.addEventListener("click", () => {
          stopReplayTimer();
          loadReplaySnapshot(null, Number(b.dataset.rInn));
        });
      });
    }

    const slider = $("replay-slider");
    if (slider) {
      slider.min = "0";
      slider.max = String(Math.max(0, labState.replayTimeline.length - 1));
      const idx = labState.replayTimeline.findIndex((t) => t.seq === snap.current_seq);
      labState.replayIdx = idx >= 0 ? idx : Math.max(0, labState.replayTimeline.length - 1);
      slider.value = String(labState.replayIdx);
    }

    const st = snap.state;
    const latest = (st.recent_balls || [])[0];
    $("replay-scoreboard-view").innerHTML = `
      <div style="display:flex;justify-content:space-between;flex-wrap:wrap;gap:10px">
        <div><strong>${escapeHtml(st.batting_team)}</strong> · <span class="tabular" style="font-size:1.35rem;font-weight:800">${st.runs}/${st.wickets}</span> <span class="tabular">(${st.overs} ov)</span></div>
        <div class="tabular">CRR: <strong>${st.run_rate.toFixed(2)}</strong> · Extras: <strong>${st.extras_total}</strong> · Replay Seq #<strong>${snap.current_seq}</strong></div>
      </div>
      ${latest ? `<div class="ai-note" style="margin-top:8px"><strong>${escapeHtml(latest.over_display)}</strong> · ${escapeHtml(latest.bowler)} to ${escapeHtml(latest.striker)}: ${escapeHtml(latest.commentary)}</div>` : `<div class="muted-text" style="margin-top:6px">No deliveries at this point.</div>`}
    `;

    const strip = $("replay-timeline-strip");
    if (strip) {
      strip.innerHTML = labState.replayTimeline
        .slice(-16)
        .map((pt) => `<button type="button" class="ball-chip ${pt.seq === snap.current_seq ? "ball-latest" : ""} ${pt.is_wicket ? "ball-W" : ""}" data-r-seq="${pt.seq}" title="Seq ${pt.seq} (${pt.over_display})">${escapeHtml(pt.label)}</button>`)
        .join("");
      strip.querySelectorAll("button").forEach((b) => {
        b.addEventListener("click", () => {
          stopReplayTimer();
          loadReplaySnapshot(Number(b.dataset.rSeq), labState.replayInnings);
        });
      });
    }

    const overSel = $("replay-jump-over");
    if (overSel) {
      const overs = [...new Set(labState.replayTimeline.map((pt) => pt.over_number))].sort((a, b) => a - b);
      const curPt = labState.replayTimeline.find((pt) => pt.seq === snap.current_seq);
      overSel.innerHTML = [`<option value="">Jump to Over...</option>`, ...overs.map((ov) => `<option value="${ov}">Over ${ov}</option>`)].join("");
      if (curPt) overSel.value = String(curPt.over_number);
    }
  } catch (err) {
    $("replay-scoreboard-view").innerHTML = `<div class="feedback-err">${escapeHtml(err.message)}</div>`;
  }
}

$("replay-slider")?.addEventListener("input", (e) => {
  stopReplayTimer();
  const idx = Number(e.target.value);
  const pt = labState.replayTimeline[idx];
  if (pt) loadReplaySnapshot(pt.seq, labState.replayInnings);
});

$("btn-replay-jump")?.addEventListener("click", () => {
  stopReplayTimer();
  const val = Number($("replay-jump-seq").value);
  if (val >= 0) loadReplaySnapshot(val, labState.replayInnings);
});

$("replay-jump-over")?.addEventListener("change", (e) => {
  stopReplayTimer();
  const ov = Number(e.target.value);
  if (!ov) return;
  const pt = labState.replayTimeline.find((t) => t.over_number === ov);
  if (pt) loadReplaySnapshot(pt.seq, labState.replayInnings);
});

$("btn-replay-pause")?.addEventListener("click", stopReplayTimer);

$("btn-replay-play")?.addEventListener("click", async () => {
  stopReplayTimer();
  if (!labState.replayTimeline.length) await loadReplaySnapshot();
  if (!labState.replayTimeline.length) return;
  if (labState.replayIdx >= labState.replayTimeline.length - 1) {
    labState.replayIdx = 0;
  }
  const speed = Number($("replay-speed")?.value || "1");
  const intervalMs = Math.max(250, Math.round(1200 / speed));
  labState.replayTimer = setInterval(() => {
    if (labState.replayIdx >= labState.replayTimeline.length - 1) {
      stopReplayTimer();
      return;
    }
    labState.replayIdx += 1;
    const pt = labState.replayTimeline[labState.replayIdx];
    if (pt) loadReplaySnapshot(pt.seq, labState.replayInnings);
  }, intervalMs);
});

$("whatif-form")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  const out = $("whatif-result");
  out.className = "";
  out.innerHTML = `<div class="muted-text">Running What-If scenario...</div>`;
  const baseRaw = $("whatif-base-seq").value.trim();
  const overrideSeqRaw = $("whatif-override-seq")?.value || "";
  const overrideOutcomeRaw = $("whatif-override-outcome")?.value || "";
  const payload = {
    base_seq: baseRaw ? Number(baseRaw) : null,
    hypothetical_runs: Number($("whatif-runs").value),
    hypothetical_wickets: Number($("whatif-wickets").value),
    hypothetical_overs: Number($("whatif-overs").value),
  };
  if (overrideSeqRaw && overrideOutcomeRaw) {
    payload.override_seq = Number(overrideSeqRaw);
    payload.override_outcome = overrideOutcomeRaw;
  }
  try {
    const res = await apiFetch(`/api/matches/${state.matchId}/lab/what-if`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
    out.innerHTML = `
      <div class="grid-2">
        <div class="latest-ball-box">
          <div class="pill-subtle" style="margin-bottom:6px">Actual (Seq #${res.base_seq})</div>
          <div class="tabular"><strong>${res.actual.runs}/${res.actual.wickets}</strong> (${res.actual.overs} ov)</div>
          <div class="muted-text tabular">CRR ${res.actual.run_rate} · Win Est ${res.actual.batting_win_pct}%</div>
          ${res.actual.runs_needed !== null ? `<div class="muted-text tabular">Need ${res.actual.runs_needed} (RRR ${res.actual.required_run_rate ?? "-"})</div>` : ""}
        </div>
        <div class="latest-ball-box" style="border-color:rgba(16,185,129,0.5)">
          <div class="pill-accent" style="margin-bottom:6px">Simulated Estimate</div>
          <div class="tabular"><strong>${res.simulated.runs}/${res.simulated.wickets}</strong> (${res.simulated.overs} ov)</div>
          <div class="muted-text tabular">CRR ${res.simulated.run_rate} · Win Est ${res.simulated.batting_win_pct}%</div>
          ${res.simulated.runs_needed !== null ? `<div class="muted-text tabular">Need ${res.simulated.runs_needed} (RRR ${res.simulated.required_run_rate ?? "-"})</div>` : ""}
        </div>
      </div>
      <ul style="margin:10px 0 0 18px;font-size:0.78rem;color:var(--text-muted)">
        ${(res.assumptions || []).map((a) => `<li>${escapeHtml(a)}</li>`).join("")}
      </ul>
    `;
  } catch (err) {
    out.innerHTML = `<div class="feedback-err">${escapeHtml(err.message)}</div>`;
  }
});

async function loadPlayerBattles() {
  try {
    const scope = $("battle-scope-filter")?.value || "match";
    const bat = $("battle-batter-filter")?.value || "";
    const bowl = $("battle-bowler-filter")?.value || "";
    const params = new URLSearchParams();
    params.set("scope", scope);
    if (bat) params.set("batter", bat);
    if (bowl) params.set("bowler", bowl);
    const qs = params.toString() ? `?${params.toString()}` : "";
    const res = await apiFetch(`/api/matches/${state.matchId}/lab/battles${qs}`);
    $("battle-historical-note").textContent = `${res.historical_note} (Sample: ${res.sample_matches_count || 1} match${(res.sample_matches_count || 1) === 1 ? "" : "es"})`;

    const batSel = $("battle-batter-filter");
    const bowlSel = $("battle-bowler-filter");
    if (batSel && batSel.options.length <= 1) {
      res.batters.forEach((n) => batSel.add(new Option(n, n)));
    }
    if (bowlSel && bowlSel.options.length <= 1) {
      res.bowlers.forEach((n) => bowlSel.add(new Option(n, n)));
    }

    $("battles-table-body").innerHTML = (res.battles || []).length
      ? res.battles
          .map(
            (r) => `
          <tr>
            <td><strong>${escapeHtml(r.batter)}</strong></td>
            <td>${escapeHtml(r.bowler)}</td>
            <td class="tabular">${r.balls}</td>
            <td class="tabular"><strong>${r.runs}</strong></td>
            <td class="tabular">${r.dots}</td>
            <td class="tabular">${r.fours}</td>
            <td class="tabular">${r.sixes}</td>
            <td class="tabular">${r.wickets}</td>
            <td class="tabular">${r.strike_rate.toFixed(1)}</td>
            <td class="tabular">${r.bowler_economy.toFixed(2)}</td>
          </tr>`
          )
          .join("")
      : `<tr><td colspan="10" class="muted-text">No batter-vs-bowler deliveries match this filter.</td></tr>`;
  } catch {
    // ignore
  }
}

$("btn-load-battles")?.addEventListener("click", loadPlayerBattles);
$("battle-scope-filter")?.addEventListener("change", loadPlayerBattles);

$("historical-player-form")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  const out = $("historical-player-output");
  const name = $("historical-player-input")?.value.trim() || "";
  if (!name) return;
  out.className = "mt-12";
  out.innerHTML = `<div class="muted-text">Loading persisted player intelligence...</div>`;
  try {
    const d = await apiFetch(`/api/players/${encodeURIComponent(name)}/intelligence`);
    const batLine = d.total_bat_balls || d.total_bat_runs
      ? `${d.total_bat_runs} runs (${d.total_bat_balls}b) · SR ${d.career_strike_rate}`
      : "No batting innings recorded";
    const bowlLine = d.total_bowl_runs || d.total_bowl_wickets || (d.match_trends || []).some((t) => t.bowl_overs !== "0.0")
      ? `${d.total_bowl_wickets} wkts / ${d.total_bowl_runs} runs · Econ ${d.career_economy}`
      : "No bowling innings recorded";
    const trendsHtml = (d.match_trends || []).length
      ? `<div class="table-wrap mt-12"><table class="data-table"><thead><tr><th>Match</th><th>Bat</th><th>SR</th><th>Bowl</th><th>Econ</th></tr></thead><tbody>${d.match_trends
          .map(
            (t) => `<tr><td>${escapeHtml(t.match_title || t.match_id)} (Inn ${t.innings})</td><td class="tabular">${t.bat_runs} (${t.bat_balls}b)</td><td class="tabular">${t.bat_strike_rate.toFixed(1)}</td><td class="tabular">${t.bowl_wickets}/${t.bowl_runs} (${escapeHtml(t.bowl_overs)})</td><td class="tabular">${t.bowl_economy.toFixed(2)}</td></tr>`
          )
          .join("")}</tbody></table></div>`
      : "";
    out.innerHTML = `
      <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-bottom:8px">
        <strong>${escapeHtml(d.player_name)}</strong>
        <span class="pill-subtle">${escapeHtml(d.sample_size_label)}</span>
        <span class="pill-accent">${escapeHtml(d.consistency_label)}</span>
      </div>
      <div class="muted-text">${escapeHtml(d.data_coverage_label)}</div>
      <div class="grid-2 mt-12">
        <div class="latest-ball-box"><div class="pill-subtle" style="margin-bottom:4px">Batting Aggregate</div><div class="tabular">${escapeHtml(batLine)}</div></div>
        <div class="latest-ball-box"><div class="pill-subtle" style="margin-bottom:4px">Bowling Aggregate</div><div class="tabular">${escapeHtml(bowlLine)}</div></div>
      </div>
      ${trendsHtml}
    `;
  } catch (err) {
    out.innerHTML = `<div class="feedback-err">${escapeHtml(err.message)}</div>`;
  }
});

$("btn-lab-gen-report")?.addEventListener("click", async () => {
  const out = $("lab-report-output");
  out.className = "";
  out.innerHTML = `<div class="muted-text">Generating structured match report...</div>`;
  try {
    const r = await apiFetch(`/api/matches/${state.matchId}/lab/report`, { method: "POST" });
    out.innerHTML = `
      <div style="margin-bottom:8px"><span class="pill-subtle">${escapeHtml(aiSourceLabel(r.source))}</span></div>
      <div><strong>${escapeHtml(r.title)}</strong> · <span class="tabular">${escapeHtml(r.score_line)}</span></div>
      <p style="margin:8px 0">${escapeHtml(r.summary)}</p>
      <div class="grid-2">
        <div>
          <strong>Key Turning Points</strong>
          <ul style="margin:6px 0 0 18px;font-size:0.84rem">${r.turning_points.map((x) => `<li>${escapeHtml(x)}</li>`).join("")}</ul>
        </div>
        <div>
          <strong>Top Performers &amp; Tactics</strong>
          <ul style="margin:6px 0 0 18px;font-size:0.84rem">${[...r.top_performers, ...r.tactical_observations].map((x) => `<li>${escapeHtml(x)}</li>`).join("")}</ul>
        </div>
      </div>
    `;
  } catch (err) {
    out.innerHTML = `<div class="feedback-err">${escapeHtml(err.message)}</div>`;
  }
});

$("btn-lab-export-pdf")?.addEventListener("click", async () => {
  try {
    const resp = await fetch(`/api/matches/${state.matchId}/lab/report/pdf`, {
      method: "POST",
      headers: state.token ? { Authorization: `Bearer ${state.token}` } : {},
    });
    if (!resp.ok) throw new Error(`PDF export failed (${resp.status})`);
    const blob = await resp.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `krikbuzz-${state.matchId}-report.pdf`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
    showToast(null, "Match report PDF downloaded!");
  } catch (err) {
    showToast(null, err.message, true);
  }
});
