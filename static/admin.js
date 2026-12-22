const token = localStorage.getItem("kb_token");
const $ = (id) => document.getElementById(id);

function escapeHtml(str) {
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

async function adminFetch(path, options = {}) {
  const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
  if (token) headers["Authorization"] = `Bearer ${token}`;
  const resp = await fetch(path, { ...options, headers });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    if (resp.status === 401) {
      localStorage.removeItem("kb_token");
      localStorage.removeItem("kb_user");
      window.location.href = "/login";
    }
    throw new Error(typeof data.detail === "string" ? data.detail : `Request failed (${resp.status})`);
  }
  return data;
}

document.querySelectorAll(".admin-nav-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".admin-nav-btn").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    const target = btn.dataset.section;
    document.querySelectorAll(".admin-sec").forEach((s) => s.classList.toggle("hidden", s.id !== `sec-${target}`));
  });
});

async function loadStats() {
  const s = await adminFetch("/api/admin/stats");
  const cards = [
    ["Active WS Clients", s.active_ws_connections],
    ["WS Broadcasts", s.ws_total_broadcasts ?? 0],
    ["WS Avg Latency", `${s.ws_avg_broadcast_ms ?? 0} ms`],
    ["WS Dropped Events", s.ws_dropped_events ?? 0],
    ["Registered Users", `${s.active_users} / ${s.total_users}`],
    ["Total Matches", s.total_matches],
    ["Persisted Balls", s.total_balls],
    ["Predictions", s.total_predictions],
    ["Prediction Accuracy", `${s.prediction_accuracy_pct}%`],
    ["Chat Messages", s.total_chat_messages],
    ["Moderation Actions", s.moderation_actions_count],
    ["Running Simulators", s.running_simulators.length ? s.running_simulators.join(", ") : "None"],
  ];
  $("admin-stats-grid").innerHTML = cards
    .map(
      ([label, val]) => `
    <div class="stat-card">
      <div class="metric-label">${escapeHtml(label)}</div>
      <div class="stat-num">${escapeHtml(val)}</div>
    </div>`
    )
    .join("");
}

async function loadMatches() {
  const matches = await adminFetch("/api/matches");
  $("admin-matches-list").innerHTML = matches
    .map(
      (m) => `
    <div class="mini-row" style="align-items:center;gap:8px;flex-wrap:wrap">
      <div>
        <strong>${escapeHtml(m.title)}</strong> <span class="pill-subtle">${escapeHtml(m.id)}</span>
        <div class="muted-text" style="margin:0">${m.runs}/${m.wickets} (${m.overs} ov) · ${escapeHtml(m.status)}</div>
      </div>
      <div style="display:flex;gap:6px">
        <button class="btn btn-primary btn-sm" onclick="simAction('${escapeHtml(m.id)}','step')">+Ball</button>
        <button class="btn btn-secondary btn-sm" onclick="toggleMatchStatus('${escapeHtml(m.id)}','${m.status === "live" ? "completed" : "live"}')">${m.status === "live" ? "Complete" : "Set Live"}</button>
      </div>
    </div>`
    )
    .join("");
}

window.simAction = async (matchId, action) => {
  await adminFetch(`/api/matches/${matchId}/simulate`, {
    method: "POST",
    body: JSON.stringify({ action }),
  });
  await Promise.all([loadMatches(), loadStats()]);
};

window.toggleMatchStatus = async (matchId, status) => {
  await adminFetch(`/api/matches/${matchId}`, {
    method: "PATCH",
    body: JSON.stringify({ status }),
  });
  await loadMatches();
};

async function loadUsers() {
  const q = ($("admin-user-search")?.value || "").trim();
  const qs = q ? `?q=${encodeURIComponent(q)}` : "";
  const users = await adminFetch(`/api/admin/users${qs}`);
  $("admin-users-tbody").innerHTML = users
    .map(
      (u) => `
    <tr>
      <td>${u.id}</td>
      <td><strong>${escapeHtml(u.username)}</strong></td>
      <td>${escapeHtml(u.email)}</td>
      <td>${escapeHtml(u.role)}</td>
      <td>${u.is_active ? "Active" : "Disabled"}</td>
      <td>
        <button class="btn btn-secondary btn-sm" onclick="toggleUserActive(${u.id}, ${!u.is_active})">${u.is_active ? "Deactivate" : "Activate"}</button>
      </td>
    </tr>`
    )
    .join("");
}

