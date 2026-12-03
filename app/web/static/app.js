/* ==========================================================================
   app.js - behaviour of the main page. Plain JavaScript, no build step.

   What it does:
   - submits the URL list (single tracks or playlists) to POST /ingest
   - polls GET /jobs to show download progress
   - loads GET /tracks into the library table (search + choose which columns to show)
   - handles per-track download and delete

   Security note: every piece of text that came from the server (titles,
   artists, URLs, error messages) is inserted with textContent, never
   innerHTML, so a malicious title cannot inject HTML or scripts.
   ========================================================================== */

"use strict";

// --- Small helpers ----------------------------------------------------------

/** Fetch JSON from our API; send the browser to /login if the session expired. */
async function api(path, options = {}) {
  const response = await fetch(path, {
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  if (response.status === 401) {
    window.location.href = "/login";
    throw new Error("Not authenticated");
  }
  if (!response.ok) {
    // FastAPI errors look like {"detail": "message"}.
    let message = response.statusText;
    try { message = (await response.json()).detail || message; } catch (_) { /* not JSON */ }
    throw new Error(message);
  }
  return response.status === 204 ? null : response.json();
}

/** Create an element with optional class and text in one call. */
function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function formatDuration(seconds) {
  if (seconds == null) return "";
  const m = Math.floor(seconds / 60);
  const s = String(seconds % 60).padStart(2, "0");
  return `${m}:${s}`;
}

function formatSize(bytes) {
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function formatDate(iso) {
  return new Date(iso).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
}

// --- Library table ----------------------------------------------------------

const tracksBody = document.getElementById("tracks");
const tracksHead = document.getElementById("tracks-head");
const searchBox = document.getElementById("search");

/**
 * Every column the library table can show. `key` is the field name returned by
 * GET /tracks, `format` turns the raw value into display text, `wrap` lets long
 * values (paths, URLs) break across lines, and `show` is the default visibility.
 */
const COLUMNS = [
  { key: "title",            label: "Title",    show: true,  css: "title" },
  { key: "artist",           label: "Artist",   show: true },
  { key: "album",            label: "Album",    show: false },
  { key: "duration_seconds", label: "Length",   show: true,  format: formatDuration },
  { key: "format",           label: "Format",   show: true,  format: (v) => (v || "").toUpperCase() },
  { key: "size_bytes",       label: "Size",     show: true,  format: formatSize },
  { key: "added_at",         label: "Added",    show: true,  format: formatDate, css: "muted" },
  { key: "id",               label: "ID",       show: false },
  { key: "file_path",        label: "File path", show: false, css: "wrap" },
  { key: "source_site",      label: "Source site", show: false },
  { key: "source_id",        label: "Source ID", show: false },
  { key: "source_url",       label: "Source URL", show: false, css: "wrap" },
  { key: "sha256",           label: "SHA-256",  show: false, css: "wrap" },
];

// Which columns are visible. Remembered in this browser (optional convenience).
const STORAGE_KEY = "music-visible-columns";
let visibleColumns = new Set(COLUMNS.filter((c) => c.show).map((c) => c.key));
try {
  const saved = JSON.parse(localStorage.getItem(STORAGE_KEY) || "null");
  if (Array.isArray(saved)) visibleColumns = new Set(saved);
} catch (_) { /* storage unavailable: use the defaults */ }

let currentTracks = [];

function shownColumns() {
  return COLUMNS.filter((c) => visibleColumns.has(c.key));
}

// --- Column chooser menu ----------------------------------------------------
// A button in the table header opens a panel of checkboxes, one per column.
// The panel lives at the end of the page body (see index.html) rather than
// inside the table, because the table scrolls sideways and would clip it; its
// position on screen is therefore worked out from the button each time it opens.

const columnsPanel = document.getElementById("columns-panel");
// The header is rebuilt whenever the table is drawn, so the button is replaced
// with it; this always points at the current one.
let columnsButton = null;
let columnsMenuOpen = false;

/** Fill the panel with one checkbox per column. Called once at startup. */
function buildColumnsPanel() {
  columnsPanel.replaceChildren(...COLUMNS.map((column) => {
    const label = el("label");
    const box = el("input");
    box.type = "checkbox";
    box.checked = visibleColumns.has(column.key);
    box.addEventListener("change", () => {
      if (box.checked) visibleColumns.add(column.key); else visibleColumns.delete(column.key);
      try { localStorage.setItem(STORAGE_KEY, JSON.stringify([...visibleColumns])); } catch (_) { /* ignore */ }
      renderTable();  // redraw with the new set of columns; the menu stays open
    });
    label.append(box, el("span", "", column.label));
    return label;
  }));
}

/**
 * Put the panel under the button (or over it, when there is no room below),
 * never overlapping the button and never off the edge of the window. If it
 * fits neither way, the roomier side wins and the panel scrolls instead.
 */
function positionColumnsPanel() {
  if (!columnsButton) return;
  const gap = 4;      // space between the button and the panel
  const margin = 8;   // smallest gap left to the window edges
  const button = columnsButton.getBoundingClientRect();

  const roomBelow = window.innerHeight - button.bottom - gap - margin;
  const roomAbove = button.top - gap - margin;

  // Measure the height the panel would like to have, with no limit applied.
  columnsPanel.style.maxHeight = "none";
  const wanted = columnsPanel.getBoundingClientRect().height;

  // Prefer below the button; go above only if it does not fit below but fits
  // above. When neither side fits, use whichever side has more room.
  const placeBelow = wanted <= roomBelow || roomBelow >= roomAbove;
  const room = Math.max(120, placeBelow ? roomBelow : roomAbove);
  columnsPanel.style.maxHeight = `${room}px`;

  // Re-measure: the limit above may have shortened it and added a scrollbar.
  const panel = columnsPanel.getBoundingClientRect();
  const left = Math.max(margin, Math.min(
    button.right - panel.width,                     // right-aligned with the button
    window.innerWidth - panel.width - margin,       // but inside the window
  ));
  const top = placeBelow ? button.bottom + gap : button.top - gap - panel.height;

  columnsPanel.style.left = `${left}px`;
  columnsPanel.style.top = `${Math.max(margin, top)}px`;
}

// These run only while the menu is open, so they are added and removed together.
function onDocumentPointerDown(event) {
  // A click inside the panel (ticking a box) or on the button itself (the
  // button's own handler closes it) must not count as clicking away.
  if (columnsPanel.contains(event.target)) return;
  if (columnsButton && columnsButton.contains(event.target)) return;
  closeColumnsMenu();
}

function onDocumentKeyDown(event) {
  if (event.key !== "Escape") return;
  closeColumnsMenu();
  if (columnsButton) columnsButton.focus();
}

// Capture phase, so scrolling inside the table (not just the page) is caught.
function onViewportChange() {
  positionColumnsPanel();
}

function openColumnsMenu() {
  columnsMenuOpen = true;
  columnsPanel.classList.remove("hidden");
  positionColumnsPanel();
  if (columnsButton) columnsButton.setAttribute("aria-expanded", "true");
  document.addEventListener("pointerdown", onDocumentPointerDown);
  document.addEventListener("keydown", onDocumentKeyDown);
  window.addEventListener("resize", onViewportChange);
  window.addEventListener("scroll", onViewportChange, true);
  // Move the keyboard into the panel so Tab walks the checkboxes.
  const first = columnsPanel.querySelector("input");
  if (first) first.focus({ preventScroll: true });
}

function closeColumnsMenu() {
  columnsMenuOpen = false;
  columnsPanel.classList.add("hidden");
  if (columnsButton) columnsButton.setAttribute("aria-expanded", "false");
  document.removeEventListener("pointerdown", onDocumentPointerDown);
  document.removeEventListener("keydown", onDocumentKeyDown);
  window.removeEventListener("resize", onViewportChange);
  window.removeEventListener("scroll", onViewportChange, true);
}

/** The button that sits in the table's last header cell. */
function makeColumnsButton() {
  const button = el("button", "button secondary small", "Columns");
  button.type = "button";
  button.setAttribute("aria-haspopup", "true");
  button.setAttribute("aria-expanded", columnsMenuOpen ? "true" : "false");
  button.setAttribute("aria-controls", "columns-panel");
  button.addEventListener("click", () => {
    if (columnsMenuOpen) closeColumnsMenu(); else openColumnsMenu();
  });
  return button;
}

async function loadTracks() {
  const query = searchBox.value.trim();
  currentTracks = await api("/tracks" + (query ? `?q=${encodeURIComponent(query)}` : ""));
  document.getElementById("count").textContent = `(${currentTracks.length})`;
  document.getElementById("empty").classList.toggle("hidden", currentTracks.length > 0);
  renderTable();
}

function renderTable() {
  const columns = shownColumns();

  // The last header cell holds the "Columns" button, above the row actions.
  const actionsHead = el("th", "actions-head");
  columnsButton = makeColumnsButton();
  actionsHead.append(columnsButton);

  // Row buttons are built fresh below, so forget the ones just replaced.
  rowPlayButtons.clear();

  tracksHead.replaceChildren(...columns.map((c) => el("th", "", c.label)), actionsHead);
  tracksBody.replaceChildren(...currentTracks.map((track) => renderTrackRow(track, columns)));
  refreshPlayerUi();  // label the new Play/Stop buttons

  // The button was just replaced, so an open panel is re-anchored to the new one.
  if (columnsMenuOpen) positionColumnsPanel();
}

function renderTrackRow(track, columns) {
  const row = el("tr");
  for (const column of columns) {
    const raw = track[column.key];
    const text = raw == null ? "" : column.format ? column.format(raw) : String(raw);
    row.append(el("td", column.css || "", text));
  }

  const actions = el("td", "actions");

  // Plays this track in the bar at the bottom of the screen. While this track
  // is the one playing, the button reads "Stop" instead.
  const play = el("button", "button secondary small");
  play.type = "button";
  play.addEventListener("click", () => {
    if (isPlaying(track.id)) stopPlayback(); else startTrack(track);
  });
  rowPlayButtons.set(track.id, play);

  const download = el("a", "button secondary small", "Download");
  download.href = `/tracks/${track.id}/download`;

  const remove = el("button", "danger small", "Delete");
  remove.type = "button";
  remove.addEventListener("click", async () => {
    if (!confirm(`Delete "${track.artist} - ${track.title}"? This removes the file.`)) return;
    try {
      await api(`/tracks/${track.id}`, { method: "DELETE" });
      if (playingTrackId === track.id) closePlayer();  // its file is gone
      await loadTracks();
    } catch (error) {
      alert(`Could not delete: ${error.message}`);
    }
  });

  actions.append(play, download, remove);
  row.append(actions);
  return row;
}

// --- Player -----------------------------------------------------------------
// A small bar fixed to the bottom of the screen: play/pause, the track name, a
// seek bar and the times. It plays GET /tracks/{id}/download, which is the same
// endpoint the Download button uses: that endpoint answers "Range" requests, so
// jumping to a point in the song only fetches the part of the file it needs.
// The <audio> element is created once and lives outside the table, so redrawing
// the library (a search, a finished download) never interrupts playback.

const player = document.getElementById("player");
const playerToggle = document.getElementById("player-toggle");
const playerToggleIcon = document.getElementById("player-toggle-icon");
const playerTitle = document.getElementById("player-title");
const playerMessage = document.getElementById("player-message");
const playerElapsed = document.getElementById("player-elapsed");
const playerTotal = document.getElementById("player-total");
const playerSeek = document.getElementById("player-seek");
const playerClose = document.getElementById("player-close");

const PLAY_ICON = "▶";   // a right-pointing triangle
const PAUSE_ICON = "⏸";  // two upright bars

const audio = new Audio();
audio.preload = "none";  // nothing is fetched until the first play

// Which track is loaded in the player, the length the database reported for it
// (a fallback for files whose own duration cannot be read), and whether the
// user is currently dragging the seek handle.
let playingTrackId = null;
let fallbackDuration = 0;
let draggingSeek = false;

// Each row's Play/Stop button, so their labels can be updated without redrawing
// the whole table. Rebuilt every time the table is drawn.
const rowPlayButtons = new Map();

/** Seconds (possibly fractional) as "m:ss". */
function clockText(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return "0:00";
  const whole = Math.floor(seconds);
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, "0")}`;
}

/** True while this track is the loaded one AND it is actually playing. */
function isPlaying(trackId) {
  return playingTrackId === trackId && !audio.paused;
}

/** Put the buttons in step with what the audio element is actually doing. */
function refreshPlayerUi() {
  const playing = playingTrackId !== null && !audio.paused;
  playerToggleIcon.textContent = playing ? PAUSE_ICON : PLAY_ICON;
  playerToggle.setAttribute("aria-label", playing ? "Pause" : "Play");
  for (const [trackId, button] of rowPlayButtons) {
    button.textContent = isPlaying(trackId) ? "Stop" : "Play";
  }
}

/** Load a track into the player and start it. */
function startTrack(track) {
  playingTrackId = track.id;
  fallbackDuration = track.duration_seconds || 0;

  playerTitle.textContent = `${track.artist} - ${track.title}`;
  playerMessage.classList.add("hidden");
  playerElapsed.textContent = "0:00";
  playerTotal.textContent = clockText(fallbackDuration);
  playerSeek.max = fallbackDuration || 0;
  playerSeek.value = 0;

  player.classList.remove("hidden");
  // Lets the page end above the bar, so the last table row is never stuck
  // underneath it.
  document.body.classList.add("player-open");

  audio.src = `/tracks/${track.id}/download`;
  // play() rejects when the browser cannot decode this format; the "error"
  // event below covers the same case, so both routes show the same message.
  audio.play().catch(() => showPlayerMessage());
  refreshPlayerUi();
}

/** Stop: halt playback and go back to the start, leaving the track loaded. */
function stopPlayback() {
  audio.pause();
  audio.currentTime = 0;
  playerSeek.value = 0;
  playerElapsed.textContent = "0:00";
  refreshPlayerUi();
}

/** Close the bar completely and unload the file. */
function closePlayer() {
  audio.pause();
  // Clearing the source this way (rather than setting src to "") stops the
  // browser from firing a spurious error for an empty address.
  audio.removeAttribute("src");
  audio.load();
  playingTrackId = null;
  player.classList.add("hidden");
  document.body.classList.remove("player-open");
  refreshPlayerUi();
}

function showPlayerMessage() {
  // The browser reports the same error whether the file is missing on the
  // server or is in a format it cannot decode, so the message covers both.
  playerMessage.textContent = "Could not play this file: it is missing on the "
    + "server, or in a format this browser cannot play.";
  playerMessage.classList.remove("hidden");
}

playerToggle.addEventListener("click", () => {
  if (playingTrackId === null) return;        // nothing loaded yet
  if (audio.paused) audio.play().catch(() => showPlayerMessage());
  else audio.pause();
});

playerClose.addEventListener("click", closePlayer);

// The real length is known only once the file's header has been read. Some
// variable-bitrate MP3s report no usable length at all, so fall back to the
// duration stored in the database.
audio.addEventListener("loadedmetadata", () => {
  const known = Number.isFinite(audio.duration) && audio.duration > 0;
  const total = known ? audio.duration : fallbackDuration;
  playerSeek.max = total || 0;
  playerTotal.textContent = clockText(total);
});

audio.addEventListener("timeupdate", () => {
  if (draggingSeek) return;  // do not fight the handle the user is holding
  playerSeek.value = audio.currentTime;
  playerElapsed.textContent = clockText(audio.currentTime);
});

// play/pause can also be triggered by the operating system's media keys, so the
// buttons follow the element's own events rather than the clicks on them.
audio.addEventListener("play", refreshPlayerUi);
audio.addEventListener("pause", refreshPlayerUi);
audio.addEventListener("ended", stopPlayback);
audio.addEventListener("error", () => {
  // Ignore the error that comes from deliberately unloading the file.
  if (audio.getAttribute("src")) showPlayerMessage();
});

// While the handle is moving, only the label follows it; the audio jumps once
// on release ("change"), so dragging does not cause a burst of seeks.
playerSeek.addEventListener("input", () => {
  draggingSeek = true;
  playerElapsed.textContent = clockText(Number(playerSeek.value));
});
playerSeek.addEventListener("change", () => {
  draggingSeek = false;
  audio.currentTime = Number(playerSeek.value);
});

let searchTimer = null;
searchBox.addEventListener("input", () => {
  // Wait for a short pause in typing instead of querying on every keystroke.
  clearTimeout(searchTimer);
  searchTimer = setTimeout(loadTracks, 250);
});

// --- Add form ---------------------------------------------------------------

const addForm = document.getElementById("add-form");
const addButton = document.getElementById("add-button");
const urlInput = document.getElementById("url");
const addError = document.getElementById("add-error");

addForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  addError.classList.add("hidden");
  addButton.disabled = true;
  try {
    // One URL per line (any whitespace also separates URLs).
    const urls = urlInput.value.split(/\s+/).filter(Boolean);
    await api("/ingest", { method: "POST", body: JSON.stringify({ urls }) });
    urlInput.value = "";
    await refreshJobs();
  } catch (error) {
    addError.textContent = error.message;
    addError.classList.remove("hidden");
  } finally {
    addButton.disabled = false;
  }
});

// --- Jobs list and polling --------------------------------------------------

const jobsBox = document.getElementById("jobs");
const jobsCard = document.getElementById("jobs-card");

// Ids of jobs we have already seen finish, so the library reloads only once each.
const finishedJobIds = new Set();
let firstJobsLoad = true;

async function refreshJobs() {
  const jobs = await api("/jobs");
  jobsCard.classList.toggle("hidden", jobs.length === 0);
  jobsBox.replaceChildren(...jobs.slice(0, 10).map(renderJob));

  // Reload the library when a job newly finishes successfully.
  let libraryChanged = false;
  for (const job of jobs) {
    if (job.status === "done" && !finishedJobIds.has(job.id)) {
      finishedJobIds.add(job.id);
      if (!firstJobsLoad) libraryChanged = true;
    }
  }
  firstJobsLoad = false;
  if (libraryChanged) await loadTracks();

  return jobs;
}

function renderJob(job) {
  const box = el("div", "job");
  box.append(el("div", "url", job.url));

  let label = job.stage;
  if (job.status === "running") {
    if (job.item_total) label += ` ${job.item_index || "?"}/${job.item_total}`;
    if (job.stage === "Downloading") label += ` ${job.progress}%`;
  }
  if (job.status === "done") {
    const parts = [`${job.track_ids.length} added`];
    if (job.skipped.length) parts.push(`${job.skipped.length} skipped`);
    if (job.problems.length) parts.push(`${job.problems.length} failed`);
    label = `Done: ${parts.join(", ")}`;
  } else if (job.status === "running" && job.track_ids.length) {
    label += ` (${job.track_ids.length} added so far)`;
  }
  if (job.status === "failed") label = job.error || "Failed";
  box.append(el("div", `state ${job.status}`, label));

  // Details of items that were not saved (skipped or failed).
  const notes = [...job.skipped, ...job.problems];
  if (job.status !== "failed" && notes.length) box.append(el("div", "detail", notes.join("\n")));

  if (job.status === "running") {
    const bar = el("div", "bar");
    const fill = el("div");
    fill.style.width = `${job.progress}%`;
    bar.append(fill);
    box.append(bar);
  }
  return box;
}

/** Poll quickly while something is active, slowly otherwise. */
async function pollLoop() {
  let delay = 3000;
  try {
    const jobs = await refreshJobs();
    const active = jobs.some((j) => j.status === "queued" || j.status === "running");
    delay = active ? 1000 : 4000;
  } catch (_) { /* transient error: try again later */ }
  setTimeout(pollLoop, delay);
}

// --- Start ------------------------------------------------------------------
buildColumnsPanel();
loadTracks();
pollLoop();
