"use strict";

const $ = (id) => document.getElementById(id);
const STEPS = ["ordered", "shipped", "in_transit", "out_for_delivery", "delivered"];
const STEP_NAMES = ["Commandé", "Pris en charge", "En transit", "En livraison", "Livré"];
const FINAL = ["delivered", "returned"];
const MODES = { api: "suivi automatique", mail: "suivi par e-mail", amazon: "suivi via Amazon" };

const state = { packages: [], carriers: [], statuses: {}, settings: {}, tab: "active", query: "", open: null, detected: null };

// ---------- utilitaires ----------
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

// Identifiant de cet appareil : le serveur évite de lui notifier ses propres actions.
function deviceId() {
  let id = null;
  try { id = localStorage.getItem("device"); } catch { /* navigation privée */ }
  if (!id) {
    id = Math.random().toString(36).slice(2) + Date.now().toString(36);
    try { localStorage.setItem("device", id); } catch { /* identifiant valable pour cette visite */ }
  }
  return (deviceId.cached = deviceId.cached || id);
}

// Journal dans la console du navigateur (F12, onglet Console) : chaque appel au serveur et chaque erreur.
const logTag = ["%c[Colis]", "color:#ff5a1f;font-weight:600"];
const debug = (...args) => console.info(...logTag, ...args);

async function api(path, options = {}) {
  const method = options.method || "GET";
  const started = performance.now();
  let response;
  try {
    response = await fetchRaw(path, options);
  } catch (error) {
    console.error(...logTag, `${method} ${path} : serveur injoignable`, error);
    throw new Error("Le site ne répond pas. Vérifiez votre connexion ou que le serveur tourne.");
  }
  const took = Math.round(performance.now() - started);
  if (!response.ok) console.error(...logTag, `${method} ${path} -> HTTP ${response.status} (${took} ms)`);
  else if (method !== "GET" || took > 2000) debug(`${method} ${path} -> HTTP ${response.status} (${took} ms)`);
  return handle(path, options, response);
}

function fetchRaw(path, options) {
  return fetch(path, {
    method: options.method || "GET",
    headers: { "X-Device": deviceId(), ...(options.body ? { "Content-Type": "application/json" } : {}) },
    body: options.body ? JSON.stringify(options.body) : undefined,
  });
}

async function handle(path, options, response) {
  if (response.status === 204) return null;
  if (response.status === 401 && path !== "/api/login") { location.replace("/login"); throw new Error("Connexion requise."); }
  const data = await response.json().catch(() => ({}));
  // Ce que l'on vient de faire soi-même ne mérite pas une notification en plus du message de confirmation.
  if (response.ok && options.method && options.method !== "GET") skipOwnNotices();
  if (!response.ok) {
    const detail = Array.isArray(data.detail) ? "Vérifiez les champs saisis." : data.detail;
    console.error(...logTag, "Détail de l'erreur :", data.detail ?? data);
    throw new Error(detail || "Le serveur n'a pas répondu correctement.");
  }
  return data;
}

function toast(message, bad = false) {
  (bad ? console.warn : console.info)(...logTag, message);
  const el = document.createElement("div");
  el.className = "toast" + (bad ? " bad" : "");
  el.textContent = message;
  $("toasts").append(el);
  setTimeout(() => el.remove(), bad ? 5200 : 2800);
}