window.toggleUserActive = async (userId, isActive) => {
  const fb = $("admin-users-feedback");
  try {
    await adminFetch(`/api/admin/users/${userId}`, {
      method: "PATCH",
      body: JSON.stringify({ is_active: isActive }),
    });
    fb.textContent = "User updated.";
    fb.className = "feedback-msg feedback-ok";
    await Promise.all([loadUsers(), loadStats()]);
  } catch (err) {
    fb.textContent = err.message;
    fb.className = "feedback-msg feedback-err";
  }
};

async function loadChatMod() {
  const msgs = await adminFetch("/api/admin/chat?limit=50");
  $("admin-chat-list").innerHTML = msgs.length
    ? msgs
        .map(
          (m) => `
      <div class="mini-row" style="align-items:center;gap:10px">
        <div><strong>${escapeHtml(m.username)}</strong> <span class="pill-subtle">${escapeHtml(m.match_id)}</span>: ${escapeHtml(m.message)}</div>
        <button class="btn btn-danger btn-sm" onclick="deleteChatMsg(${m.id})">Delete</button>
      </div>`
        )
        .join("")
    : `<div class="muted-text">No chat messages to moderate.</div>`;
}

window.deleteChatMsg = async (msgId) => {
  await adminFetch(`/api/admin/chat/${msgId}`, { method: "DELETE" });
  await Promise.all([loadChatMod(), loadStats()]);
};

$("create-match-form")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  const fb = $("cm-feedback");
  try {
    await adminFetch("/api/matches", {
      method: "POST",
      body: JSON.stringify({
        id: $("cm-id").value.trim(),
        title: $("cm-title").value.trim(),
        venue: $("cm-venue").value.trim(),
        team_a: $("cm-ta").value.trim(),
        team_a_short: $("cm-tas").value.trim(),
        team_b: $("cm-tb").value.trim(),
        team_b_short: $("cm-tbs").value.trim(),
        batting_team: $("cm-ta").value.trim(),
        bowling_team: $("cm-tb").value.trim(),
        total_overs: Number($("cm-overs").value),
        status: $("cm-status").value,
      }),
    });
    fb.textContent = "Match created!";
    fb.className = "feedback-msg feedback-ok";
    e.target.reset();
    await Promise.all([loadMatches(), loadStats()]);
  } catch (err) {
    fb.textContent = err.message;
    fb.className = "feedback-msg feedback-err";
  }
});

$("btn-refresh-stats")?.addEventListener("click", loadStats);
$("btn-refresh-cc")?.addEventListener("click", loadCommandCenter);
$("btn-search-users")?.addEventListener("click", loadUsers);
$("btn-refresh-chat-mod")?.addEventListener("click", loadChatMod);

async function loadCommandCenter() {
  const cc = await adminFetch("/api/admin/command-center");
  const items = [
    ["API Health", cc.api_health.toUpperCase()],
    ["Database", cc.database_connected ? `Connected (${cc.database_latency_ms} ms)` : "Disconnected"],
    ["Redis Mode", cc.redis_mode],
    ["Redis Reconnects", cc.redis_reconnect_attempts ?? 0],
    ["Redis Last Error", cc.redis_last_error || "None"],
    ["Active WS Clients", cc.active_ws_connections],
    ["WS Throughput", `${cc.ws_total_broadcasts} broadcasts`],
    ["WS Avg Latency", `${cc.ws_avg_broadcast_ms} ms`],
    ["Running Simulators", cc.running_simulators.length ? cc.running_simulators.join(", ") : "None"],
    ["Background Tasks", cc.background_tasks_count],
  ];
  $("cc-grid").innerHTML = items
    .map(([k, v]) => `<div class="stat-card"><div class="metric-label">${escapeHtml(k)}</div><div class="stat-num" style="font-size:1.15rem">${escapeHtml(v)}</div></div>`)
    .join("");
  $("cc-errors-list").innerHTML = (cc.recent_errors || []).length
    ? cc.recent_errors.map((e) => `<div class="mini-row feedback-err">${escapeHtml(e)}</div>`).join("")
    : `<div class="muted-text">No recent application errors recorded.</div>`;
}

(async function bootAdmin() {
  if (!token) {
    $("admin-gate").classList.remove("hidden");
    $("admin-user-chip").textContent = "Not Signed In";
    return;
  }
  try {
    const me = await adminFetch("/api/auth/me");
    if (me.role !== "admin") {
      $("admin-gate").classList.remove("hidden");
      $("admin-user-chip").textContent = `${me.username} (fan)`;
      return;
    }
    $("admin-user-chip").textContent = `${me.username} (admin)`;
    $("admin-shell").classList.remove("hidden");
    await Promise.all([loadStats(), loadCommandCenter(), loadMatches(), loadUsers(), loadChatMod()]);
  } catch {
    $("admin-gate").classList.remove("hidden");
  }
})();
