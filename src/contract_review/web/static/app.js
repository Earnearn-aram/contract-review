"use strict";

// Start review, review in progress, redline ready - and the states between -
// driven by one job id. The id lives in the URL fragment so a reload rejoins a
// running review instead of starting a second one. Built to clerk-design-02/
// (see its DESIGN.md for the look); the rules about what the page may claim are
// this file's, and CLAUDE.md lists where they overrule the reference.

const SVG_NS = "http://www.w3.org/2000/svg";
const MAX_BYTES = 20 * 1024 * 1024;
const MAX_MB = MAX_BYTES / (1024 * 1024);
const POLL_MS = 2000;
// Long enough to read without hurrying, short enough that the row is visibly
// alive between polls.
const THINK_MS = 7000;
// When a running stage starts to read as slow. A calm note, not an alarm: the
// review is still running, and no upper bound is claimed because none is known.
const SLOW_SECONDS = 5 * 60;
// How long a finished review's files are kept when nobody downloads them - the
// longest of the windows in `app.py::_sweep_forever` and the upload notice.
const RETENTION_MS = 15 * 60 * 1000;
const FIELDS = ["contract", "template", "checklist"];
const SEVERITY_RANK = { critical: 0, high: 1, medium: 2, low: 3 };
const SEVERITIES = Object.keys(SEVERITY_RANK);
const IS_MAC = /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent);
const LAPTOP = window.matchMedia("(min-width: 1024px)");

const state = {
  type: null,
  // slug -> {slug, label, has_playbook}, so a reload that rejoins a review can
  // still name its type, which the status snapshot carries only as a slug.
  types: {},
  order: [],
  files: { contract: null, template: null, checklist: null },
  jobId: null,
  view: null,
  timer: null,
  tick: null,
  // Bumped by every stopPolling. A status request carries the value it started
  // under, and its answer is dropped if that has moved on - so a poll still in
  // flight when the review finished cannot land afterwards and repaint it.
  polls: 0,
  // The upload in flight (an XMLHttpRequest, for its progress events), and how
  // far it has got, or null.
  upload: null,
  uploaded: null,
  // The running stage's elapsed seconds as the server last reported them, the
  // finished stages' total, and the local time they arrived. Between polls the
  // clocks advance from this, so the numbers stay the server's.
  live: null,
  // The lines true for this run, or null when no stage is rotating them.
  think: null,
  // Which attached files came back from browser memory rather than being
  // picked this visit - shown on the row, so none shapes a review unseen.
  remembered: { template: false, checklist: false },
  // The type the attached template and checklist were chosen for.
  filesFor: null,
  // The finished review: its findings as listed, the filter and the selection.
  findings: [],
  filter: "all",
  current: 0,
  menuActive: -1,
  // Where focus goes back to when a dialog closes.
  returnFocus: null,
};

const el = (id) => document.getElementById(id);

function node(tag, className, text) {
  const n = document.createElement(tag);
  if (className) n.className = className;
  if (text !== undefined) n.textContent = text;
  return n;
}

function svg(className, ...paths) {
  const root = document.createElementNS(SVG_NS, "svg");
  root.setAttribute("viewBox", "0 0 24 24");
  root.setAttribute("aria-hidden", "true");
  if (className) root.setAttribute("class", className);
  for (const d of paths) {
    const path = document.createElementNS(SVG_NS, "path");
    path.setAttribute("d", d);
    root.appendChild(path);
  }
  return root;
}

const CHECK = "M5 12.5l4.5 4.5L19 7.5";

// Black disc with a white check: done, or selected. Never coral - early
// feedback read coral success as an error - and never used for a problem.
function disc(extra) {
  const box = node("span", extra ? `disc ${extra}` : "disc");
  box.setAttribute("aria-hidden", "true");
  box.appendChild(svg(null, CHECK));
  return box;
}

// An outlined deep-coral "!": a problem. Distinct from the disc on purpose.
function bang() {
  const box = node("span", "bang", "!");
  box.setAttribute("aria-hidden", "true");
  return box;
}

function show(name) {
  state.view = name;
  for (const view of document.querySelectorAll(".view")) {
    view.hidden = view.id !== `view-${name}`;
  }
  el("main").scrollTop = 0;
  window.scrollTo({ top: 0 });
}

function requestError(status, body) {
  const error = new Error((body && body.message) || `Request failed (${status}).`);
  error.status = status;
  error.code = body && body.code;
  // Which upload the server objected to, so the message lands on that row.
  error.file = body && body.file;
  return error;
}

// Signed out mid-visit - the session lapsed, or the password was changed. Off to
// the sign-in page, which brings the reader back here, #job and all. Never
// settles, so nothing behind it paints an error on the way out.
function signIn() {
  const here = window.location.pathname + window.location.search + window.location.hash;
  window.location.assign(`/login?next=${encodeURIComponent(here)}`);
  return new Promise(() => {});
}

// The download and report are plain links, and a plain link cannot be caught on
// a 401: after the session lapses it would save the JSON error as the file.
// Ask first; `api` sends the page to sign in if the answer is no.
async function follow(event) {
  const link = event.currentTarget;
  if (!link.href) return;
  event.preventDefault();
  try {
    await api("/api/session");
  } catch {
    // Unreachable server: let the link itself report that.
  }
  window.location.assign(link.href);
}

async function api(path, opts) {
  const res = await fetch(path, opts);
  if (res.status === 401) return signIn();
  const type = res.headers.get("content-type") || "";
  const body = type.includes("application/json") ? await res.json().catch(() => null) : null;
  if (!res.ok) throw requestError(res.status, body);
  return body;
}

function plural(count, one, many) {
  return `${count} ${count === 1 ? one : many}`;
}

