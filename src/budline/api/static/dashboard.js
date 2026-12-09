"use strict";

const KEY = "budline.token";
const REFRESH_MS = 60_000;
let current = null;
let timer = null;

function token() {
  return window.localStorage.getItem(KEY);
}

async function call(path, options = {}) {
  const auth = token() ? { Authorization: `Bearer ${token()}` } : {};
  const res = await fetch(path, {
    ...options,
    headers: { ...auth, "Content-Type": "application/json", ...(options.headers || {}) },
  });
  if (res.status === 401) {
    if (token()) forget();
    say("Please sign in again.");
    throw new Error("unauthorised");
  }
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(body.detail || `request failed (${res.status})`);
  }
  return res.status === 204 ? null : res.json();
}

function say(text) {
  document.getElementById("status").textContent = text || "";
}

function el(tag, text, cls) {
  const node = document.createElement(tag);
  if (text !== undefined && text !== null) node.textContent = text;
  if (cls) node.className = cls;
  return node;
}

function temp(value) {
  return value === null || value === undefined ? "–" : `${value.toFixed(1)}°C`;
}

function levelBadge(level) {
  return el("span", level.replace("_", " "), `level ${level}`);
}

async function loadFarms() {
  const farms = await call("/farms");
  const nav = document.getElementById("farms");
  nav.replaceChildren();
  for (const farm of farms) {
    const b = el("button", farm.name);
    b.addEventListener("click", () => showFarm(farm));
    nav.append(b);
  }
  if (farms.length === 1) showFarm(farms[0]);
  if (!farms.length) say("This token cannot see any farms.");
}

async function showFarm(farm) {
  current = farm;
  for (const b of document.querySelectorAll("#farms button")) b.classList.toggle("active", b.textContent === farm.name);
  document.getElementById("farm").hidden = false;
  document.getElementById("farm-name").textContent = farm.name;
  await refresh();
  if (timer) clearInterval(timer);
  timer = setInterval(refresh, REFRESH_MS);
}

async function refresh() {
  if (!current) return;
  try {
    const [summary, blocks, alerts, supplies] = await Promise.all([
      call(`/farms/${current.id}/summary`),
      call(`/farms/${current.id}/blocks`),
      call(`/farms/${current.id}/alerts`),
      call(`/farms/${current.id}/supplies`),
    ]);
    say("");
    renderSummary(summary);
    renderBlocks(blocks);
    renderAlerts(alerts);
    renderSupplies(supplies);
  } catch (err) {
    say(err.message);
  }
}

function renderSummary(summary) {
  const worst = document.getElementById("worst");
  worst.replaceWith(Object.assign(levelBadge(summary.worst), { id: "worst" }));
  document.getElementById("as-of").textContent = `as of ${new Date(summary.as_of).toLocaleTimeString()}`;
}

function renderBlocks(blocks) {
  const body = document.querySelector("#blocks tbody");
  body.replaceChildren();
  for (const b of blocks) {
    const latest = b.latest || {};
    const starts = Object.entries(latest.decisions || {})
      .filter(([, d]) => d.verdict === "start")
      .map(([code]) => code)
      .join(", ");
    const row = el("tr");
    row.append(
      el("td", b.name),
      el("td", b.variety ? `${b.crop} (${b.variety})` : b.crop),
      el("td"),
      el("td", temp(latest.canopy_temp_c)),
      el("td", temp(latest.t10_c)),
      el("td", temp(latest.projected_min_c)),
      el("td", starts || "–"),
    );
    row.children[2].append(levelBadge(latest.level || "clear"));
    body.append(row);
  }
}

function renderAlerts(alerts) {
  const list = document.getElementById("alerts");
  list.replaceChildren();
  if (!alerts.length) list.append(el("li", "None open.", "muted"));
  for (const a of alerts) {
    const item = el("li");
    item.append(levelBadge(a.level), " ", el("strong", a.subject), ` ${a.summary} `);
    if (a.acknowledged_at) {
      item.append(el("span", `acked by ${a.acknowledged_by}`, "muted"));
    } else {
      const ack = el("button", "Acknowledge");
      ack.addEventListener("click", async () => {
        try {
          await call(`/alerts/${a.id}/ack`, { method: "POST" });
          await refresh();
        } catch (err) {
          say(err.message);
        }
      });
      item.append(ack);
    }
    list.append(item);
  }
}

function renderSupplies(supplies) {
  const list = document.getElementById("supplies");
  list.replaceChildren();
  if (!supplies.length) list.append(el("li", "No supplies tracked.", "muted"));
  for (const s of supplies) {
    list.append(el("li", `${s.code}: ${s.on_hand} ${s.unit} (${s.pct}%)${s.low ? " LOW" : ""}`, s.low ? "low" : ""));
  }
}

function signedIn(name) {
  document.getElementById("login").hidden = Boolean(name);
  document.getElementById("who").hidden = !name;
  document.getElementById("who-name").textContent = name || "";
}

function forget() {
  window.localStorage.removeItem(KEY);
  if (timer) clearInterval(timer);
  current = null;
  document.getElementById("farm").hidden = true;
  document.getElementById("farms").replaceChildren();
  signedIn(null);
}

async function start() {
  const me = await call("/session/me");
  signedIn(me.label);
  await loadFarms();
}

document.getElementById("login").addEventListener("submit", async (event) => {
  event.preventDefault();
  const email = document.getElementById("email").value.trim();
  const secret = document.getElementById("password").value;
  document.getElementById("password").value = "";
  try {
    if (email) {
      const res = await call("/session", { method: "POST", body: JSON.stringify({ email, password: secret }) });
      window.localStorage.setItem(KEY, res.token);
    } else {
      window.localStorage.setItem(KEY, secret.trim());
    }
    await start();
  } catch (err) {
    say(err.message);
  }
});

document.getElementById("logout").addEventListener("click", async () => {
  try {
    await call("/session", { method: "DELETE" });
  } catch (err) {
    // the token may already be gone; signing out locally is what matters
  }
  forget();
});

if (token()) {
  start().catch((err) => say(err.message));
}