const rtf = new Intl.RelativeTimeFormat("fr", { numeric: "auto" });
function ago(iso) {
  const seconds = (new Date(iso) - Date.now()) / 1000;
  const units = [["day", 86400], ["hour", 3600], ["minute", 60]];
  for (const [unit, size] of units) if (Math.abs(seconds) >= size) return rtf.format(Math.round(seconds / size), unit);
  return "à l'instant";
}
const fullDate = (iso) => new Date(iso).toLocaleString("fr-FR", { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
const today = () => new Date().toLocaleDateString("en-CA");

function eta(pkg) {
  if (!pkg.expected_date || FINAL.includes(pkg.status)) return "";
  if (pkg.expected_date === today()) return `<span class="eta today">Prévu aujourd'hui</span>`;
  const label = new Date(pkg.expected_date + "T12:00").toLocaleDateString("fr-FR", { weekday: "short", day: "numeric", month: "short" });
  const late = pkg.expected_date < today();
  return `<span class="eta">${late ? "Était prévu" : "Prévu"} ${esc(label)}</span>`;
}

// Code-barres décoratif, dérivé du numéro de suivi.
function barcode(text) {
  const stops = [];
  let x = 0;
  for (const char of text || "COLIS") {
    const code = char.charCodeAt(0);
    for (const width of [1 + (code % 3), 1 + ((code >> 2) % 2), 1 + ((code >> 3) % 3), 1 + ((code >> 5) % 2)]) {
      const ink = stops.length % 2 === 0;
      stops.push(`${ink ? "var(--ink)" : "transparent"} ${x}px ${x + width}px`);
      x += width;
    }
  }
  return `background:linear-gradient(90deg,${stops.join(",")}) 0 0/${x}px 100% repeat-x`;
}

const monogram = (name) => name.replace(/[^A-Za-zÀ-ÿ0-9 ]/g, "").split(/\s+/).map((w) => w[0]).join("").slice(0, 2).toUpperCase() || "?";
const isActive = (p) => !p.archived && !FINAL.includes(p.status);

// ---------- rendu ----------
function route(pkg) {
  const meta = state.statuses[pkg.status] || { step: 0 };
  const tone = { delivered: "t-ok", problem: "t-bad", returned: "t-bad", out_for_delivery: "t-warn", pickup: "t-warn", ordered: "t-idle" }[pkg.status] || "";
  const moving = isActive(pkg) && pkg.status !== "ordered" ? "moving" : "";
  const stops = STEP_NAMES.map((name, i) =>
    `<div class="stop ${i <= meta.step ? "done" : ""} ${i === meta.step ? "here" : ""}"><i></i>${name}</div>`).join("");
  return `<div class="route ${tone} ${moving}" style="--p:${meta.step / 4}">${stops}</div>`;
}

function card(pkg) {
  const meta = state.statuses[pkg.status] || {};
  const last = pkg.events[0];
  const next = STEPS[STEPS.indexOf(pkg.status) + 1];
  const actions = [];
  if (pkg.tracking_url) actions.push(`<a class="btn small" href="${esc(pkg.tracking_url)}" target="_blank" rel="noopener noreferrer" data-stop>Ouvrir ↗</a>`);
  if (pkg.auto && isActive(pkg)) actions.push(`<button class="btn small" data-act="refresh" data-id="${pkg.id}">Actualiser</button>`);
  else if (isActive(pkg) && next) actions.push(`<button class="btn small" data-act="advance" data-id="${pkg.id}" title="Passer à : ${esc(state.statuses[next].label)}">${esc(STEP_NAMES[STEPS.indexOf(next)])} →</button>`);
  const info = pkg.last_error && pkg.auto
    ? `<div class="last err"><span>${esc(pkg.last_error)}</span></div>`
    : `<div class="last"><span>${esc(last ? last.label : "En attente d'informations")}</span>${last ? `<time>${esc(ago(last.date))}</time>` : ""}</div>`;
  return `
  <article class="label ${pkg.archived ? "archived" : ""}" data-id="${pkg.id}" tabindex="0" aria-label="${esc(pkg.title)}, ${esc(meta.label)}">
    <div class="label-head">
      <div class="mark" style="--c:${esc(pkg.color)}">${esc(monogram(pkg.carrier_name))}</div>
      <div class="label-title"><h3>${esc(pkg.title)}</h3><p>${esc(pkg.carrier_name)} · ${MODES[pkg.auto_mode] || "suivi manuel"}</p></div>
      <span class="pill s-${esc(pkg.status)}">${esc(meta.label)}</span>
    </div>
    ${route(pkg)}
    ${info}
    <div class="label-foot">
      <div class="ident">
        <div class="barcode" style="${barcode(pkg.tracking_number || pkg.title)}" aria-hidden="true"></div>
        ${pkg.tracking_number ? `<button data-act="copy" data-value="${esc(pkg.tracking_number)}" title="Copier le numéro">${esc(pkg.tracking_number)}</button>` : eta(pkg) || `<span class="eta">Sans numéro</span>`}
        ${pkg.tracking_number ? eta(pkg) : ""}
      </div>
      <div class="actions">${actions.join("")}</div>
    </div>
  </article>`;
}

function renderList() {
  const groups = {
    active: state.packages.filter(isActive),
    done: state.packages.filter((p) => !p.archived && FINAL.includes(p.status)),
    archived: state.packages.filter((p) => p.archived),
  };
  const names = { active: "En cours", done: "Livrés", archived: "Archivés" };
  $("tabs").innerHTML = Object.keys(names).map((key) =>
    `<button role="tab" aria-selected="${state.tab === key}" data-tab="${key}">${names[key]} <b>${groups[key].length}</b></button>`).join("");

  const q = state.query.trim().toLowerCase();
  const items = groups[state.tab].filter((p) =>
    !q || [p.title, p.carrier_name, p.tracking_number, p.notes].some((v) => (v || "").toLowerCase().includes(q)));

  if (items.length) { $("grid").innerHTML = items.map(card).join(""); return; }
  if (q) { $("grid").innerHTML = `<div class="empty"><h3>Aucun colis ne correspond à « ${esc(state.query)} »</h3></div>`; return; }
  if (state.tab !== "active" || state.packages.length) {
    const text = { active: "Aucun colis en cours. Tout est arrivé.", done: "Aucun colis livré pour l'instant.", archived: "Aucun colis archivé." }[state.tab];
    $("grid").innerHTML = `<div class="empty"><h3>${text}</h3></div>`; return;
  }
  $("grid").innerHTML = `
    <div class="empty">
      <h3>Votre premier colis apparaîtra ici</h3>
      <p>Collez un lien de suivi ou un numéro dans le champ ci-dessus. Vous pouvez aussi coller n'importe où sur la page. Essayez avec un exemple :</p>
      <div class="samples">
        <button class="btn small mono" data-sample="6A12345678901">6A12345678901</button>
        <button class="btn small mono" data-sample="https://www.amazon.fr/gp/your-account/order-details?orderID=402-1234567-1234567">amazon.fr/…orderID=402-1234567…</button>
        <button class="btn small mono" data-sample="1Z999AA10123456784">1Z999AA10123456784</button>
      </div>
    </div>`;
}

function renderDrawer() {
  const pkg = state.packages.find((p) => p.id === state.open);
  $("drawer").hidden = $("scrim").hidden = !pkg;
  if (!pkg) return;
  const options = state.carriers.map((c) => `<option value="${c.key}" ${c.key === pkg.carrier ? "selected" : ""}>${esc(c.key === pkg.carrier ? pkg.carrier_name : c.name)}</option>`).join("");
  const steps = Object.entries(state.statuses).map(([key, s]) =>
    `<button type="button" data-status="${key}" aria-pressed="${key === pkg.status}">${esc(s.label)}</button>`).join("");
  const timeline = pkg.events.map((e) => `<li>${esc(e.label)}<time>${esc(fullDate(e.date))}${{ auto: " · transporteur", mail: " · e-mail" }[e.source] || ""}</time></li>`).join("");
  $("drawer").innerHTML = `
    <div class="drawer-head">
      <div class="mark" style="--c:${esc(pkg.color)}">${esc(monogram(pkg.carrier_name))}</div>
      <input id="d-title" type="text" value="${esc(pkg.title)}" maxlength="120" aria-label="Nom du colis" data-field="title">
      <button class="icon-btn" data-act="close" aria-label="Fermer"><svg viewBox="0 0 24 24"><path d="M6 6l12 12M18 6L6 18"/></svg></button>
    </div>
    <div class="panel">${route(pkg)}
      <div class="actions">
        ${pkg.tracking_url ? `<a class="btn small" href="${esc(pkg.tracking_url)}" target="_blank" rel="noopener noreferrer">Ouvrir le suivi ${esc(pkg.carrier_name)} ↗</a>` : ""}
        ${pkg.auto ? `<button class="btn small" data-act="refresh" data-id="${pkg.id}">Actualiser maintenant</button>` : ""}
      </div>
    </div>
    <div class="panel"><h4>Statut</h4><div class="steps">${steps}</div>
      <p class="hint">${{ amazon: "Mis à jour d'après votre compte Amazon. Vous pouvez aussi le corriger à la main.", api: "Mis à jour automatiquement par le transporteur. Vous pouvez aussi le corriger à la main.", mail: "Mis à jour d'après vos e-mails de livraison. Vous pouvez aussi le corriger à la main." }[pkg.auto_mode] || "Changez le statut en un clic : Discord est prévenu aussitôt."}</p>
    </div>
    <div class="panel"><h4>Informations</h4>
      <div class="fields">
        <label>Transporteur<select id="d-carrier" data-field="carrier">${options}</select></label>
        <label>Livraison prévue<input id="d-date" type="date" value="${esc(pkg.expected_date || "")}" data-field="expected_date"></label>
        <label class="wide">Numéro de suivi<input id="d-number" class="mono" type="text" value="${esc(pkg.tracking_number)}" data-field="tracking_number" spellcheck="false"></label>
        <label class="wide">Lien de suivi<input id="d-url" type="url" value="${esc(pkg.tracking_url || "")}" data-field="tracking_url" placeholder="https://…"></label>
        <label class="wide">Notes<textarea id="d-notes" data-field="notes" placeholder="Code de retrait, consignes au livreur…">${esc(pkg.notes)}</textarea></label>
      </div>
    </div>
    <div class="panel"><h4>Historique</h4>
      <form class="note-form" id="note-form"><input id="d-note" type="text" maxlength="300" placeholder="Ajouter une étape ou une note" aria-label="Ajouter une note"><button class="btn small" type="submit">Ajouter</button></form>
      <ol class="timeline">${timeline}</ol>
    </div>
    <div class="drawer-foot">
      <button class="btn" data-act="archive" data-id="${pkg.id}">${pkg.archived ? "Désarchiver" : "Archiver"}</button>
      <button class="btn danger" data-act="delete" data-id="${pkg.id}">Supprimer</button>
    </div>`;
}

function renderAutos() {
  const s = state.settings;
  const items = [
    [s.discord_webhook_set, "Discord relié", "Relier Discord"],
    [notifyOn(), pushActive ? "Notifications actives, même site fermé" : "Notifications du navigateur actives", "Activer les notifications du navigateur"],
    [s.mail_count > 0, s.mail_count > 1 ? `${s.mail_count} boîtes mail relevées` : "Boîte mail relevée", "Relier une boîte mail (Amazon, Fnac…)"],
    [s.track17_api_key_set || s.laposte_api_key_set, s.track17_api_key_set ? "Tous les transporteurs suivis" : "Colissimo et Chronopost suivis", "Activer le suivi des transporteurs"],
  ];
  $("autos").innerHTML = items.map(([on, yes, no], i) =>
    `<button type="button" class="${on ? "" : "off"}" ${i === 1 && !on && notifySupported() ? "data-notify" : "data-settings"}>${on ? yes : no}</button>`).join("");
}

function render() { renderList(); renderDrawer(); }

// ---------- données ----------
function upsert(pkg) {
  const index = state.packages.findIndex((p) => p.id === pkg.id);
  if (index >= 0) state.packages[index] = pkg; else state.packages.unshift(pkg);
}

async function load(silent = false) {
  try {
    state.packages = await api("/api/packages");
    if (!silent || !isEditing()) render(); else renderList();
  } catch (error) { if (!silent) toast(error.message, true); }
}
const isEditing = () => $("drawer").contains(document.activeElement);

async function patch(id, body, message) {
  try {
    upsert(await api(`/api/packages/${id}`, { method: "PATCH", body }));
    render();
    if (message) toast(message);
  } catch (error) { toast(error.message, true); }
}

async function refresh(id, button) {
  button.disabled = true;
  try {
    const result = await api(`/api/packages/${id}/refresh`, { method: "POST" });
    upsert(result.package);
    render();
    toast(result.message, !result.ok);
  } catch (error) { toast(error.message, true); button.disabled = false; }
}

// ---------- saisie d'un colis ----------
let detectTimer;
function onInput() {
  clearTimeout(detectTimer);
  const value = $("add-input").value.trim();
  $("composer-extra").hidden = !value;
  if (!value) { $("detected").hidden = true; state.detected = null; return; }
  detectTimer = setTimeout(async () => {
    try {
      const found = await api("/api/detect?q=" + encodeURIComponent(value));
      if ($("add-input").value.trim() !== value) return;
      state.detected = found;
      $("add-carrier").value = found.carrier;
      const auto = found.auto
        ? `<span class="tag">Suivi automatique</span>`
        : state.settings.mail_count > 0
          ? `<span class="tag">Suivi par e-mail</span>`
          : found.trackable
            ? `<span class="tag manual">Automatique avec une clé (voir Automatisation)</span>`
            : `<span class="tag manual">Automatique en reliant votre boîte mail</span>`;
      $("detected").hidden = false;
      $("detected").innerHTML = found.recognized || found.tracking_url
        ? `<span class="chip" style="--c:${esc(found.color)}"><i></i>${esc(found.carrier_name)}</span>
           ${found.tracking_number ? `<span class="mono"><strong>${esc(found.tracking_number)}</strong></span>` : "<span>lien enregistré, pas de numéro trouvé</span>"} ${auto}`
        : `<span>Transporteur non reconnu. Choisissez-le ci-dessous, le colis sera suivi quand même.</span>`;
    } catch { /* la détection est un confort, l'ajout fonctionne sans */ }
  }, 160);
}

async function addPackage(event) {
  event.preventDefault();
  const input = $("add-input").value.trim();
  if (!input && !$("add-title").value.trim()) { $("add-input").focus(); toast("Collez d'abord un lien ou un numéro de suivi.", true); return; }
  const button = $("add-submit");
  button.disabled = true;
  try {
    const pkg = await api("/api/packages", { method: "POST", body: {
      input, title: $("add-title").value, carrier: $("add-carrier").value || null,
      expected_date: $("add-date").value || null,
    } });
    upsert(pkg);
    $("add-form").reset();
    onInput();
    state.tab = "active";
    render();
    toast(state.settings.discord_webhook_set ? "Colis ajouté, Discord est prévenu." : "Colis ajouté.");
  } catch (error) { toast(error.message, true); }
  button.disabled = false;
}

// ---------- réglages ----------
async function loadSettings() {
  state.settings = await api("/api/settings");
  renderAutos();
}
function openSettings() {
  const s = state.settings;
  const secret = (id, set, hint, empty) => { $(id).value = ""; $(id).placeholder = set ? `Enregistré${hint ? ` (${hint})` : ""}. Collez pour remplacer.` : empty; };
  secret("set-webhook", s.discord_webhook_set, s.discord_webhook_hint, "https://discord.com/api/webhooks/…");
  secret("set-laposte", s.laposte_api_key_set, s.laposte_api_key_hint, "Clé « Suivi v2 »");
  secret("set-track17", s.track17_api_key_set, s.track17_api_key_hint, "Clé API 17TRACK");
  loadMailboxes(); renderNotify(); renderAmazon();
  $("version-line").textContent = s.auto_update
    ? `Mise à jour automatique active${s.version ? ` · version ${s.version}` : ""}`
    : (s.version ? `Version ${s.version}` : "");
  $("set-poll").value = s.poll_minutes; $("set-stale").value = s.stale_days; $("set-archive").value = s.archive_days;
  $("set-events").checked = s.notify_events;
  if (!$("settings").open) $("settings").showModal();
}
async function saveSettings() {
  const body = {
    poll_minutes: Number($("set-poll").value) || 30, stale_days: Number($("set-stale").value) || 0,
    archive_days: Number($("set-archive").value) || 0, notify_events: $("set-events").checked,
  };
  for (const [id, key] of [["set-webhook", "discord_webhook"], ["set-laposte", "laposte_api_key"], ["set-track17", "track17_api_key"]]) {
    if ($(id).value.trim()) body[key] = $(id).value.trim();
  }
  state.settings = await api("/api/settings", { method: "PUT", body });
  renderAutos();
}

// ---------- événements ----------
$("add-input").addEventListener("input", onInput);
$("add-form").addEventListener("submit", addPackage);
$("search").addEventListener("input", (e) => { state.query = e.target.value; renderList(); });
$("tabs").addEventListener("click", (e) => { const b = e.target.closest("[data-tab]"); if (b) { state.tab = b.dataset.tab; renderList(); } });

document.addEventListener("paste", (e) => {
  if (e.target.closest("input, textarea, select, dialog")) return;
  const text = (e.clipboardData.getData("text") || "").trim();
  if (!text) return;
  $("add-input").value = text; $("add-input").focus(); onInput();
  window.scrollTo({ top: 0, behavior: "smooth" });
});

document.addEventListener("click", async (e) => {
  const sample = e.target.closest("[data-sample]");
  if (sample) { $("add-input").value = sample.dataset.sample; $("add-input").focus(); onInput(); return; }
  if (e.target.closest("[data-stop]")) return;
  if (e.target.closest("[data-notify]")) return toggleNotify();
  if (e.target.closest("[data-settings]")) return openSettings();

  const act = e.target.closest("[data-act]");
  if (act) {
    const id = Number(act.dataset.id);
    const pkg = state.packages.find((p) => p.id === id);
    switch (act.dataset.act) {
      case "copy":
        try { await navigator.clipboard.writeText(act.dataset.value); toast("Numéro copié."); } catch { toast("Copie impossible, sélectionnez le numéro à la main.", true); }
        return;
      case "refresh": return refresh(id, act);
      case "advance": return patch(id, { status: STEPS[STEPS.indexOf(pkg.status) + 1] }, "Statut mis à jour.");
      case "archive": return patch(id, { archived: !pkg.archived }, pkg.archived ? "Colis désarchivé." : "Colis archivé.");
      case "close": state.open = null; return renderDrawer();
      case "delete":
        if (!act.classList.contains("armed")) { act.classList.add("armed"); act.textContent = "Confirmer la suppression"; setTimeout(() => { act.classList.remove("armed"); act.textContent = "Supprimer"; }, 4000); return; }
        try {
          await api(`/api/packages/${id}`, { method: "DELETE" });
          state.packages = state.packages.filter((p) => p.id !== id); state.open = null; render(); toast("Colis supprimé.");
        } catch (error) { toast(error.message, true); }
        return;
    }
  }
  const status = e.target.closest("[data-status]");
  if (status && state.open) return patch(state.open, { status: status.dataset.status }, "Statut mis à jour.");

  const label = e.target.closest(".label");
  if (label) { state.open = Number(label.dataset.id); renderDrawer(); }
});

$("grid").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && e.target.classList.contains("label")) { state.open = Number(e.target.dataset.id); renderDrawer(); }
});
$("scrim").addEventListener("click", () => { state.open = null; renderDrawer(); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && state.open && !$("settings").open) { state.open = null; renderDrawer(); } });