function mmss(seconds) {
  const whole = Math.max(0, Math.round(seconds));
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, "0")}`;
}

function thousands(value) {
  return value.toLocaleString();
}

function kb(bytes) {
  return `${Math.max(1, Math.round(bytes / 1024))} KB`;
}

// Small conveniences kept in this browser only. Every failure - a private
// window, storage blocked - degrades to not remembering, never a broken page.
function stored(key, fallback) {
  try {
    const raw = window.localStorage.getItem(key);
    return raw === null ? fallback : JSON.parse(raw);
  } catch {
    return fallback;
  }
}

function store(key, value) {
  try {
    window.localStorage.setItem(key, JSON.stringify(value));
  } catch {
    // Not remembered; nothing else depends on it.
  }
}

// --- contract type -------------------------------------------------------------

async function loadTypes() {
  const types = await api("/api/contract-types");
  state.order = types;
  state.types = Object.fromEntries(types.map((type) => [type.slug, type]));

  const menu = el("type-menu");
  menu.textContent = "";
  types.forEach((type, index) => menu.appendChild(typeOption(type, index)));

  const list = el("type-list");
  list.textContent = "";
  for (const type of types) list.appendChild(typeRow(type));

  // DESIGN.md: the dropdown defaults to the last-used playbook.
  const last = state.types[stored("clerk.type", "")];
  pickType(last || types[0]);
}

function typeOption(type, index) {
  const option = node("li", "select-option");
  option.id = `opt-${type.slug}`;
  option.setAttribute("role", "option");
  option.setAttribute("aria-selected", "false");
  option.appendChild(node("span", null, type.label));
  // Name what is missing: a type with no playbook reviews on the documents alone.
  if (!type.has_playbook) option.appendChild(node("span", "tag", "No playbook yet"));
  option.appendChild(svg("tick", CHECK));
  option.addEventListener("mousedown", (event) => event.preventDefault());
  option.addEventListener("click", () => {
    pickType(type);
    closeMenu(true);
  });
  option.addEventListener("mousemove", () => setActive(index));
  return option;
}

// A real radio inside each row, so the group gets arrow keys, focus and the
// radiogroup semantics for free; the row is only drawn to look like the design.
function typeRow(type) {
  const row = node("label", "type");
  row.htmlFor = `t-${type.slug}`;

  const radio = node("input");
  radio.type = "radio";
  radio.name = "contract-type";
  radio.id = `t-${type.slug}`;
  radio.value = type.slug;
  radio.addEventListener("change", () => pickType(type));

  const mark = node("span", "radio");
  mark.setAttribute("aria-hidden", "true");
  mark.appendChild(svg(null, CHECK));

  row.append(radio, mark, node("span", "type-name", type.label));
  if (!type.has_playbook) row.appendChild(node("span", "tag", "No playbook yet"));
  return row;
}

function pickType(type) {
  if (!type) return;
  state.type = type;
  store("clerk.type", type.slug);

  el("type-button-text").textContent = type.label;
  for (const option of el("type-menu").children) {
    option.setAttribute("aria-selected", String(option.id === `opt-${type.slug}`));
  }
  for (const row of document.querySelectorAll(".type")) {
    const input = row.querySelector("input");
    input.checked = input.value === type.slug;
    row.classList.toggle("is-picked", input.checked);
  }
  el("to-upload").disabled = false;

  // A template belongs to the law it was chosen for; carried across to another
  // type it would be compared against the wrong standard form.
  if (state.filesFor !== type.slug) {
    for (const field of REMEMBERED) clearSlot(field);
    state.filesFor = type.slug;
    restoreRemembered();
  }
  renderChosen();
  refreshStart();
}

function renderChosen() {
  if (!state.type) return;
  el("chosen-label").textContent = state.type.label;
  const note = el("chosen-playbook");
  note.hidden = state.type.has_playbook;
  note.textContent = "No playbook ships for this type yet, so it is reviewed on your documents alone.";
  el("checklist-why").textContent = state.type.has_playbook
    ? "Positions specific to this deal. Stacks on top of the playbook."
    : "Positions specific to this deal. Used on its own, since this type ships no playbook.";
}

// The listbox: a button with aria-haspopup, and a menu whose options carry
// aria-selected. Arrow keys move, Enter picks, Esc closes.
function menuOpen() {
  return el("type-button").getAttribute("aria-expanded") === "true";
}

function openMenu() {
  if (!state.order.length) return;
  el("type-button").setAttribute("aria-expanded", "true");
  const menu = el("type-menu");
  menu.hidden = false;
  setActive(Math.max(0, state.order.indexOf(state.type)));
  menu.focus();
}

function closeMenu(refocus) {
  el("type-button").setAttribute("aria-expanded", "false");
  el("type-menu").hidden = true;
  el("type-menu").removeAttribute("aria-activedescendant");
  if (refocus) el("type-button").focus();
}

function setActive(index) {
  state.menuActive = index;
  const options = [...el("type-menu").children];
  options.forEach((option, i) => option.classList.toggle("is-active", i === index));
  if (options[index]) el("type-menu").setAttribute("aria-activedescendant", options[index].id);
}

function wireMenu() {
  const button = el("type-button");
  const menu = el("type-menu");
  // Keep focus on the open menu through the press, or its blur would close it
  // and this click would open it straight back up.
  button.addEventListener("mousedown", (event) => {
    if (menuOpen()) event.preventDefault();
  });
  button.addEventListener("click", () => (menuOpen() ? closeMenu(true) : openMenu()));
  button.addEventListener("keydown", (event) => {
    if (["ArrowDown", "ArrowUp"].includes(event.key)) {
      event.preventDefault();
      openMenu();
    }
  });
  menu.addEventListener("keydown", (event) => {
    const last = state.order.length - 1;
    if (event.key === "ArrowDown") setActive(Math.min(last, state.menuActive + 1));
    else if (event.key === "ArrowUp") setActive(Math.max(0, state.menuActive - 1));
    else if (event.key === "Home") setActive(0);
    else if (event.key === "End") setActive(last);
    else if (event.key === "Enter" || event.key === " ") {
      pickType(state.order[state.menuActive]);
      closeMenu(true);
    } else if (event.key === "Escape") closeMenu(true);
    else if (event.key === "Tab") return closeMenu(false);
    else return;
    event.preventDefault();
    event.stopPropagation();
  });
  menu.addEventListener("blur", () => closeMenu(false));
}

// Narrow screens take the start screen in two steps, as the design draws them.
function setStartStep(step) {
  const view = el("view-start");
  view.dataset.step = step;
  el("step-type").className = step === "type" ? "step is-current" : "step is-done";
  el("step-docs").className = step === "docs" ? "step is-current" : "step";
  const typeMark = el("step-type").querySelector(".step-mark");
  typeMark.textContent = "";
  if (step === "docs") typeMark.appendChild(svg(null, CHECK));
  el("main").scrollTop = 0;
  window.scrollTo({ top: 0 });
}

// --- remembered documents ----------------------------------------------------
//
// The template and checklist are usually the same from one review to the next,
// so this browser keeps them. Only this browser: the site has one shared
// password, so to the server every visitor is the same person, and a template
// kept there would be handed to whoever reviewed next. The server still deletes
// everything after each review, as the upload notice says.
//
// Keyed by contract type, because a template belongs to the law it was chosen
// for. The contract itself is never kept: it is the one document that changes
// every time, and the most sensitive.
//
// IndexedDB rather than localStorage, which holds only strings and caps near
// 5 MB against a 20 MB upload limit.

const MEMORY_DB = "clerk-review";
const MEMORY_STORE = "documents";
const REMEMBERED = ["template", "checklist"];

function openMemory() {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(MEMORY_DB, 1);
    request.onupgradeneeded = () => request.result.createObjectStore(MEMORY_STORE);
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}

async function memory(mode, operate) {
  try {
    const db = await openMemory();
    return await new Promise((resolve, reject) => {
      const tx = db.transaction(MEMORY_STORE, mode);
      const request = operate(tx.objectStore(MEMORY_STORE));
      tx.oncomplete = () => {
        db.close();
        resolve(request.result);
      };
      tx.onerror = tx.onabort = () => {
        db.close();
        reject(tx.error);
      };
    });
  } catch {
    return undefined;
  }
}

const memoryKey = (field, slug) => `${field}:${slug}`;
const remember = (field, slug, file) =>
  memory("readwrite", (store) => store.put(file, memoryKey(field, slug)));
const recall = (field, slug) => memory("readonly", (store) => store.get(memoryKey(field, slug)));
const forget = (field, slug) => memory("readwrite", (store) => store.delete(memoryKey(field, slug)));

async function restoreRemembered() {
  const slug = state.type.slug;
  for (const field of REMEMBERED) {
    if (state.files[field]) continue;
    const file = await recall(field, slug);
    // Checked again after the await: storage answers asynchronously, and in
    // the meantime the reviewer may have attached a file themselves - which
    // must win - or picked another type.
    if (!(file instanceof File) || state.files[field] || state.type?.slug !== slug) continue;
    state.files[field] = file;
    state.remembered[field] = true;
    renderSlot(field);
  }
}

function clearSlot(field) {
  state.files[field] = null;
  if (field in state.remembered) state.remembered[field] = false;
  const input = slotOf(field).querySelector("input[type=file]");
  if (input) input.value = "";
  slotError(field, null);
  renderSlot(field);
}

// --- documents -------------------------------------------------------------------

const slotOf = (field) => document.querySelector(`.slot[data-field="${field}"]`);

function wireSlots() {
  for (const slot of document.querySelectorAll(".slot")) {
    const field = slot.dataset.field;
    const input = slot.querySelector("input[type=file]");
    input.addEventListener("change", () => takeFile(field, input.files[0]));

    // Without this a remembered template could never be dropped: it would come
    // back on every visit, and a review without one would be impossible.
    slot.querySelector('[data-role="remove"]').addEventListener("click", () => {
      if (state.type && REMEMBERED.includes(field)) forget(field, state.type.slug);
      clearSlot(field);
      refreshStart();
    });
  }
  slotOf("contract")
    .querySelector('[data-role="cancel"]')
    .addEventListener("click", () => state.upload && state.upload.abort());
}

// DESIGN.md: drop files anywhere on the start screen and they are sorted into
// the right row by name. A browser does not reveal names until the drop, so the
// overlay says the rule rather than where this particular file will land.
function fieldFor(name) {
  const lower = name.toLowerCase();
  if (lower.includes("template")) return "template";
  if (lower.includes("checklist") || lower.includes("notes")) return "checklist";
  return "contract";
}

function wireDrop() {
  let depth = 0;
  const overlay = el("drop-overlay");
  const carriesFiles = (event) => [...(event.dataTransfer?.types || [])].includes("Files");
  window.addEventListener("dragenter", (event) => {
    if (!carriesFiles(event) || state.view !== "start" || state.uploaded !== null) return;
    depth += 1;
    overlay.hidden = false;
  });
  window.addEventListener("dragleave", () => {
    depth = Math.max(0, depth - 1);
    if (depth === 0) overlay.hidden = true;
  });
  // Always claimed, so a file dropped anywhere else never navigates the tab
  // away from a running review.
  window.addEventListener("dragover", (event) => event.preventDefault());
  window.addEventListener("drop", (event) => {
    event.preventDefault();
    depth = 0;
    overlay.hidden = true;
    if (state.view !== "start" || state.uploaded !== null) return;
    const files = [...(event.dataTransfer?.files || [])];
    if (!files.length) return;
    setStartStep("docs");
    for (const file of files) {
      const field = fieldFor(file.name);
      // Mirror the drop into the real input so the picker and the form agree
      // on one source of truth, and clearing one clears both.
      const carrier = new DataTransfer();
      carrier.items.add(file);
      slotOf(field).querySelector("input[type=file]").files = carrier.files;
      takeFile(field, file);
    }
  });
}

// Says what they gave, what is needed, and how to fix it. Fast feedback only:
// the server repeats every one of these, and adds the checks a browser cannot.
function whyRejected(file) {
  const name = file.name.toLowerCase();
  if (!name.endsWith(".docx")) {
    if (name.endsWith(".pdf")) return "is a PDF. Save it as a Word .docx and add it again.";
    if (name.endsWith(".doc")) return "is an older Word .doc file. Save it as .docx and add it again.";
    return "is not a Word .docx file. Save it as .docx and add it again.";
  }
  if (file.size > MAX_BYTES) {
    const mb = (file.size / (1024 * 1024)).toFixed(file.size < 100 * 1024 * 1024 ? 1 : 0);
    return `is ${mb} MB. The limit is ${MAX_MB} MB — try removing embedded images or schedules.`;
  }
  if (file.size === 0) return "is empty. Add a .docx that has the contract text in it.";
  return null;
}

function takeFile(field, file) {
  if (!file) return;
  const problem = whyRejected(file);
  if (problem) {
    state.files[field] = null;
    renderSlot(field);
    refreshStart();
    return slotError(field, problem, file.name);
  }
  state.files[field] = file;
  if (field in state.remembered) state.remembered[field] = false;
  if (REMEMBERED.includes(field) && state.type) remember(field, state.type.slug, file);
  slotError(field, null);
  renderSlot(field);
  uploadError(null);
  refreshStart();
}

function slotError(field, message, fileName) {
  const slot = slotOf(field);
  const box = slot.querySelector('[data-role="error"]');
  slot.classList.toggle("has-error", Boolean(message));
  box.hidden = !message;
  box.textContent = "";
  if (!message) return;
  box.appendChild(bang());
  const text = node("span");
  text.append(node("strong", null, "This file can’t be reviewed. "));
  if (fileName) text.append(node("span", "ref", fileName), " ");
  text.append(message);
  box.appendChild(text);
}

function renderSlot(field) {
  const slot = slotOf(field);
  const file = state.files[field];
  const line = slot.querySelector('[data-role="file"]');
  const uploading = field === "contract" && state.uploaded !== null;

  line.hidden = !file;
  line.textContent = "";
  if (file) {
    if (!uploading) line.appendChild(disc("disc-sm"));
    line.appendChild(node("span", "ref", file.name));
    // "Added", not "Uploaded": nothing leaves this browser until Start review.
    const size = uploading ? `Uploading… ${Math.round(state.uploaded * 100)}%` : `Added · ${kb(file.size)}`;
    const kept = state.remembered[field] ? " · remembered from last time" : "";
    line.appendChild(node("span", "slot-size", size + kept));
  }

  const progress = slot.querySelector('[data-role="progress"]');
  if (progress) {
    progress.hidden = !uploading;
    if (uploading) progress.querySelector(".bar-fill").style.width = `${state.uploaded * 100}%`;
  }

  const browse = slot.querySelector('[data-role="browse"]');
  slot.querySelector('[data-role="browse-text"]').textContent = file ? "Replace" : "Browse";
  browse.hidden = uploading;
  const cancel = slot.querySelector('[data-role="cancel"]');
  if (cancel) cancel.hidden = !uploading;
  slot.querySelector('[data-role="remove"]').hidden = !file || uploading;
  paintOpenHint();
}

// The ⌘O chip sits on the row the shortcut will open: the first empty one.
function nextEmptyField() {
  return FIELDS.find((field) => !state.files[field]) || null;
}

function paintOpenHint() {
  const target = nextEmptyField();
  for (const field of FIELDS) {
    const chip = slotOf(field).querySelector('[data-role="kbd"]');
    chip.textContent = IS_MAC ? "⌘O" : "Ctrl O";
    chip.hidden = field !== target;
  }
}

function refreshStart() {
  const ready = Boolean(state.type && state.files.contract) && state.uploaded === null;
  el("start").disabled = !ready;
  el("start-hint").textContent =
    state.uploaded !== null ? "Uploading…" : state.files.contract ? "Usually 2–4 minutes" : "Add the contract to start.";
}

function uploadError(message) {
  const banner = el("upload-error");
  banner.hidden = !message;
  banner.textContent = message || "";
}

// XMLHttpRequest rather than fetch for the one request that carries the files:
// fetch reports no upload progress, and the uploading state needs a real figure.
function send(body) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    state.upload = xhr;
    xhr.open("POST", "/api/jobs");
    xhr.upload.onprogress = (event) => {
      if (!event.lengthComputable) return;
      state.uploaded = event.loaded / event.total;
      renderSlot("contract");
    };
    xhr.onload = () => {
      let parsed = null;
      try {
        parsed = JSON.parse(xhr.responseText);
      } catch {
        parsed = null;
      }
      if (xhr.status === 401) signIn();
      else if (xhr.status >= 200 && xhr.status < 300) resolve(parsed);
      else reject(requestError(xhr.status, parsed));
    };
    xhr.onerror = () => reject(new Error("Could not reach the server. Check your connection and try again."));
    xhr.onabort = () => {
      const error = new Error("Upload cancelled.");
      error.aborted = true;
      reject(error);
    };
    xhr.send(body);
  });
}

async function start() {
  if (!state.type || !state.files.contract || state.uploaded !== null) return;
  const body = new FormData();
  body.append("contract_type", state.type.slug);
  body.append("contract", state.files.contract);
  if (state.files.template) body.append("template", state.files.template);
  if (state.files.checklist) body.append("checklist", state.files.checklist);

  uploadError(null);
  state.uploaded = 0;
  renderSlot("contract");
  refreshStart();
  try {
    const created = await send(body);
    state.jobId = created.job_id;
    history.replaceState(null, "", `#job=${created.job_id}`);
    el("running-name").textContent = state.files.contract.name;
    show("running");
    renderSidebar("running", null);
    poll();
  } catch (error) {
    // A retry from the stopped screen lands here too; the start screen is where
    // the reason can be read and the files are still attached.
    enterStart("docs");
    if (!error.aborted) {
      if (error.file && FIELDS.includes(error.file)) slotError(error.file, error.message);
      else uploadError(error.message);
    }
  } finally {
    state.upload = null;
    state.uploaded = null;
    renderSlot("contract");
    refreshStart();
  }
}

