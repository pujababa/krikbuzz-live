const $ = (id) => document.getElementById(id);
let currentMode = "login";
let isSubmitting = false;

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

function setFeedback(msg, isError = false) {
  const el = $("auth-feedback");
  el.textContent = msg;
  el.className = `auth-feedback ${msg ? (isError ? "err" : "ok") : ""}`;
}

function setMode(mode) {
  currentMode = mode;
  setFeedback("");
  $("signup-username")?.classList.remove("input-invalid");
  const uErr = $("signup-username-error");
  if (uErr) {
    uErr.classList.add("hidden");
    uErr.textContent = "";
  }
  const isLogin = mode === "login";
  $("tab-login").classList.toggle("active", isLogin);
  $("tab-signup").classList.toggle("active", !isLogin);
  $("tab-login").setAttribute("aria-selected", String(isLogin));
  $("tab-signup").setAttribute("aria-selected", String(!isLogin));
  $("login-form").classList.toggle("hidden", !isLogin);
  $("signup-form").classList.toggle("hidden", isLogin);

  $("auth-heading").textContent = isLogin ? "Welcome Back" : "Join the Match Centre";
  $("auth-subtitle").textContent = isLogin
    ? "Sign in to experience every moment of the game."
    : "Create your fan account for live predictions, badges, and chat.";
  $("footer-switch-text").textContent = isLogin ? "New to Krikbuzz Live?" : "Already have an account?";
  $("btn-footer-switch").textContent = isLogin ? "Create a free fan account" : "Sign in instead";
}

$("tab-login").addEventListener("click", () => setMode("login"));
$("tab-signup").addEventListener("click", () => setMode("signup"));
$("btn-footer-switch").addEventListener("click", () => setMode(currentMode === "login" ? "signup" : "login"));

const EYE_OPEN_SVG = `<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M2 12s3-7 10-7 10 7 10 7-3 7-10 7-10-7-10-7Z"/><circle cx="12" cy="12" r="3"/></svg>`;
const EYE_OFF_SVG = `<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M9.88 9.88a3 3 0 1 0 4.24 4.24"/><path d="M10.73 5.08A10.43 10.43 0 0 1 12 5c7 0 10 7 10 7a13.16 13.16 0 0 1-1.67 2.68"/><path d="M6.61 6.61A13.526 13.526 0 0 0 2 12s3 7 10 7a9.74 9.74 0 0 0 5.39-1.61"/><line x1="2" x2="22" y1="2" y2="22"/></svg>`;

// Show/hide password toggles
document.querySelectorAll(".toggle-pw").forEach((btn) => {
  btn.addEventListener("click", () => {
    const input = $(btn.dataset.target);
    if (!input) return;
    const isHidden = input.type === "password";
    input.type = isHidden ? "text" : "password";
    btn.innerHTML = isHidden ? EYE_OFF_SVG : EYE_OPEN_SVG;
    btn.setAttribute("aria-label", isHidden ? "Hide password" : "Show password");
  });
});

function validateUsernameField() {
  const input = $("signup-username");
  const errEl = $("signup-username-error");
  const val = input.value.trim();
  if (!val) {
    input.classList.remove("input-invalid");
    errEl.classList.add("hidden");
    errEl.textContent = "";
    return false;
  }
  const ok = /^[a-zA-Z0-9_.-]{3,50}$/.test(val);
  if (!ok) {
    input.classList.add("input-invalid");
    errEl.textContent = "Invalid username: use 3–50 letters, numbers, _, ., or - (e.g. virat_kohli.18).";
    errEl.classList.remove("hidden");
    return false;
  }
  input.classList.remove("input-invalid");
  errEl.classList.add("hidden");
  errEl.textContent = "";
  return true;
}

$("signup-username").addEventListener("input", validateUsernameField);
$("signup-username").addEventListener("blur", validateUsernameField);

// Password strength feedback
$("signup-password").addEventListener("input", (e) => {
  const pw = e.target.value;
  let score = 0;
  if (pw.length >= 6) score += 1;
  if (pw.length >= 10) score += 1;
  if (/[A-Z]/.test(pw) && /[a-z]/.test(pw)) score += 1;
  if (/\d/.test(pw) || /[^a-zA-Z0-9]/.test(pw)) score += 1;

  const fill = $("pw-strength-fill");
  const label = $("pw-strength-label");
  const widths = ["0%", "25%", "50%", "75%", "100%"];
  const colors = ["transparent", "#ef4444", "#f59e0b", "#38bdf8", "#10b981"];
  const labels = [
    "Password strength: enter at least 6 characters",
    "Password strength: Weak",
    "Password strength: Fair",
    "Password strength: Good",
    "Password strength: Strong",
  ];
  fill.style.width = widths[score];
  fill.style.background = colors[score];
  label.textContent = labels[score];
});

async function submitAuth(url, payload, button, defaultLabel) {
  if (isSubmitting) return;
  isSubmitting = true;
  button.disabled = true;
  button.textContent = "Please wait...";
  setFeedback("");

  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 10000);

  try {
    const resp = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal: controller.signal,
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new Error(formatApiError(data.detail, resp.status));
    }
    localStorage.setItem("kb_token", data.access_token);
    localStorage.setItem("kb_user", JSON.stringify(data.user));
    setFeedback("Success! Entering Match Centre...", false);
    document.body.classList.add("auth-exiting");
    setTimeout(() => {
      window.location.href = "/";
    }, 180);
  } catch (err) {
    const msg = err.name === "AbortError" ? "Request timed out. Please try again." : err.message;
    setFeedback(msg, true);
    button.disabled = false;
    button.textContent = defaultLabel;
    isSubmitting = false;
  } finally {
    clearTimeout(timer);
  }
}

$("login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const username = $("login-username").value.trim();
  const password = $("login-password").value;
  if (!username || !password) {
    setFeedback("Please enter both your username/email and password.", true);
    return;
  }
  await submitAuth("/api/auth/login", { username, password }, $("btn-login-submit"), "Sign In");
});

$("signup-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const username = $("signup-username").value.trim();
  const email = $("signup-email").value.trim();
  const password = $("signup-password").value;

  if (!validateUsernameField()) {
    if (!$("signup-username").value.trim()) {
      $("signup-username").classList.add("input-invalid");
      $("signup-username-error").textContent = "Username is required (e.g. virat_kohli.18).";
      $("signup-username-error").classList.remove("hidden");
    }
    return;
  }
  if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email)) {
    setFeedback("Please enter a valid email address.", true);
    return;
  }
  if (password.length < 6) {
    setFeedback("Password must be at least 6 characters.", true);
    return;
  }

  await submitAuth(
    "/api/auth/signup",
    { username, email, password, role: "fan" },
    $("btn-signup-submit"),
    "Create Fan Account"
  );
});

// Support ?mode=signup query param
const params = new URLSearchParams(window.location.search);
if (params.get("mode") === "signup") {
  setMode("signup");
}