$("drawer").addEventListener("change", (e) => {
  const field = e.target.dataset.field;
  if (!field || !state.open) return;
  if (field === "title" && !e.target.value.trim()) return renderDrawer();
  patch(state.open, { [field]: e.target.value }, "Enregistré.");
});
$("drawer").addEventListener("submit", async (e) => {
  e.preventDefault();
  const label = $("d-note").value.trim();
  if (!label) return;
  try { upsert(await api(`/api/packages/${state.open}/events`, { method: "POST", body: { label } })); render(); toast("Ajouté à l'historique."); }
  catch (error) { toast(error.message, true); }
});

$("refresh-all").addEventListener("click", async (e) => {
  const button = e.currentTarget;
  button.classList.add("spinning");
  try {
    const result = await api("/api/refresh", { method: "POST" });
    await load();
    if (result.errors.length) toast(result.errors[0], true);
    else if (!result.checked) toast("Rien à vérifier : activez un suivi dans Automatisation.");
    else toast(result.updated ? `${result.updated} mise(s) à jour.` : "Rien de nouveau.");
  } catch (error) { toast(error.message, true); }
  button.classList.remove("spinning");
});

$("theme-toggle").addEventListener("click", () => {
  const root = document.documentElement;
  const dark = root.dataset.theme ? root.dataset.theme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
  root.dataset.theme = dark ? "light" : "dark";
  try { localStorage.setItem("theme", root.dataset.theme); } catch { /* préférence non mémorisée */ }
});