function enterStart(step) {
  show("start");
  setStartStep(step);
  renderSidebar("start", null);
}

// --- review in progress ------------------------------------------------------------

// One request at a time: the next poll is scheduled only once the last one has
// answered. On an interval, a slow answer could arrive after a later one that
// had already rendered the finished review, and flip it back to running.
function poll() {
  stopPolling();
  const generation = state.polls;
  const next = async () => {
    if (await tick(generation)) state.timer = window.setTimeout(next, POLL_MS);
  };
  next();
  // The poll is every two seconds; a clock that only moved that often reads as
  // stuck, which is the opposite of what it is for.
  state.tick = window.setInterval(paintClocks, 1000);
}

function stopPolling() {
  state.polls += 1;
  if (state.timer) window.clearTimeout(state.timer);
  if (state.tick) window.clearInterval(state.tick);
  state.timer = null;
  state.tick = null;
  state.live = null;
  state.think = null;
}

// Whether to keep polling. Every answer is checked against the generation it
// was asked under before it touches the page.
async function tick(generation) {
  let status;
  try {
    status = await api(`/api/jobs/${state.jobId}`);
  } catch (error) {
    if (generation !== state.polls) return false;
    stopPolling();
    if (error.status === 404) gone();
    else fail("Lost contact with the server", error.message, "Review");
    return false;
  }
  if (generation !== state.polls) return false;

  if (status.status === "queued" || status.status === "running") {
    renderRunning(status);
    return true;
  }
  stopPolling();
  if (status.status === "failed") renderRunning(status);
  else renderDone(status);
  return false;
}

const typeOf = (status) => (status ? state.types[status.contract_type] || null : null);

function hasPlaybook(status) {
  const type = typeOf(status);
  return type ? type.has_playbook : null;
}

// The design's wording, on the pipeline's four real stages. The design draws a
// fifth, "Finding the clauses", with a clause count: the pipeline has no such
// stage and never counts clauses, so it is left out rather than faked.
function stageLabel(stage, status) {
  switch (stage.name) {
    case "reading":
      return "Reading the document";
    case "analyzing":
      return hasPlaybook(status) === false ? "Checking the clauses" : "Checking clauses against the playbook";
    case "redlining":
      return "Drafting tracked changes";
    case "finalizing":
      return "Building the Word file";
    default:
      return stage.label;
  }
}

// The sidebar's shorter name for the stage that is running.
function stageShort(stage, status) {
  if (!stage) return "Starting";
  if (stage.name === "analyzing") return hasPlaybook(status) === false ? "Checking the clauses" : "Checking the playbook";
  return stageLabel(stage, status);
}

// Seconds the finished stages took, which is also the run time: the stats line,
// the sidebar and the drawer all add up the same numbers, so they agree.
function stageTotal(status) {
  return status.stages.reduce((sum, stage) => sum + (stage.seconds ?? 0), 0);
}

function runningLede(status) {
  const type = typeOf(status);
  const parts = [];
  if (type) parts.push(type.label, type.has_playbook ? "playbook applied" : "no playbook");
  parts.push(status.template_supplied ? "with a template" : "no template");
  return parts.join(" · ");
}

function renderRunning(status) {
  if (state.view !== "running") show("running");
  const failed = status.status === "failed";
  if (status.contract_name) el("running-name").textContent = status.contract_name;
  el("running-eyebrow").textContent = failed ? "Review stopped" : "Review in progress";
  el("running-title").textContent = failed ? "The review stopped" : "Reviewing the contract";
  el("running-lede").textContent = runningLede(status);
  el("keep-open").hidden = failed;
  el("stopped-actions").hidden = !failed;
  el("elapsed-note").textContent = failed ? "ran before it stopped" : "elapsed · usually 2–4 min";
  // Try again resubmits the files this page still holds. After a reload it
  // holds none, and a button that cannot keep its promise is left out.
  el("try-again").hidden = !state.files.contract;

  // The share of stages done. Coarse on purpose: the long stage is one model
  // call that reports nothing until it returns, so there is nothing finer to show.
  const done = status.stages.filter((stage) => stage.state === "done").length;
  const percent = Math.round((done / status.stages.length) * 100);
  el("progress-fill").style.width = `${percent}%`;
  el("progress").setAttribute("aria-valuenow", String(percent));

  // The stage a failure is pinned to: whichever was running when it stopped.
  const stoppedAt = failed
    ? status.stages.find((stage) => stage.state === "running") ||
      status.stages.find((stage) => stage.state !== "done")
    : null;
  const runningStage = failed ? null : status.stages.find((stage) => stage.state === "running") || null;

  const list = el("stages");
  list.textContent = "";
  state.live = null;
  state.think = null;
  let finished = 0;
  for (const stage of status.stages) {
    const stopped = stage === stoppedAt;
    const running = stage === runningStage;
    if (!running && stage.seconds !== null && stage.seconds !== undefined) finished += stage.seconds;
    const row = node("li", `stage is-${stopped ? "stopped" : running ? "running" : stage.state === "done" ? "done" : "pending"}`);
    if (running) row.setAttribute("aria-current", "step");

    row.appendChild(stageMark(stopped ? "stopped" : running ? "running" : stage.state));

    const text = node("span", "stage-text");
    text.appendChild(node("span", "stage-name", stageLabel(stage, status)));
    if (stopped) {
      text.appendChild(
        node(
          "span",
          "stage-stopped",
          state.files.contract ? "The review stopped here. Your files are still loaded." : "The review stopped here.",
        ),
      );
      if (status.error) text.appendChild(node("span", "stage-why", status.error));
    } else {
      const detail = stageDetail(stage, status, running);
      if (detail) {
        const live = running && stage.name === "analyzing";
        const line = node("span", live ? "stage-detail stage-live" : "stage-detail", detail);
        if (live) line.setAttribute("aria-live", "polite");
        text.appendChild(line);
      }
      if (running && stage.seconds !== null && stage.seconds !== undefined && stage.seconds >= SLOW_SECONDS) {
        text.appendChild(
          node(
            "span",
            "stage-slow",
            "Taking longer than usual. Long contracts can take a while — you can close this tab " +
              "and come back to this address.",
          ),
        );
      }
    }
    row.appendChild(text);

    // A clock on every stage that has started. The long stage is a single model
    // call that reports nothing between starting and finishing, so time is the
    // only thing we actually know about it. Seconds are the server's.
    const clock = node("span", "stage-clock");
    if (stage.seconds !== null && stage.seconds !== undefined && (stage.state !== "pending" || stopped)) {
      clock.textContent = mmss(stage.seconds);
    }
    row.appendChild(clock);
    if (running && stage.name === "analyzing") state.think = thinkingLines(status);
    list.appendChild(row);
  }

  const base = runningStage && runningStage.seconds !== null && runningStage.seconds !== undefined ? runningStage.seconds : 0;
  state.live = runningStage ? { base, finished, at: Date.now(), stage: runningStage, status } : null;
  el("elapsed-clock").textContent = mmss(finished + base);
  renderSidebar(failed ? "failed" : "running", status);
}