$("open-settings").addEventListener("click", openSettings);
$("close-settings").addEventListener("click", () => $("settings").close());
$("settings-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try { await saveSettings(); $("settings").close(); toast("Réglages enregistrés."); await load(); }
  catch (error) { toast(error.message, true); }
});
$("test-webhook").addEventListener("click", async (e) => {
  const button = e.currentTarget;
  button.disabled = true;
  try {
    await saveSettings();
    const result = await api("/api/settings/test", { method: "POST" });
    toast(result.message);
    openSettings();
  } catch (error) { toast(error.message, true); }
  button.disabled = false;
});

// ---------- notifications du navigateur ----------
const pref = {
  get(key) { try { return localStorage.getItem(key); } catch { return null; } },
  set(key, value) { try { localStorage.setItem(key, value); } catch { /* préférence non mémorisée */ } },
};
const notifySupported = () => "Notification" in window && window.isSecureContext;
const notifyOn = () => notifySupported() && Notification.permission === "granted" && pref.get("notify") === "1";
let worker = null;
if (notifySupported() && "serviceWorker" in navigator) {
  navigator.serviceWorker.register("/sw.js").then((r) => { worker = r; }).catch(() => { /* notifications directes à la place */ });
}

// Push : le serveur envoie la notification au navigateur, même site fermé.
let pushActive = false;
const pushSupported = () => notifySupported() && "PushManager" in window && "serviceWorker" in navigator;
const keyBytes = (text) => Uint8Array.from(atob(text.replace(/-/g, "+").replace(/_/g, "/")), (c) => c.charCodeAt(0));