function stageMark(kind) {
  if (kind === "done") return disc();
  if (kind === "stopped") return bang();
  if (kind === "running") {
    const box = node("span", "disc-slot");
    box.appendChild(svg("spinner spin", "M21 12a9 9 0 0 0-9-9"));
    return box;
  }
  const ring = node("span", "ring");
  ring.setAttribute("aria-hidden", "true");
  return ring;
}

function stageDetail(stage, status, running) {
  // The reading stage's own detail names the playbook by slug; the line above
  // already says it in words, so it is not repeated here.
  if (stage.name === "reading") return "";
  // A real message from the pipeline - the escalation tier's "re-anchoring N
  // findings" - wins over anything written here, and is never papered over.
  if (stage.detail) return stage.detail;
  if (stage.name === "analyzing" && stage.state === "done" && status.found !== null) {
    return plural(status.found, "issue found", "issues found");
  }
  if (stage.name === "redlining" && status.found !== null) {
    if (stage.state === "done") return `${status.placed ?? 0} of ${status.found} placed`;
    if (running) return `${status.found} to place`;
  }
  if (stage.name === "analyzing" && running) return thinkingLine(thinkingLines(status));
  return "";
}

// Which line is showing is a function of the clock alone, so every repaint -
// the two-second poll or the one-second tick - lands on the same one.
function thinkingLine(lines) {
  return lines[Math.floor(Date.now() / THINK_MS) % lines.length];
}

// What the analyst stage is, said in the reviewer's language.
//
// Every line here is true of the whole stage no matter when it appears, because
// nothing tells us what the model is doing *right now*: the analyst is one
// `.invoke()` with `response_format=ClauseFindings`, so it starts and then
// returns minutes later with no signal in between. The design's "Weighing clause
// 27 of 42 — Intellectual property" would be invented, and a reviewer who reads
// that and gets no IP finding has been told something false about what was
// examined.
//
// They cycle rather than running start-to-finish and stopping: a one-way
// sequence would imply progress through steps we cannot observe.
function thinkingLines(status) {
  const lines = ["Reading the whole contract"];
  const type = typeOf(status);
  if (type && type.has_playbook) lines.push(`Checking against the ${type.label} playbook`);
  if (status.template_supplied) lines.push("Comparing against the standard form");
  lines.push("Weighing each clause for risk", "Anchoring every finding to an exact quote");
  return lines;
}

function paintClocks() {
  if (!state.live) return;
  const now = state.live.base + (Date.now() - state.live.at) / 1000;
  const clock = document.querySelector('.stage[aria-current="step"] .stage-clock');
  if (clock) clock.textContent = mmss(now);
  el("elapsed-clock").textContent = mmss(state.live.finished + now);
  const sub = el("tl-review").querySelector(".tl-sub");
  sub.textContent = `${stageShort(state.live.stage, state.live.status)} · ${mmss(state.live.finished + now)}`;
  // Rotate off this ticker too, so a line never waits on the next poll to change.
  const line = document.querySelector(".stage-live");
  if (line && state.think) line.textContent = thinkingLine(state.think);
}

// Back to the start screen first: that is where the upload's progress and its
// Cancel are drawn, and from the stopped screen neither would be seen.
function retry() {
  stopPolling();
  state.jobId = null;
  history.replaceState(null, "", window.location.pathname);
  enterStart("docs");
  start();
}

// --- sidebar -----------------------------------------------------------------------

function setStep(id, kind, sub) {
  const step = el(id);
  step.className = `tl-step${kind ? ` is-${kind}` : ""}`;
  if (kind === "current") step.setAttribute("aria-current", "step");
  else step.removeAttribute("aria-current");
  const mark = step.querySelector(".tl-mark");
  mark.textContent = "";
  if (kind === "done") mark.appendChild(svg(null, CHECK));
  if (kind === "problem") mark.textContent = "!";
  step.querySelector(".tl-sub").textContent = sub;
}

function filesCount(status) {
  return 1 + (status.template_supplied ? 1 : 0) + (status.checklist_supplied ? 1 : 0);
}

function renderSidebar(phase, status) {
  const type = typeOf(status) || state.type;
  const label = type ? type.label : status?.contract_type || "";
  const docsSub = status ? `${label} · ${plural(filesCount(status), "file", "files")}` : label;

  if (phase === "start" || phase === "error") {
    setStep("tl-docs", "current", "Pick the playbook, add files");
    setStep("tl-review", null, "Usually 2–4 minutes");
    setStep("tl-download", null, "Word file with tracked changes");
  } else if (phase === "running") {
    const running = status ? status.stages.find((stage) => stage.state === "running") : null;
    setStep("tl-docs", "done", docsSub);
    setStep("tl-review", "current", status ? `${stageShort(running, status)} · ${mmss(stageTotal(status))}` : "Starting");
    setStep("tl-download", null, "Word file with tracked changes");
  } else if (phase === "failed") {
    setStep("tl-docs", "done", docsSub);
    setStep("tl-review", "problem", "Stopped before it finished");
    setStep("tl-download", null, "Word file with tracked changes");
  } else if (phase === "done") {
    setStep("tl-docs", "done", docsSub);
    setStep("tl-review", "done", `Finished in ${mmss(stageTotal(status))}`);
    setStep(
      "tl-download",
      "current",
      status.download_available
        ? "Ready to download"
        : status.no_output_reason === "no_findings"
          ? "No file — nothing to change"
          : "No file written",
    );
  }

  el("side-again").hidden = phase !== "done";
  el("recent").hidden = !(phase === "start" || phase === "error") || !renderRecent();
  el("this-review").hidden = !["running", "failed", "done"].includes(phase);
  if (!el("this-review").hidden) renderThisReview(status);
}

function renderThisReview(status) {
  const list = el("this-review-list");
  list.textContent = "";
  const pair = (term, value, missing) => {
    const box = node("div");
    const dd = node("dd", missing ? "is-missing" : null);
    if (typeof value === "string") dd.textContent = value;
    else dd.appendChild(value);
    box.append(node("dt", null, term), dd);
    list.appendChild(box);
  };
  const type = typeOf(status) || state.type;
  pair("Contract type", type ? type.label : status?.contract_type || "—");

  // Check, name in mono - wrapping anywhere, since file names rarely have
  // spaces to break at - and the size while this page still holds the file.
  const fileBlock = (name, file) => {
    const box = node("div");
    const line = node("span", "this-file");
    line.append(disc("disc-xs"), node("span", "ref", name));
    box.appendChild(line);
    if (file && file.name === name) box.appendChild(node("span", "this-size", `Uploaded · ${kb(file.size)}`));
    return box;
  };

  const name = status?.contract_name || state.files.contract?.name || "";
  pair("Contract", fileBlock(name, state.files.contract));

  for (const [field, term, supplied] of [
    ["template", "Standard template", status ? status.template_supplied : Boolean(state.files.template)],
    ["checklist", "Checklist", status ? status.checklist_supplied : Boolean(state.files.checklist)],
  ]) {
    if (!supplied) {
      pair(term, "Not added", true);
      continue;
    }
    const file = state.files[field];
    // After a reload only the fact survives, not the name.
    pair(term, file ? fileBlock(file.name, file) : "Added");
  }
}

// --- recent reviews ------------------------------------------------------------------
//
// Kept in this browser only, like the remembered documents. The server keeps a
// review's files for minutes, not days, so an older entry says its files are
// gone rather than offering a download that cannot work.