async function pushSubscribe() {
  if (!pushSupported()) return false;
  const { available, key } = await api("/api/push/key");
  if (!available) return false;
  const registration = await navigator.serviceWorker.ready;
  let subscription = await registration.pushManager.getSubscription();
  if (!subscription) subscription = await registration.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: keyBytes(key) });
  const result = await api("/api/push/subscribe", { method: "POST", body: subscription.toJSON() });
  state.settings.push_devices = result.devices;
  return true;
}
async function pushUnsubscribe() {
  if (!pushSupported()) return;
  const registration = await navigator.serviceWorker.ready;
  const subscription = await registration.pushManager.getSubscription();
  if (!subscription) return;
  await api("/api/push/unsubscribe", { method: "POST", body: { endpoint: subscription.endpoint } }).catch(() => {});
  await subscription.unsubscribe().catch(() => {});
}
// À chaque visite, on revalide l'abonnement (les navigateurs le renouvellent parfois).
async function pushResume() {
  if (!notifyOn()) return;
  try { pushActive = await pushSubscribe(); } catch { pushActive = false; }
  renderAutos();
}

function renderNotify() {
  const devices = state.settings.push_devices || 0;
  const text = !notifySupported()
    ? "Ce navigateur n'autorise les notifications que sur une adresse en https:// (ou sur cet ordinateur en localhost). En attendant, les mises à jour s'affichent dans la page."
    : Notification.permission === "denied"
      ? "Les notifications sont bloquées pour ce site. Autorisez-les depuis le cadenas de la barre d'adresse, puis revenez ici."
      : notifyOn() && pushActive
        ? `Actives sur cet appareil, même quand le site est fermé. ${devices > 1 ? `${devices} appareils abonnés au total.` : ""}`
        : notifyOn()
          ? "Actives sur cet appareil tant que le site est ouvert dans un onglet. Ce navigateur ne permet pas de les recevoir site fermé."
          : "Recevez une notification de votre système à chaque mise à jour d'un colis, même quand le site est fermé. À activer sur chaque appareil. Sur iPhone, ajoutez d'abord le site à l'écran d'accueil.";
  $("notify-state").textContent = text;
  $("notify-toggle").hidden = !notifySupported() || Notification.permission === "denied";
  $("notify-toggle").textContent = notifyOn() ? "Désactiver sur cet appareil" : "Activer sur cet appareil";
  $("notify-toggle").classList.toggle("primary", !notifyOn());
  $("notify-test").hidden = !notifyOn();
}

async function toggleNotify() {
  if (notifyOn()) {
    pref.set("notify", "0"); pushActive = false;
    await pushUnsubscribe().catch(() => {});
    toast("Notifications désactivées sur cet appareil.");
  } else if (!notifySupported()) toast("Les notifications du navigateur demandent une adresse en https://.", true);
  else {
    const answer = await Notification.requestPermission();
    if (answer === "granted") {
      pref.set("notify", "1");
      try { pushActive = await pushSubscribe(); } catch { pushActive = false; }
      show({ title: "Notifications activées", body: pushActive ? "Vous serez prévenu même quand le site est fermé." : "Vous serez prévenu tant que le site reste ouvert dans un onglet." }, true);
    } else toast("Notifications refusées. Vous pouvez les autoriser depuis le cadenas de la barre d'adresse.", true);
  }
  renderNotify(); renderAutos();
}

// Notification système si elle est active et que la page n'est pas au premier plan ; sinon message dans la page.
async function show(notice, force = false) {
  const background = document.hidden || !document.hasFocus();
  if (pushActive && !force) { if (background) return; }
  else if (notifyOn() && (force || background)) {
    const options = { body: notice.body || "", tag: `colis-${notice.id || "info"}`, icon: "/static/icon.svg" };
    try {
      if (worker) await worker.showNotification(notice.title, options);
      else new Notification(notice.title, options).onclick = () => window.focus();
      return;
    } catch { /* on retombe sur le message dans la page */ }
  }
  toast(notice.body && notice.body !== notice.title ? `${notice.title} · ${notice.body}` : notice.title);
}