function recentReviews() {
  const list = stored("clerk.recent", []);
  return Array.isArray(list) ? list : [];
}

function recordRecent(status) {
  const entry = {
    id: status.job_id,
    name: status.contract_name || "Contract",
    at: Date.now(),
    placed: status.placed ?? 0,
    file: Boolean(status.download_available),
  };
  const others = recentReviews().filter((item) => item.id !== entry.id);
  store("clerk.recent", [entry, ...others].slice(0, 5));
}

function when(at) {
  const then = new Date(at);
  const today = new Date();
  const days = Math.round((new Date(today.toDateString()) - new Date(then.toDateString())) / 86400000);
  if (days === 0) return `Today ${then.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`;
  if (days === 1) return "Yesterday";
  if (days < 7) return then.toLocaleDateString([], { weekday: "short" });
  return then.toLocaleDateString([], { day: "numeric", month: "short" });
}

function renderRecent() {
  const items = recentReviews().filter((item) => item && item.id && item.id !== state.jobId);
  const list = el("recent-list");
  list.textContent = "";
  for (const item of items) {
    const li = node("li");
    const button = node("button", "recent-item");
    button.type = "button";
    const expired = Date.now() - item.at > RETENTION_MS;
    const outcome = item.file ? plural(item.placed, "change", "changes") : "No file";
    button.append(
      node("span", "recent-name", item.name),
      node("span", "recent-sub", `${when(item.at)} · ${expired ? "files deleted" : outcome}`),
    );
    button.title = item.name;
    button.addEventListener("click", () => openJob(item.id));
    li.appendChild(button);
    list.appendChild(li);
  }
  return items.length > 0;
}

function openJob(id) {
  stopPolling();
  state.jobId = id;
  history.replaceState(null, "", `#job=${id}`);
  show("running");
  renderSidebar("running", null);
  poll();
}

// --- redline ready -----------------------------------------------------------------------

function renderDone(status) {
  show("done");
  state.status = status;
  el("done-name").textContent = status.contract_name || "";
  el("report-link").href = `/api/jobs/${state.jobId}/report`;
  el("report-link").setAttribute("download", "");

  const link = el("download-link");
  link.hidden = !status.download_available;
  el("download-card").hidden = !status.download_available;
  if (status.download_available) {
    el("done-title").textContent = "Your redline is ready";
    el("done-file").textContent = `${status.download_name} · tracked changes + margin comments`;
    el("download-name").textContent = status.download_name;
    link.href = `/api/jobs/${state.jobId}/download`;
    el("download-link-narrow").href = link.href;
    el("nothing-card").hidden = true;
  } else {
    renderNothing(status);
  }

  renderStats(status);
  renderNotChecked(status);
  renderTrail(status);

  const inFile = status.in_file || [];
  const unanchored = status.not_placed.unanchored || [];
  // Every finding the reviewer should see: the ones in the file, and the ones
  // that could not be anchored - which are not in it, and are marked so. The
  // ones set aside for want of a template are counted in the note instead.
  state.findings = [
    ...inFile.map((finding) => ({ ...finding, inFile: true })),
    ...unanchored.map((finding) => ({ ...finding, inFile: false })),
  ].sort(bySeverity);
  state.filter = "all";
  state.current = 0;
  renderSplit();

  // Narrow: the cards, as before.
  el("findings").hidden = true;
  if (status.download_available) renderFindings(inFile);
  renderUnanchored(unanchored);

  renderSidebar("done", status);
  recordRecent(status);
}

// The design's stats are clauses and changes. The pipeline has no clause count
// at all, so these are the numbers it does have: what the analyst found, and
// what landed in the file - which is the design's own "CHANGES = placed" rule.
function renderStats(status) {
  const stats = el("stats");
  stats.textContent = "";
  stats.appendChild(stat("Issues found", String(status.found ?? 0)));
  stats.appendChild(stat("In the Word file", String(status.placed ?? 0)));
  stats.appendChild(stat("Run time", mmss(stageTotal(status))));

  const usage = status.usage;
  // No rates configured means no cost figure at all. A "$0.00" here would read
  // as "this run was free" rather than "nobody told us the price". Tokens are
  // measured either way, so they show in its place.
  const cost = costText(status);
  if (cost) stats.appendChild(stat("Token cost", cost));
  else if (usage) stats.appendChild(stat("Tokens", thousands(usage.total_tokens)));
}

function costText(status) {
  if (status.cost_usd === null || status.cost_usd === undefined) return null;
  return `$${status.cost_usd < 0.01 ? status.cost_usd.toFixed(4) : status.cost_usd.toFixed(2)}`;
}

function stat(term, value) {
  const box = node("div", "stat");
  box.appendChild(node("dt", null, term));
  box.appendChild(node("dd", null, value));
  return box;
}

function renderNothing(status) {
  const noFindings = status.no_output_reason === "no_findings";
  // The design offers the file for the record here. The pipeline writes none
  // when there is nothing to change, so there is nothing to offer - said
  // plainly rather than shown as a button that cannot work.
  const against = hasPlaybook(status) === false ? "the documents you added" : "the playbook and the documents you added";
  const text = noFindings
    ? `Nothing was found to change against ${against}, so no redlined file was produced. The original stands as it is.`
    : "Issues were found, but none could be anchored to a passage in the document, so no file was written. " +
      "That usually means the upload is a converted or exported copy whose text differs from what was read — " +
      "try the original Word file.";
  el("done-title").textContent = noFindings ? "No changes needed" : "The redline could not be applied";
  el("done-file").textContent = noFindings ? "No redlined file — nothing to change" : "No redlined file was written";
  el("nothing-label").textContent = noFindings ? "Reviewed contract" : "Redlined contract";
  el("nothing-text").textContent = text;
  el("nothing-card").hidden = false;
  el("split-empty").dataset.text = text;
}

// DESIGN.md: RUN TIME and CHANGES come from the same data as the drawer, and
// when "returned" and "placed" differ the note says where the rest went.
function renderNotChecked(status) {
  const note = el("not-checked");
  const text = el("not-checked-text");
  text.textContent = "";
  const skipped = (status.not_placed.no_template || []).length;
  const unanchored = (status.not_placed.unanchored || []).length;
  if (!status.template_supplied) {
    text.append(
      node("strong", null, "Not checked: "),
      `departures from your standard form (no template${skipped ? ` — ${skipped} set aside` : ""}). `,
    );
  }
  if (unanchored) {
    text.append(
      `${plural(unanchored, "finding", "findings")} couldn’t be placed in the document — ` +
        `${unanchored === 1 ? "it’s" : "they’re"} listed, marked “Not in the Word file”.`,
    );
  }
  el("rerun").hidden = status.template_supplied;
  note.hidden = status.template_supplied && !unanchored;
}

const bySeverity = (a, b) => (SEVERITY_RANK[a.severity] ?? 9) - (SEVERITY_RANK[b.severity] ?? 9);

function severityCounts(findings) {
  const counts = {};
  for (const finding of findings) counts[finding.severity] = (counts[finding.severity] || 0) + 1;
  return SEVERITIES.filter((level) => counts[level]).map((level) => [level, counts[level]]);
}

// --- laptop: tabs, list, detail --------------------------------------------------------

function visibleFindings() {
  return state.filter === "all" ? state.findings : state.findings.filter((f) => f.severity === state.filter);
}

function renderSplit() {
  const any = state.findings.length > 0;
  el("split").hidden = !any;
  const empty = el("split-empty");
  empty.hidden = any;
  if (!any) {
    empty.textContent = "";
    empty.appendChild(node("span", "section-label", "Findings"));
    empty.appendChild(node("p", null, empty.dataset.text || "No findings to show."));
    return;
  }

  const tabs = el("sev-tabs");
  tabs.textContent = "";
  const counts = Object.fromEntries(severityCounts(state.findings));
  const entries = [["all", "All", state.findings.length], ...SEVERITIES.filter((s) => counts[s]).map((s) => [s, s[0].toUpperCase() + s.slice(1), counts[s]])];
  for (const [key, label, count] of entries) {
    const tab = node("button", "tab");
    tab.type = "button";
    tab.setAttribute("role", "tab");
    tab.setAttribute("aria-selected", String(state.filter === key));
    tab.append(label, node("span", "count", String(count)));
    tab.addEventListener("click", () => {
      state.filter = key;
      state.current = 0;
      renderSplit();
    });
    tabs.appendChild(tab);
  }

  const list = el("finding-list");
  list.textContent = "";
  visibleFindings().forEach((finding, index) => {
    const li = node("li");
    const row = node("button", "finding-row");
    row.type = "button";
    if (index === state.current) row.setAttribute("aria-current", "true");
    const head = node("span", "finding-row-head");
    head.append(node("span", `sev sev-${finding.severity}`, finding.severity), node("span", "ref", finding.clause_ref));
    row.append(head, node("span", "finding-row-title", finding.issue || finding.clause_ref));
    if (!finding.inFile) row.appendChild(node("span", "off-file", "Not in the Word file"));
    row.addEventListener("click", () => select(index));
    li.appendChild(row);
    list.appendChild(li);
  });
  renderDetail();
}

function select(index, { scroll = false } = {}) {
  const shown = visibleFindings();
  if (!shown.length) return;
  state.current = Math.max(0, Math.min(shown.length - 1, index));
  const rows = el("finding-list").querySelectorAll(".finding-row");
  rows.forEach((row, i) => {
    if (i === state.current) row.setAttribute("aria-current", "true");
    else row.removeAttribute("aria-current");
  });
  if (scroll && rows[state.current]) rows[state.current].scrollIntoView({ block: "nearest" });
  renderDetail();
}

function renderDetail() {
  const shown = visibleFindings();
  const finding = shown[state.current];
  const pane = el("finding-detail");
  pane.textContent = "";
  if (!finding) return;

  const head = node("div", "detail-head");
  head.append(node("span", `sev sev-lg sev-${finding.severity}`, finding.severity), node("span", "ref", finding.clause_ref));
  pane.append(head, node("h2", "detail-title", finding.issue || finding.clause_ref));
  if (!finding.inFile) {
    pane.appendChild(
      node("p", "problem", "Not in the Word file — it couldn’t be anchored to a passage, so place it by hand."),
    );
  }
  // Only ever the exact quote - `target_text`, which grounding has already
  // confirmed occurs verbatim in the contract.
  if (finding.target_text) pane.appendChild(node("blockquote", "quote", `“${finding.target_text}”`));
  // The rationale is what lands in the Word comment, repair notes included.
  if (finding.rationale && finding.rationale !== finding.issue) {
    pane.appendChild(section("Why it matters", finding.rationale));
  }
  // "Proposed wording", not the design's "Proposed change": this is the literal
  // replacement text, not a summary of it.
  pane.appendChild(
    section(
      "Proposed wording",
      finding.proposed_text || "None — a comment only. The wording is left as it is.",
    ),
  );

  const foot = node("div", "detail-foot");
  const keys = node("span", "keys");
  keys.append(node("span", "kbd", "J"), node("span", "kbd", "K"), " or ", node("span", "kbd", "↑"), node("span", "kbd", "↓"), " to move");
  const pager = node("div", "pager");
  const prev = node("button", "btn-secondary btn-xs", "Previous");
  prev.type = "button";
  prev.disabled = state.current === 0;
  prev.addEventListener("click", () => select(state.current - 1, { scroll: true }));
  const next = node("button", "btn-secondary btn-xs", "Next");
  next.type = "button";
  next.disabled = state.current === shown.length - 1;
  next.addEventListener("click", () => select(state.current + 1, { scroll: true }));
  pager.append(node("span", "helper", `${state.current + 1} of ${shown.length}`), prev, next);
  foot.append(keys, pager);
  pane.appendChild(foot);
}

function section(label, text) {
  const box = node("div", "detail-section");
  box.append(node("span", "section-label", label), node("p", null, text));
  return box;
}

// --- narrow: cards -------------------------------------------------------------------------

// The findings in the file, worst first: the first three in full, the rest
// counted. `in_file` is paired to its outcomes on the server, by the quote as
// well as the clause label - labels repeat, so no pairing is done here.
function renderFindings(inFile) {
  const placed = [...inFile].sort(bySeverity);
  if (!placed.length) return;

  const counts = el("sev-counts");
  counts.textContent = "";
  for (const [level, count] of severityCounts(placed)) {
    counts.appendChild(node("span", `sev sev-lg sev-${level}`, `${count} ${level}`));
  }

  const list = el("findings-list");
  list.textContent = "";
  for (const finding of placed.slice(0, 3)) list.appendChild(findingCard(finding));

  const rest = placed.slice(3);
  const more = el("findings-more");
  more.hidden = rest.length === 0;
  if (rest.length) {
    const breakdown = severityCounts(rest)
      .map(([level, count]) => `${count} ${level}`)
      .join(", ");
    more.textContent =
      `${plural(rest.length, "more finding", "more findings")} (${breakdown}) ` +
      `${rest.length === 1 ? "is" : "are"} in the Word file as tracked changes and comments.`;
  }
  el("findings").hidden = false;
}

function renderUnanchored(rows) {
  el("unanchored").hidden = rows.length === 0;
  if (!rows.length) return;
  el("unanchored-count").textContent =
    `${plural(rows.length, "finding isn't", "findings aren't")} in the Word file: ` +
    `${rows.length === 1 ? "it" : "they"} couldn't be anchored to a passage, so place ` +
    `${rows.length === 1 ? "it" : "them"} by hand.`;
  const list = el("unanchored-list");
  list.textContent = "";
  for (const row of [...rows].sort(bySeverity)) list.appendChild(findingCard(row));
}

function findingCard(finding) {
  const card = node("article", "finding");
  const head = node("div", "finding-head");
  head.append(node("span", `sev sev-lg sev-${finding.severity}`, finding.severity), node("span", "ref", finding.clause_ref));
  card.appendChild(head);
  if (finding.target_text) card.appendChild(node("blockquote", "quote", `“${finding.target_text}”`));
  if (finding.issue) card.appendChild(node("p", "finding-issue", finding.issue));
  if (finding.proposed_text) {
    const change = node("div", "finding-change");
    change.append(node("span", "tag", "Proposed wording"), node("span", null, finding.proposed_text));
    card.appendChild(change);
  }
  return card;
}

// --- "How this ran" -------------------------------------------------------------------------

function secs(value) {
  if (value === null || value === undefined) return "—";
  if (value < 60) return `${value < 10 ? value.toFixed(1) : Math.round(value)}s`;
  return mmss(value);
}

function tableRows(tbody, pairs, totalLast) {
  tbody.textContent = "";
  pairs.forEach(([label, value], index) => {
    const tr = node("tr", totalLast && index === pairs.length - 1 ? "is-total" : null);
    tr.append(node("td", null, label), node("td", null, value));
    tbody.appendChild(tr);
  });
}