let lastNotice = null;
async function skipOwnNotices() {
  if (lastNotice === null) return;
  try {
    const response = await fetch("/api/notices");
    if (response.ok) { lastNotice = (await response.json()).latest; pref.set("lastNotice", String(lastNotice)); }
  } catch { /* sans gravité */ }
}
async function pollNotices() {
  try {
    if (lastNotice === null) {
      const stored = Number(pref.get("lastNotice"));
      const { latest } = await api("/api/notices");
      lastNotice = stored > 0 && stored <= latest ? stored : latest;
    }
    const { items } = await api(`/api/notices?after=${lastNotice}`);
    if (!items.length) return;
    lastNotice = items[items.length - 1].id;
    pref.set("lastNotice", String(lastNotice));
    if (items.length > 3) show({ id: lastNotice, title: `${items.length} mises à jour de vos colis`, body: items[items.length - 1].title });
    else items.forEach((item) => show(item));
    load(true);
  } catch { /* nouvel essai au prochain passage */ }
}
$("notify-toggle").addEventListener("click", toggleNotify);
$("notify-test").addEventListener("click", async () => {
  if (!pushActive) return show({ title: "Casque audio : En cours de livraison", body: "Exemple de notification." }, true);
  try { toast((await api("/api/push/test", { method: "POST" })).message); } catch (error) { toast(error.message, true); }
});

// ---------- compte Amazon ----------
function renderAmazon() {
  const s = state.settings;
  $("set-amazon-domain").value = s.amazon_domain || "amazon.fr";
  $("set-amazon-hour").value = String(s.amazon_hour ?? 10);
  $("set-amazon-cookies").value = "";
  $("set-amazon-cookies").placeholder = s.amazon_set ? "Session enregistrée. Collez de nouveaux cookies pour la remplacer." : "session-id=…; at-acbfr=…";
  $("amazon-link").textContent = s.amazon_set ? "Remplacer et synchroniser" : "Relier et synchroniser";
  $("amazon-unlink").hidden = !s.amazon_set;
  for (const [id, tip] of [["amazon-sync", "Lit la première page de vos commandes"],
    ["amazon-full", "Relit 3 mois de commandes, y compris celles déjà livrées"]]) {
    $(id).disabled = !s.amazon_set;
    $(id).title = s.amazon_set ? tip : "Reliez d'abord votre compte Amazon";
  }
  const line = $("amazon-state");
  line.classList.toggle("err", Boolean(s.amazon_set && s.amazon_error));
  line.textContent = !s.amazon_set ? "Aucun compte relié."
    : s.amazon_error ? s.amazon_error
      : s.amazon_last_sync ? `Relié · dernière synchronisation ${ago(s.amazon_last_sync)}.` : "Relié, pas encore synchronisé.";
  if (s.amazon_set && s.amazon_next) line.textContent += ` Prochaine synchronisation automatique : ${nextLabel(s.amazon_next)}.`;
  else if (s.amazon_set && s.amazon_hour < 0) line.textContent += " Synchronisation automatique désactivée.";
}
function nextLabel(iso) {
  const when = new Date(iso), today = new Date();
  const tomorrow = new Date(today); tomorrow.setDate(today.getDate() + 1);
  const time = when.toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" });
  if (when.toDateString() === today.toDateString()) return `aujourd'hui à ${time}`;
  if (when.toDateString() === tomorrow.toDateString()) return `demain à ${time}`;
  return `${when.toLocaleDateString("fr-FR", { weekday: "long", day: "numeric", month: "long" })} à ${time}`;
}
$("set-amazon-hour").addEventListener("change", async (e) => {
  try {
    state.settings = await api("/api/settings", { method: "PUT", body: { amazon_hour: Number(e.target.value) } });
    toast(Number(e.target.value) < 0 ? "Synchronisation Amazon automatique désactivée." : `Amazon sera synchronisé une fois par jour vers ${e.target.value} h.`);
  } catch (error) { toast(error.message, true); }
  renderAmazon();
});
async function amazonSync(button, full = false) {
  const label = button.textContent;
  button.disabled = true;
  if (full) button.textContent = "Récupération en cours…";
  try { toast((await api(`/api/amazon/sync${full ? "?full=true" : ""}`, { method: "POST" })).message); }
  catch (error) { toast(error.message, true); }
  try { state.settings = await api("/api/settings"); } catch { /* affichage inchangé */ }
  renderAmazon(); await load();
  button.textContent = label;
  button.disabled = false;
}
$("amazon-link").addEventListener("click", async (e) => {
  const button = e.currentTarget;
  const cookies = $("set-amazon-cookies").value.trim();
  if (!cookies && !state.settings.amazon_set) { toast("Collez d'abord les cookies de votre session Amazon (voir le guide).", true); return; }
  try {
    const body = { amazon_domain: $("set-amazon-domain").value };
    if (cookies) body.amazon_cookies = cookies;
    state.settings = await api("/api/settings", { method: "PUT", body });
  } catch (error) { toast(error.message, true); return; }
  await amazonSync(button);
});
$("amazon-sync").addEventListener("click", (e) => amazonSync(e.currentTarget));
$("amazon-full").addEventListener("click", (e) => amazonSync(e.currentTarget, true));
$("amazon-unlink").addEventListener("click", async () => {
  try { state.settings = await api("/api/settings", { method: "PUT", body: { amazon_cookies: "" } }); toast("Compte Amazon délié. Les colis déjà suivis restent."); }
  catch (error) { toast(error.message, true); }
  renderAmazon(); await load();
});