function renderTrail(status) {
  tableRows(
    el("trail-stages"),
    status.stages.map((stage) => [
      stage.detail ? `${stageLabel(stage, status)} — ${stage.detail}` : stageLabel(stage, status),
      secs(stage.seconds),
    ]),
  );
  tableRows(el("trail-counts"), (status.trail || []).map((row) => [row.label, row.value]));

  const usage = status.usage;
  el("trail-tokens-wrap").hidden = !usage;
  if (usage) {
    const pairs = [
      ["Model", usage.models.join(", ")],
      ["Input", thousands(usage.input_tokens)],
      ["Output", thousands(usage.output_tokens)],
    ];
    if (usage.reasoning_tokens !== null && usage.reasoning_tokens !== undefined) {
      // Billed inside output, not on top of it — saying so stops a reader
      // adding the two and overstating the run.
      pairs.push(["Thinking (part of output)", thousands(usage.reasoning_tokens)]);
    }
    pairs.push(["Total", thousands(usage.total_tokens)]);
    tableRows(el("trail-tokens"), pairs, true);
  }

  const summary = [secs(stageTotal(status))];
  if (usage) summary.push(`${thousands(usage.total_tokens)} tokens`);
  const cost = costText(status);
  if (cost) summary.push(cost);
  el("drawer-summary").textContent = summary.join(" · ");
}

// --- the "How this ran" drawer --------------------------------------------

const FOCUSABLE = 'button:not([disabled]), a[href], input:not([disabled]), [tabindex]:not([tabindex="-1"])';

function openDialog(rootId, focusId) {
  const root = el(rootId);
  if (!root.hidden) return;
  state.returnFocus = document.activeElement;
  root.hidden = false;
  // Force a layout at the closed position first, so the slide and fade run.
  // Not requestAnimationFrame: a background tab never runs it, and the drawer
  // would stay off-screen until the tab was looked at again.
  void root.offsetWidth;
  root.classList.add("is-open");
  el(focusId).focus();
}

function closeDialog(rootId) {
  const root = el(rootId);
  if (root.hidden) return;
  root.classList.remove("is-open");
  root.hidden = true;
  if (state.returnFocus && document.contains(state.returnFocus)) state.returnFocus.focus();
  state.returnFocus = null;
}

const openRoot = () => (el("drawer-root").hidden ? null : "drawer-root");

function trapFocus(event) {
  const rootId = openRoot();
  if (!rootId || event.key !== "Tab") return;
  const items = [...el(rootId).querySelectorAll(FOCUSABLE)].filter((item) => item.offsetParent !== null);
  if (!items.length) return;
  const first = items[0];
  const last = items[items.length - 1];
  if (event.shiftKey && document.activeElement === first) {
    event.preventDefault();
    last.focus();
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault();
    first.focus();
  } else if (!el(rootId).contains(document.activeElement)) {
    event.preventDefault();
    first.focus();
  }
}

// --- keyboard -------------------------------------------------------------------------------

function typing(target) {
  return target instanceof HTMLElement && (target.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName));
}

function onKey(event) {
  if (event.key === "Tab") return trapFocus(event);

  if (event.key === "Escape") {
    if (!el("drawer-root").hidden) return closeDialog("drawer-root");
    return;
  }
  if (openRoot()) return;

  const mod = event.metaKey || event.ctrlKey;
  if (mod && event.key.toLowerCase() === "o" && state.view === "start") {
    event.preventDefault();
    if (state.uploaded !== null) return;
    setStartStep("docs");
    const field = nextEmptyField() || "contract";
    el(`f-${field}`).click();
    return;
  }
  if (mod || event.altKey || typing(event.target)) return;


  if (state.view === "start" && event.key === "Enter") {
    // Only when focus is not on a control, which handles Enter itself.
    if (event.target.closest("button, a, label, [role=option], [role=listbox]")) return;
    if (!el("start").disabled && (LAPTOP.matches || el("view-start").dataset.step === "docs")) {
      event.preventDefault();
      start();
    }
    return;
  }

  if (state.view !== "done") return;
  const key = event.key.toLowerCase();
  if (key === "d" && !el("download-link").hidden) {
    event.preventDefault();
    el("download-link").click();
  } else if (key === "i") {
    event.preventDefault();
    openDialog("drawer-root", "drawer-close");
  } else if (LAPTOP.matches && !el("split").hidden) {
    if (key === "j" || event.key === "ArrowDown") {
      event.preventDefault();
      select(state.current + 1, { scroll: true });
    } else if (key === "k" || event.key === "ArrowUp") {
      event.preventDefault();
      select(state.current - 1, { scroll: true });
    }
  }
}

// --- problems and reset -----------------------------------------------------------------------

function fail(title, message, eyebrow = "Review", label = "Redlined contract") {
  el("error-eyebrow").textContent = eyebrow;
  el("error-title").textContent = title;
  el("error-label").textContent = label;
  el("error-message").textContent = message;
  show("error");
  renderSidebar("error", null);
}

// The registry forgets a review on restart, and deletes its files on the
// schedule the upload notice states - the same windows as `app.py::_sweep_forever`.
function gone() {
  fail(
    "This review is no longer available",
    "Its files were deleted after the review, as described on the start page: a few minutes " +
      "after download, or about 15 minutes after it finished. A server restart clears it too. " +
      "Nothing was lost from your own machine.",
  );
}

function reset({ step = "type" } = {}) {
  stopPolling();
  closeDialog("drawer-root");
  if (state.upload) state.upload.abort();
  state.jobId = null;
  state.files = { contract: null, template: null, checklist: null };
  state.remembered = { template: false, checklist: false };
  state.filesFor = null;
  history.replaceState(null, "", window.location.pathname);
  for (const input of document.querySelectorAll(".slot input[type=file]")) input.value = "";
  for (const field of FIELDS) slotError(field, null);
  FIELDS.forEach(renderSlot);
  uploadError(null);
  // Re-picking the same type brings its remembered template and checklist back.
  if (state.type) pickType(state.type);
  refreshStart();
  enterStart(step);
}

// --- boot ---------------------------------------------------------------------------------------

function wire() {
  wireMenu();
  wireSlots();
  wireDrop();
  el("to-upload").addEventListener("click", () => setStartStep("docs"));
  el("change-type").addEventListener("click", () => setStartStep("type"));
  el("start").addEventListener("click", start);
  el("again").addEventListener("click", () => reset());
  el("side-again").addEventListener("click", () => reset());
  el("rerun").addEventListener("click", () => reset({ step: "docs" }));
  el("error-restart").addEventListener("click", () => reset());
  el("stopped-restart").addEventListener("click", () => reset());
  el("try-again").addEventListener("click", retry);
  el("download-link").addEventListener("click", follow);
  el("download-link-narrow").addEventListener("click", follow);
  el("report-link").addEventListener("click", follow);
  el("trail-open").addEventListener("click", () => openDialog("drawer-root", "drawer-close"));
  el("drawer-close").addEventListener("click", () => closeDialog("drawer-root"));
  el("drawer-scrim").addEventListener("click", () => closeDialog("drawer-root"));
  document.addEventListener("keydown", onKey);
  FIELDS.forEach(renderSlot);
  refreshStart();
  // DESIGN.md: pause the moving light when nobody can see it.
  document.addEventListener("visibilitychange", () => {
    document.documentElement.classList.toggle("is-tab-hidden", document.hidden);
  });
}

async function boot() {
  wire();
  api("/api/session")
    .then((session) => {
      el("signout").hidden = !session.password_required;
    })
    .catch(() => {});
  const resuming = new URLSearchParams(window.location.hash.slice(1)).get("job");
  let typesLoaded = true;
  try {
    await loadTypes();
  } catch (error) {
    typesLoaded = false;
    if (!resuming) return fail("Could not reach the server", error.message, "Clerk AI Lab", "Connection");
  }
  if (resuming) {
    // Types are wanted only for naming the review here; a rejoin still works
    // without them, just with plainer labels.
    return openJob(resuming);
  }
  if (typesLoaded) enterStart(LAPTOP.matches ? "docs" : "type");
}

boot();