// ---------- boîtes mail ----------
async function loadMailboxes() {
  let accounts = [];
  try { accounts = await api("/api/mail-accounts"); } catch (error) { toast(error.message, true); }
  for (const [id, tip] of [["test-mail", "Relève les nouveaux e-mails de toutes les boîtes"],
    ["mail-full", "Relit les e-mails des 30 derniers jours, même ceux déjà lus"]]) {
    $(id).disabled = !accounts.length;
    $(id).title = accounts.length ? tip : "Reliez d'abord une boîte mail";
  }
  $("mail-list").innerHTML = accounts.map((a) => `
    <li class="${a.last_error ? "err" : ""}">
      <div><strong>${esc(a.user)}</strong>
        <small>${esc(a.last_error || `${a.host} · ${a.last_checked_at ? "relevée " + ago(a.last_checked_at) : "pas encore relevée"}`)}</small></div>
      <button class="icon-btn" type="button" data-mail-remove="${a.id}" aria-label="Retirer ${esc(a.user)}" title="Retirer cette boîte">
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg></button>
    </li>`).join("");
  if (state.settings.mail_count !== accounts.length) { state.settings.mail_count = accounts.length; renderAutos(); }
}

async function addMailbox() {
  const user = $("mail-user").value.trim(), password = $("mail-password").value;
  if (!user || !password) { toast("Indiquez l'adresse e-mail et son mot de passe d'application.", true); return; }
  const button = $("mail-add");
  button.disabled = true; button.textContent = "Connexion à la boîte…";
  try {
    const result = await api("/api/mail-accounts", { method: "POST", body: {
      user, password, host: $("mail-host").value.trim(), folder: $("mail-folder").value.trim() || "INBOX" } });
    for (const id of ["mail-user", "mail-password", "mail-host", "mail-folder"]) $(id).value = "";
    if (result.ok) toast(result.message);
    else toast(`Boîte enregistrée, mais la relève a échoué : ${result.message}`, true);
    await loadMailboxes();
    await load();
  } catch (error) { toast(error.message.includes("Vérifiez") ? "Cette adresse e-mail n'a pas l'air valide." : error.message, true); }
  button.disabled = false; button.textContent = "Relier cette boîte";
}
$("mail-add").addEventListener("click", addMailbox);
for (const id of ["mail-user", "mail-password", "mail-host", "mail-folder"]) {
  $(id).addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); addMailbox(); } });
}
$("mail-list").addEventListener("click", async (e) => {
  const button = e.target.closest("[data-mail-remove]");
  if (!button) return;
  try { await api(`/api/mail-accounts/${button.dataset.mailRemove}`, { method: "DELETE" }); toast("Boîte retirée."); await loadMailboxes(); await load(); }
  catch (error) { toast(error.message, true); }
});
$("test-mail").addEventListener("click", async (e) => {
  const button = e.currentTarget;
  button.disabled = true;
  try { toast((await api("/api/mail-accounts/check", { method: "POST" })).message); await load(); }
  catch (error) { toast(error.message, true); }
  await loadMailboxes();
  button.disabled = false;
});
$("mail-full").addEventListener("click", async (e) => {
  const button = e.currentTarget;
  button.disabled = true; button.textContent = "Relecture en cours…";
  try { toast((await api("/api/mail-accounts/check?full=true", { method: "POST" })).message); await load(); }
  catch (error) { toast(error.message, true); }
  await loadMailboxes();
  button.textContent = "Tout relire (30 jours)"; button.disabled = false;
});
$("logout").addEventListener("click", async () => {
  try { await api("/api/logout", { method: "POST" }); } finally { location.replace("/login"); }
});

// ---------- démarrage ----------
(async function start() {
  try {
    const meta = await api("/api/meta");
    state.carriers = meta.carriers; state.statuses = meta.statuses;
    $("add-carrier").innerHTML = meta.carriers.map((c) => `<option value="${c.key}">${esc(c.name)}</option>`).join("");
    $("add-carrier").value = "other";
    await loadSettings();
    $("logout").hidden = !state.settings.auth_enabled;
    await load();
  } catch (error) { toast(error.message, true); }
  setInterval(() => load(true), 60000);
  pushResume();
  pollNotices();
  setInterval(pollNotices, 15000);
})();
