/* ==========================================================================
   app.js - behaviour of the main page. Plain JavaScript, no build step.

   What it does:
   - loads the filter lists (GET /folders, /genres, /albums)
   - loads GET /tracks into the library table (search, filters, choose columns)
   - per-track play and download, zip of the tracks shown
   - submits the URL list (single tracks or playlists) to POST /ingest and
     polls GET /jobs to show download progress; new tracks land in _INTAKE

   - the track editor (Edit button on each row): fields, cover, folder;
     archive, back to _INTAKE and delete are all done there
   - Cancel button on queued and running downloads
   - the Playlists tab: manual playlists (create, rename, archive, sync,
     reorder, remove, play) and the folder playlist switches
   - playlist mode: a + at the left of each library row adds the track to
     the playlist chosen in the banner (Undo last, ✓ for tracks already in it)
   - toolbar: search, Filters panel (with sort), Intake button, ⋮ menus;
     search, filters and sort are remembered in this browser
   - phone layout (two-line cards), rows drawn in batches of 100
   - the activity log (Log button): everything done or failed, kept here

   Security note: every piece of text that came from the server (titles,
   artists, URLs, error messages) is inserted with textContent, never
   innerHTML, so a malicious title cannot inject HTML or scripts.
   ========================================================================== */

"use strict";

// --- Small helpers ----------------------------------------------------------

/** Fetch JSON from our API; send the browser to /login if the session expired. */
async function api(path, options = {}) {
  // A FormData body (the editor) sets its own Content-Type.
  const headers = options.body instanceof FormData ? {} : { "Content-Type": "application/json" };
  const response = await fetch(path, { credentials: "same-origin", headers, ...options });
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
  if (response.status === 204) return null;
  const type = response.headers.get("Content-Type") || "";
  return type.startsWith("application/json") ? response.json() : response.blob();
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
  const whole = Math.round(seconds);
  const m = Math.floor(whole / 60);
  const s = String(whole % 60).padStart(2, "0");
  return `${m}:${s}`;
}

function formatSize(bytes) {
  if (bytes == null) return "";
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function formatDate(iso) {
  if (!iso) return "";
  return new Date(iso).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
}

/** "Artist - Title", or just the title when there is no artist. */
function trackLabel(track) {
  return track.artist ? `${track.artist} - ${track.title}` : (track.title || track.filename);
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
  { key: "title",        label: "Title",        show: true,  css: "title" },
  { key: "artist",       label: "Artist",       show: true },
  { key: "album",        label: "Album",        show: true },
  { key: "genre",        label: "Genre",        show: true },
  { key: "year",         label: "Year",         show: true },
  { key: "folder",       label: "Folder",       show: true,  css: "wrap" },
  { key: "duration_s",   label: "Length",       show: true,  format: formatDuration },
  { key: "status",       label: "Status",       show: false },
  { key: "song_id",      label: "ID",           show: true,  css: "muted" },
  { key: "track",        label: "#",            show: false },
  { key: "disc",         label: "Disc",         show: false },
  { key: "albumartist",  label: "Album artist", show: false },
  { key: "extension",    label: "Format",       show: false, format: (v) => (v || "").toUpperCase() },
  { key: "bitrate_kbps", label: "Bitrate",      show: false, format: (v) => (v == null ? "" : `${v} kbps`) },
  { key: "size_bytes",   label: "Size",         show: false, format: formatSize },
  { key: "filename",     label: "File name",    show: false, css: "wrap" },
  { key: "path",         label: "Path",         show: false, css: "wrap" },
  { key: "source_url",   label: "Source URL",   show: false, css: "wrap" },
  { key: "comment",      label: "Comment",      show: false, css: "wrap" },
  { key: "notes",        label: "Notes",        show: false, css: "wrap" },
  { key: "sha256",       label: "SHA-256",      show: false, css: "wrap" },
  { key: "added_at",     label: "Added",        show: false, format: formatDate, css: "muted" },
  { key: "updated_at",   label: "Updated",      show: false, format: formatDate, css: "muted" },
];

// Which columns are visible. Remembered in this browser (optional convenience).
const STORAGE_KEY = "music-visible-columns-v2";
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
// Scrolling the panel's own list is ignored: re-positioning measures the panel
// at full height, which would throw its scroll position back to the top.
function onViewportChange(event) {
  if (event && event.type === "scroll" && columnsPanel.contains(event.target)) return;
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

// --- Activity log -----------------------------------------------------------
// Everything the page does or fails to do is written here, newest first, so
// it can be looked at later (Log button, top right). Kept in this browser.

const LOG_KEY = "music-activity-log-v1";
const LOG_LIMIT = 300;
const logButton = document.getElementById("log-button");
const logUnread = document.getElementById("log-unread");
const logDialog = document.getElementById("log-dialog");
let logEntries = [];
let unreadCount = 0;
try { logEntries = JSON.parse(localStorage.getItem(LOG_KEY) || "[]"); } catch (_) { logEntries = []; }

/** Add a line to the activity log. kind: "info" or "error". */
function logEvent(message, kind = "info") {
  logEntries.unshift({ at: new Date().toISOString(), kind, message: String(message) });
  logEntries.length = Math.min(logEntries.length, LOG_LIMIT);
  try { localStorage.setItem(LOG_KEY, JSON.stringify(logEntries)); } catch (_) { /* ignore */ }
  unreadCount += 1;
  logUnread.textContent = String(unreadCount);
  logUnread.classList.remove("hidden");
  if (logDialog.open) renderLog();
}

function renderLog() {
  const list = document.getElementById("log-list");
  list.replaceChildren(...logEntries.map((entry) => {
    const item = el("li", entry.kind === "error" ? "error" : "");
    const time = el("time", "", new Date(entry.at).toLocaleString([], {
      month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit" }));
    time.dateTime = entry.at;
    item.append(time, el("span", "", entry.message));
    return item;
  }));
  document.getElementById("log-empty").classList.toggle("hidden", logEntries.length > 0);
}

logButton.addEventListener("click", () => {
  unreadCount = 0;
  logUnread.classList.add("hidden");
  renderLog();
  logDialog.showModal();
});
document.getElementById("log-close").addEventListener("click", () => logDialog.close());
document.getElementById("log-clear").addEventListener("click", () => {
  logEntries = [];
  try { localStorage.removeItem(LOG_KEY); } catch (_) { /* ignore */ }
  renderLog();
});

// --- ⋮ menus ----------------------------------------------------------------
// One popup element serves every ⋮ button. openMenu() fills it with items
// ({label, action} or {label, href, download}) and places it by the button.

const menuPopup = document.getElementById("menu-popup");
let menuOwner = null;

function openMenu(button, items) {
  if (menuOwner === button) { closeMenu(); return; }
  closeMenu();
  menuOwner = button;
  menuPopup.replaceChildren(...items.map((item) => {
    let node;
    if (item.href) {
      node = el("a", item.danger ? "danger" : "", item.label);
      node.href = item.href;
      if (item.download) node.setAttribute("download", "");
      if (item.newTab) node.target = "_blank";
      node.addEventListener("click", () => closeMenu());
    } else {
      node = el("button", item.danger ? "danger" : "", item.label);
      node.type = "button";
      node.addEventListener("click", () => { closeMenu(); item.action(); });
    }
    node.setAttribute("role", "menuitem");
    return node;
  }));
  menuPopup.classList.remove("hidden");
  const rect = button.getBoundingClientRect();
  const panel = menuPopup.getBoundingClientRect();
  const margin = 8;
  const left = Math.max(margin, Math.min(rect.right - panel.width, window.innerWidth - panel.width - margin));
  const below = rect.bottom + 4 + panel.height <= window.innerHeight - margin;
  menuPopup.style.left = `${left}px`;
  menuPopup.style.top = `${below ? rect.bottom + 4 : Math.max(margin, rect.top - 4 - panel.height)}px`;
  button.setAttribute("aria-expanded", "true");
}

function closeMenu() {
  if (!menuOwner) return;
  menuOwner.setAttribute("aria-expanded", "false");
  menuOwner = null;
  menuPopup.classList.add("hidden");
}

document.addEventListener("pointerdown", (event) => {
  if (!menuOwner) return;
  if (menuPopup.contains(event.target) || menuOwner.contains(event.target)) return;
  closeMenu();
});
document.addEventListener("keydown", (event) => { if (event.key === "Escape") closeMenu(); });
window.addEventListener("resize", closeMenu);
window.addEventListener("scroll", (event) => {
  if (!menuPopup.contains(event.target)) closeMenu();
}, true);

document.getElementById("app-menu-button").addEventListener("click", (event) => openMenu(event.currentTarget, [
  { label: "API docs", href: "/docs", newTab: true },
  { label: "Log out", action: () => document.getElementById("logout-form").submit() },
]));

// --- Filters, sort and the Intake button ------------------------------------
// Search, filters and sort are remembered in this browser and restored on
// the next visit. "Reset filters" clears them.

const folderFilter = document.getElementById("filter-folder");
const statusFilter = document.getElementById("filter-status");
const genreFilter = document.getElementById("filter-genre");
const albumFilter = document.getElementById("filter-album");
const sortFilter = document.getElementById("filter-sort");
const filtersPanel = document.getElementById("filters");
const filtersButton = document.getElementById("filters-button");
const filtersCount = document.getElementById("filters-count");
const intakeChip = document.getElementById("intake-chip");
// v2: the folder default changed to "All except _ARCHIVE"; the new key makes
// every browser start once from that default.
const FILTERS_KEY = "music-filters-v2";
const NO_ARCHIVE = "(no-archive)";

/** The current search and filters as URL query parameters (empty ones left out). */
function filterParams({ withSort = true } = {}) {
  const params = new URLSearchParams();
  const query = searchBox.value.trim();
  if (query) params.set("q", query);
  if (folderFilter.value) params.set("folder", folderFilter.value);
  if (statusFilter.value) params.set("status", statusFilter.value);
  if (genreFilter.value) params.set("genre", genreFilter.value);
  if (albumFilter.value) params.set("album", albumFilter.value);
  if (withSort && sortFilter.value !== "path") params.set("sort", sortFilter.value);
  return params;
}

function saveFilters() {
  const state = { q: searchBox.value, folder: folderFilter.value, status: statusFilter.value,
                  genre: genreFilter.value, album: albumFilter.value, sort: sortFilter.value };
  try { localStorage.setItem(FILTERS_KEY, JSON.stringify(state)); } catch (_) { /* ignore */ }
}

function savedFilters() {
  try { return JSON.parse(localStorage.getItem(FILTERS_KEY) || "{}") || {}; } catch (_) { return {}; }
}

/** Set a select's value only if that option exists (a folder may be gone). */
function setSelect(select, value) {
  select.value = value || "";
  if (select.value !== (value || "")) select.value = select.options[0] ? select.options[0].value : "";
}

function refreshFilterUi() {
  // Defaults (folder "All except _ARCHIVE", sort by path) are not counted.
  const active = [statusFilter, genreFilter, albumFilter].filter((s) => s.value).length
    + (folderFilter.value !== NO_ARCHIVE ? 1 : 0)
    + (sortFilter.value !== "path" ? 1 : 0);
  filtersCount.textContent = String(active);
  filtersCount.classList.toggle("hidden", active === 0);
  intakeChip.setAttribute("aria-pressed", statusFilter.value === "intake" ? "true" : "false");
}

function onFiltersChanged() {
  saveFilters();
  refreshFilterUi();
  loadTracks();
}

filtersButton.addEventListener("click", () => {
  const open = filtersPanel.classList.toggle("hidden") === false;
  filtersButton.setAttribute("aria-expanded", open ? "true" : "false");
});

intakeChip.addEventListener("click", () => {
  statusFilter.value = statusFilter.value === "intake" ? "" : "intake";
  onFiltersChanged();
});

document.getElementById("filters-reset").addEventListener("click", () => {
  searchBox.value = "";
  for (const select of [statusFilter, genreFilter, albumFilter]) select.value = "";
  folderFilter.value = NO_ARCHIVE;
  sortFilter.value = "path";
  onFiltersChanged();
  logEvent("Filters reset");
});

for (const select of [folderFilter, statusFilter, genreFilter, albumFilter, sortFilter]) {
  select.addEventListener("change", onFiltersChanged);
}

document.getElementById("library-menu-button").addEventListener("click", (event) => {
  const query = filterParams({ withSort: false }).toString();
  openMenu(event.currentTarget, [
    { label: `Download shown (zip, ${currentTracks.length})`,
      href: "/downloads/zip" + (query ? `?${query}` : ""), download: true },
    { label: "Database (.db)", href: "/database", download: true },
    { label: "Database (.csv)", href: "/database.csv", download: true },
    { label: "Reset filters", action: () => document.getElementById("filters-reset").click() },
  ]);
});

function option(value, text) {
  const node = el("option", "", text);
  node.value = value;
  return node;
}

// The folder, genre and album lists, kept for the editor too.
let libraryLists = { folders: [], genres: [], albums: [] };

/** Fill the folder, genre and album lists (at startup and after changes). */
async function loadFilters(restore = null) {
  const [folders, genres, albums] = await Promise.all([api("/folders"), api("/genres"), api("/albums")]);
  libraryLists = { folders, genres, albums };
  // Keep the current choices when the lists are refilled (or restore saved ones).
  const chosen = restore
    ? [restore.folder, restore.genre, restore.album]
    : [folderFilter.value, genreFilter.value, albumFilter.value];

  // "All except _ARCHIVE" is the default and comes first. The special folders
  // (_INTAKE, _ARCHIVE and its subfolders: paths starting with "_") come next,
  // then the library folders, indented by depth so the list reads like a tree.
  const special = folders.filter((f) => f.path.startsWith("_"));
  const regular = folders.filter((f) => !f.path.startsWith("_"));
  const folderOption = (f) => option(f.path, `${"\u00a0\u00a0\u00a0".repeat(f.depth)}${f.label} (${f.total})`);
  folderFilter.replaceChildren(option(NO_ARCHIVE, "All except _ARCHIVE"), option("", "All folders"),
    ...special.map(folderOption), ...regular.map(folderOption));

  genreFilter.replaceChildren(option("", "All genres"), option("(none)", "(no genre)"),
    ...genres.map((g) => option(g.name, `${g.name} (${g.tracks})`)));

  albumFilter.replaceChildren(option("", "All albums"), option("(none)", "(no album)"),
    ...albums.map((a) => option(a.name, `${a.name} (${a.tracks})`)));

  // No remembered choice yet: the default, "All except _ARCHIVE".
  setSelect(folderFilter, chosen[0] == null ? NO_ARCHIVE : chosen[0]);
  setSelect(genreFilter, chosen[1]);
  setSelect(albumFilter, chosen[2]);

  // The Intake button shows how many tracks are waiting in _INTAKE.
  const intake = folders.find((f) => f.path === "_INTAKE");
  intakeChip.textContent = `Intake (${intake ? intake.total : 0})`;
  refreshFilterUi();
}

// --- Track list -------------------------------------------------------------
// Desktop: the table. Phones (narrow screens): one two-line card per track.
// Rows are drawn in batches of BATCH; "Show more" draws the next batch.
// Clicking (tapping) a row opens the editor. In playlist mode each row starts
// with a + button that adds the track to the chosen playlist.

const BATCH = 100;
const narrowScreen = window.matchMedia("(max-width: 720px)");
const tableView = document.getElementById("table-view");
const cardView = document.getElementById("card-view");
const showMoreButton = document.getElementById("show-more");
let shownCount = BATCH;
let loadSequence = 0;

async function loadTracks() {
  const sequence = ++loadSequence;
  const params = filterParams();
  const query = params.toString();
  let tracks;
  try {
    tracks = await api("/tracks" + (query ? `?${query}` : ""));
  } catch (error) {
    logEvent(`Could not load the library: ${error.message}`, "error");
    return;
  }
  if (sequence !== loadSequence) return;  // a newer search already finished
  currentTracks = tracks;
  shownCount = BATCH;
  document.getElementById("count").textContent = `${currentTracks.length} tracks`;
  document.getElementById("empty").classList.toggle("hidden", currentTracks.length > 0);
  renderTable();
}

showMoreButton.addEventListener("click", () => {
  shownCount += BATCH;
  renderTable();
});
narrowScreen.addEventListener("change", () => renderTable());

function renderTable() {
  const visible = currentTracks.slice(0, shownCount);
  const left = currentTracks.length - visible.length;
  showMoreButton.textContent = `Show more (${left} more)`;
  showMoreButton.classList.toggle("hidden", left <= 0);

  // Row buttons are built fresh below, so forget the ones just replaced.
  rowPlayButtons.clear();

  if (narrowScreen.matches) {
    tableView.classList.add("hidden");
    cardView.classList.remove("hidden");
    if (columnsMenuOpen) closeColumnsMenu();
    cardView.replaceChildren(...visible.map(renderTrackCard));
  } else {
    cardView.classList.add("hidden");
    tableView.classList.remove("hidden");
    const columns = shownColumns();
    // The last header cell holds the "Columns" button, above the row actions.
    const actionsHead = el("th", "actions-head");
    columnsButton = makeColumnsButton();
    actionsHead.append(columnsButton);
    const heads = columns.map((c) => el("th", "", c.label));
    if (playlistMode) heads.unshift(el("th", "add-cell", ""));
    tracksHead.replaceChildren(...heads, actionsHead);
    tracksBody.replaceChildren(...visible.map((track) => renderTrackRow(track, columns)));
    // The button was just replaced, so an open panel is re-anchored to the new one.
    if (columnsMenuOpen) positionColumnsPanel();
  }
  refreshPlayerUi();  // label the new Play/Stop buttons
}

/** Clicks on buttons and links inside a row must not also open the editor. */
function openEditorFromRow(event, track) {
  if (event.target.closest("button, a, input, select, label")) return;
  if (track.status === "deleted") {
    logEvent(`${track.song_id}: deleted tracks cannot be edited`, "error");
    return;
  }
  openEditor(track.song_id);
}

/** The +, Play and ⋮ buttons shared by table rows and phone cards. */
function rowButtons(track) {
  const play = el("button", "button secondary small");
  play.type = "button";
  play.disabled = track.status === "deleted";
  play.addEventListener("click", () => {
    if (isPlaying(track.song_id)) stopPlayback(); else startTrack(track, currentTracks);
  });
  rowPlayButtons.set(track.song_id, play);

  const more = el("button", "button secondary small menu-button", "⋮");
  more.type = "button";
  more.setAttribute("aria-label", "Track options");
  more.addEventListener("click", () => {
    const items = [];
    if (track.status !== "deleted") {
      items.push({ label: "Edit", action: () => openEditor(track.song_id) });
      items.push({ label: "Download", href: `/tracks/${track.song_id}/download`, download: true });
    }
    items.push({ label: `Copy song ID (${track.song_id})`, action: () => {
      navigator.clipboard.writeText(track.song_id).then(
        () => logEvent(`Copied song ID ${track.song_id}`),
        () => logEvent(`Could not copy ${track.song_id}`, "error"));
    } });
    openMenu(more, items);
  });
  return { play, more };
}

function makeAddButton(track) {
  const add = el("button", "button small add-button");
  add.type = "button";
  const inList = modeTrackIds.has(track.song_id);
  add.textContent = inList ? "✓" : "+";
  add.classList.toggle("in-playlist", inList);
  add.title = inList ? "Already in this playlist (press to add again)" : "Add to the playlist";
  if (track.status !== "active") {
    add.disabled = true;
    add.title = "Only active tracks can be added to playlists";
  }
  add.addEventListener("click", () => addToModePlaylist(track, add));
  return add;
}

function renderTrackRow(track, columns) {
  const row = el("tr");
  row.addEventListener("click", (event) => openEditorFromRow(event, track));
  if (playlistMode) {
    const cell = el("td", "add-cell");
    cell.append(makeAddButton(track));
    row.append(cell);
  }
  for (const column of columns) {
    const raw = track[column.key];
    const text = raw == null ? "" : column.format ? column.format(raw) : String(raw);
    row.append(el("td", column.css || "", text));
  }
  const actions = el("td", "actions");
  const { play, more } = rowButtons(track);
  actions.append(play, more);
  row.append(actions);
  return row;
}

function renderTrackCard(track) {
  const card = el("div", "track-card");
  card.addEventListener("click", (event) => openEditorFromRow(event, track));
  if (playlistMode) card.append(makeAddButton(track));
  const text = el("div", "text");
  const line1 = el("div", "line1", track.title || track.filename);
  if (track.status !== "active") line1.append(el("span", "status-tag", `  ${track.status}`));
  const details = [track.artist, track.folder, formatDuration(track.duration_s)].filter(Boolean);
  text.append(line1, el("div", "line2", details.join(" · ")));
  const buttons = el("div", "buttons");
  const { play, more } = rowButtons(track);
  buttons.append(play, more);
  card.append(text, buttons);
  return card;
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

// What the player plays next: the list the track was started from (the
// library as filtered at that moment, or a playlist), and where in it we are.
let playQueue = [];
let queueIndex = -1;
const playerPrev = document.getElementById("player-prev");
const playerNext = document.getElementById("player-next");

/** Load a track into the player and start it. `queue`: the list it belongs to. */
function startTrack(track, queue = null) {
  if (queue) {
    playQueue = queue.filter((t) => t.status === undefined || t.status !== "deleted");
    queueIndex = playQueue.findIndex((t) => t.song_id === track.song_id);
  }
  playerPrev.disabled = queueIndex <= 0;
  playerNext.disabled = queueIndex < 0 || queueIndex >= playQueue.length - 1;
  playingTrackId = track.song_id;
  fallbackDuration = track.duration_s || 0;

  playerTitle.textContent = trackLabel(track);
  playerMessage.classList.add("hidden");
  playerElapsed.textContent = "0:00";
  playerTotal.textContent = clockText(fallbackDuration);
  playerSeek.max = fallbackDuration || 0;
  playerSeek.value = 0;

  player.classList.remove("hidden");
  // Lets the page end above the bar, so the last table row is never stuck
  // underneath it.
  document.body.classList.add("player-open");

  audio.src = `/tracks/${track.song_id}/download`;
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
audio.addEventListener("ended", () => {
  // Go on to the next track in the list; stop at the end.
  if (queueIndex >= 0 && queueIndex < playQueue.length - 1) playFromQueue(queueIndex + 1);
  else stopPlayback();
});

function playFromQueue(index) {
  if (index < 0 || index >= playQueue.length) return;
  queueIndex = index;
  startTrack(playQueue[index]);
}
playerPrev.addEventListener("click", () => {
  // Like most players: past the first few seconds, ⏮ restarts the track.
  if (audio.currentTime > 3 || queueIndex <= 0) { audio.currentTime = 0; return; }
  playFromQueue(queueIndex - 1);
});
playerNext.addEventListener("click", () => playFromQueue(queueIndex + 1));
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
  searchTimer = setTimeout(onFiltersChanged, 250);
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
    logEvent(`Queued ${urls.length} download${urls.length === 1 ? "" : "s"}:\n${urls.join("\n")}`);
    await refreshJobs();
  } catch (error) {
    addError.textContent = error.message;
    addError.classList.remove("hidden");
    logEvent(`Could not add: ${error.message}`, "error");
  } finally {
    addButton.disabled = false;
  }
});

// --- Jobs list and polling --------------------------------------------------
// Queued and running downloads are always shown. Finished ones are folded
// under "N finished" and can be cleared from view (⋮ → Clear finished); the
// server keeps its own list until it restarts. Every job that finishes is
// written to the activity log.

const jobsBox = document.getElementById("jobs");
const jobsCard = document.getElementById("jobs-card");
const jobsFinishedBox = document.getElementById("jobs-finished");
const jobsFinishedToggle = document.getElementById("jobs-finished-toggle");
const CLEARED_JOBS_KEY = "music-cleared-jobs-v1";
const FINISHED = ["done", "failed", "cancelled"];

// Ids of jobs we have already seen finish, so each is handled only once.
const finishedJobIds = new Set();
let firstJobsLoad = true;
let showFinished = false;
let lastJobs = [];
let clearedJobIds = new Set();
try { clearedJobIds = new Set(JSON.parse(localStorage.getItem(CLEARED_JOBS_KEY) || "[]")); } catch (_) { /* ignore */ }

function jobSummary(job) {
  if (job.status === "failed") return `Download failed: ${job.url}\n${job.error || ""}`;
  const parts = [`${job.track_ids.length} added`];
  if (job.skipped.length) parts.push(`${job.skipped.length} skipped`);
  if (job.problems.length) parts.push(`${job.problems.length} failed`);
  const head = job.status === "cancelled" ? "Download cancelled" : "Download finished";
  const ids = job.track_ids.length ? ` (${job.track_ids.join(", ")})` : "";
  const notes = [...job.skipped, ...job.problems];
  return `${head}: ${job.url}\n${parts.join(", ")}${ids}${notes.length ? "\n" + notes.join("\n") : ""}`;
}

async function refreshJobs() {
  const jobs = await api("/jobs");
  lastJobs = jobs;

  // Reload the library when a job newly finishes, and log it.
  let libraryChanged = false;
  for (const job of jobs) {
    if (FINISHED.includes(job.status) && !finishedJobIds.has(job.id)) {
      finishedJobIds.add(job.id);
      if (!firstJobsLoad) {
        libraryChanged = libraryChanged || job.track_ids.length > 0;
        logEvent(jobSummary(job), job.status === "failed" || job.problems.length ? "error" : "info");
      }
    }
  }
  firstJobsLoad = false;
  renderJobs();
  if (libraryChanged) {
    await loadTracks();
    loadFilters().catch((error) => console.error(error));  // new counts
  }
  return jobs;
}

function renderJobs() {
  const visible = lastJobs.filter((j) => !clearedJobIds.has(j.id));
  const active = visible.filter((j) => !FINISHED.includes(j.status));
  const finished = visible.filter((j) => FINISHED.includes(j.status));
  jobsCard.classList.toggle("hidden", visible.length === 0);
  jobsBox.replaceChildren(...active.map(renderJob));
  jobsFinishedToggle.classList.toggle("hidden", finished.length === 0);
  jobsFinishedToggle.textContent = `${showFinished ? "▾" : "▸"} ${finished.length} finished`;
  jobsFinishedBox.classList.toggle("hidden", !showFinished || finished.length === 0);
  jobsFinishedBox.replaceChildren(...(showFinished ? finished.slice(0, 20).map(renderJob) : []));
}

jobsFinishedToggle.addEventListener("click", () => {
  showFinished = !showFinished;
  renderJobs();
});

document.getElementById("jobs-menu-button").addEventListener("click", (event) => openMenu(event.currentTarget, [
  { label: "Clear finished", action: () => {
    for (const job of lastJobs) if (FINISHED.includes(job.status)) clearedJobIds.add(job.id);
    try { localStorage.setItem(CLEARED_JOBS_KEY, JSON.stringify([...clearedJobIds].slice(-500))); } catch (_) { /* ignore */ }
    renderJobs();
  } },
  { label: showFinished ? "Hide finished" : "Show finished", action: () => jobsFinishedToggle.click() },
  { label: "Cancel all running and queued", danger: true, action: async () => {
    for (const job of lastJobs.filter((j) => !FINISHED.includes(j.status))) {
      try { await api(`/jobs/${job.id}/cancel`, { method: "POST" }); }
      catch (error) { logEvent(`Could not cancel ${job.url}: ${error.message}`, "error"); }
    }
    refreshJobs().catch(() => {});
  } },
]));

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

  if (job.status === "queued" || job.status === "running") {
    const cancel = el("button", "button danger small", "Cancel");
    cancel.type = "button";
    cancel.disabled = job.stage === "Cancelling";
    cancel.addEventListener("click", async () => {
      cancel.disabled = true;
      try {
        await api(`/jobs/${job.id}/cancel`, { method: "POST" });
        logEvent(`Cancel requested: ${job.url}`);
      } catch (error) {
        logEvent(`Could not cancel ${job.url}: ${error.message}`, "error");
      }
      refreshJobs().catch(() => {});
    });
    const holder = el("div", "job-actions");
    holder.append(cancel);
    box.append(holder);
  }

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

// --- Track editor -----------------------------------------------------------
// One dialog for every track. The fields are filled from GET /tracks/{id};
// nothing is sent until Submit, which posts everything (fields, folder, cover)
// to POST /tracks/{id} in one request. The server applies it all or nothing.
// Deleting is chosen in the folder list and confirmed in the dialog.

const editor = document.getElementById("editor");
const edForm = document.getElementById("editor-form");
const ed = (name) => document.getElementById(`ed-${name}`);
const ED_TEXT = ["title", "artist", "year", "track", "disc", "comment", "source_url", "notes"];
const DELETE_CHOICE = "(delete)";
const INTAKE = "_INTAKE";
const ARCHIVE_TARGET = "_ARCHIVE/_Misc";

let editing = null;          // the track as loaded
let coverAction = "keep";    // keep | replace | remove
let coverBlob = null;        // the new cover (replace), sent on Submit
let coverObjectUrl = null;   // preview address for coverBlob

function statusForFolder(folder) {
  if (folder === INTAKE || folder.startsWith(INTAKE + "/")) return "intake";
  if (folder === "_ARCHIVE" || folder.startsWith("_ARCHIVE/")) return "archived";
  return "active";
}

/** Same rule as the database's v_tracks view: "Title [id].ext". */
function previewFilename(title, track) {
  const map = { "\\": "＼", "/": "／", ":": "：", "*": "＊", "?": "？",
                "\"": "＂", "<": "＜", ">": "＞", "|": "｜" };
  const clean = (title.replace(/^ +| +$/g, "") || "(untitled)").replace(/[\\/:*?"<>|]/g, (c) => map[c]);
  return `${clean} [${track.song_id}].${track.extension}`;
}

/** Folders a track may go to: library folders, _INTAKE, _ARCHIVE/_Misc, its own. */
function folderChoices(current) {
  const list = libraryLists.folders.filter((f) => f.kind !== "archive" && f.kind !== "intake");
  const paths = new Set(list.map((f) => f.path));
  const extra = [INTAKE, ARCHIVE_TARGET, current].filter((p) => p && !paths.has(p));
  // Full paths: a closed list shows only the chosen entry, and several
  // folders share a name (_Misc).
  // _INTAKE and _ARCHIVE/_Misc (any path starting with "_") at the top.
  const byName = (a, b) => a.localeCompare(b, undefined, { sensitivity: "base" });
  const all = [...new Set([...list.map((f) => f.path), ...extra])];  // no repeats
  return [...all.filter((p) => p.startsWith("_")).sort(byName),
          ...all.filter((p) => !p.startsWith("_")).sort(byName)];
}

function fillSelect(select, items, current) {
  select.replaceChildren(option("", "(none)"), ...items.map((name) => option(name, name)));
  // A value no longer in the table is still shown, so it is not lost silently.
  if (current && !items.includes(current)) select.append(option(current, `${current} (not in table)`));
  select.value = current || "";
}

function setCoverPreview(src) {
  const img = ed("cover");
  const empty = ed("no-cover");
  if (src) {
    img.src = src;
    img.classList.remove("hidden");
    empty.classList.add("hidden");
  } else {
    img.removeAttribute("src");
    img.classList.add("hidden");
    empty.classList.remove("hidden");
  }
}

function setCover(action, blob) {
  coverAction = action;
  coverBlob = blob || null;
  if (coverObjectUrl) URL.revokeObjectURL(coverObjectUrl);
  coverObjectUrl = blob ? URL.createObjectURL(blob) : null;
  ed("cover-error").classList.add("hidden");
  if (action === "replace") {
    setCoverPreview(coverObjectUrl);
    ed("cover-state").textContent = "New cover (saved on Submit)";
  } else if (action === "remove") {
    setCoverPreview(null);
    ed("cover-state").textContent = "Cover will be removed on Submit";
  } else {
    setCoverPreview(editing && editing.has_cover_art
      ? `/tracks/${editing.song_id}/cover?t=${encodeURIComponent(editing.updated_at)}` : null);
    ed("cover-state").textContent = editing && editing.has_cover_art ? "Current cover" : "No cover in the file";
  }
  ed("cover-reset").classList.toggle("hidden", action === "keep");
}

function coverError(message) {
  ed("cover-error").textContent = message;
  ed("cover-error").classList.remove("hidden");
}

/** Lock the folder list until title, artist and genre are filled in. */
function refreshFolderState() {
  const select = ed("folder");
  const ready = ed("title").value.trim() && ed("artist").value.trim() && ed("genre").value;
  select.disabled = !ready;
  if (!ready) select.value = editing.folder;
  ed("folder-hint").textContent = ready ? "" : "(fill in title, artist and genre to change)";

  const folder = select.value;
  ed("confirm").classList.add("hidden");
  if (folder === DELETE_CHOICE) {
    ed("status").textContent = "deleted";
    ed("path").textContent = "The file will be deleted";
    ed("submit").textContent = "Delete track";
    ed("submit").classList.add("danger");
  } else {
    ed("status").textContent = statusForFolder(folder);
    ed("path").textContent = `${folder}/${previewFilename(ed("title").value, editing)}`;
    ed("submit").textContent = "Submit";
    ed("submit").classList.remove("danger");
  }
}

async function openEditor(songId) {
  let track;
  try {
    track = await api(`/tracks/${songId}`);
  } catch (error) {
    logEvent(`Could not open ${songId}: ${error.message}`, "error");
    return;
  }
  editing = track;
  discardArmed = false;
  ed("id").textContent = `${track.song_id} (${track.status})`;
  for (const name of ED_TEXT) ed(name).value = track[name] == null ? "" : String(track[name]);
  fillSelect(ed("album"), libraryLists.albums.map((a) => a.name), track.album);
  fillSelect(ed("genre"), libraryLists.genres.map((g) => g.name), track.genre);

  const folder = ed("folder");
  folder.replaceChildren(...folderChoices(track.folder).map((path) => option(path, path)),
                         option(DELETE_CHOICE, "Delete…"));
  folder.value = track.folder;

  ed("cover-link").value = "";
  ed("cover-file").value = "";
  ed("error").classList.add("hidden");
  setCover("keep");
  refreshFolderState();
  refreshEditorNav();
  formSnapshot = editorState();
  if (!editor.open) editor.showModal();
  ed("title").focus();
}

// ‹ Previous / Next › step through the library list as it is shown now.
// Unsaved changes are not saved: the first press warns, the second goes on.
let formSnapshot = "";
let discardArmed = false;

function editorState() {
  return JSON.stringify([...ED_TEXT.map((n) => ed(n).value), ed("album").value, ed("genre").value,
                         ed("folder").value, coverAction]);
}

function editorIndex() {
  return editing ? currentTracks.findIndex((t) => t.song_id === editing.song_id) : -1;
}

function refreshEditorNav() {
  const index = editorIndex();
  ed("prev").disabled = index <= 0;
  ed("next").disabled = index < 0 || index >= currentTracks.length - 1;
}

function stepEditor(delta) {
  const index = editorIndex();
  let target = index + delta;
  // Skip deleted tracks: they cannot be edited.
  while (target >= 0 && target < currentTracks.length && currentTracks[target].status === "deleted") target += delta;
  if (index < 0 || target < 0 || target >= currentTracks.length) return;
  if (editorState() !== formSnapshot && !discardArmed) {
    discardArmed = true;
    showEditorError("You have unsaved changes. Press again to leave this track without saving.");
    return;
  }
  ed("error").classList.add("hidden");
  setCover("keep");
  openEditor(currentTracks[target].song_id);
}
ed("prev").addEventListener("click", () => stepEditor(-1));
ed("next").addEventListener("click", () => stepEditor(1));

function closeEditor() {
  editor.close();
  setCover("keep");
  editing = null;
}

for (const id of ["title", "artist", "genre"]) {
  ed(id).addEventListener("input", refreshFolderState);
  ed(id).addEventListener("change", refreshFolderState);
}
ed("folder").addEventListener("change", refreshFolderState);
ed("cancel").addEventListener("click", closeEditor);
ed("cover-reset").addEventListener("click", () => setCover("keep"));
ed("cover-remove").addEventListener("click", () => setCover("remove"));

ed("cover-file").addEventListener("change", () => {
  const file = ed("cover-file").files[0];
  if (file) setCover("replace", file);
});

ed("cover-link-go").addEventListener("click", async () => {
  const url = ed("cover-link").value.trim();
  if (!url) return;
  const button = ed("cover-link-go");
  button.disabled = true;
  ed("cover-state").textContent = "Fetching…";
  try {
    const blob = await api("/covers/fetch", { method: "POST", body: JSON.stringify({ url }) });
    setCover("replace", blob);
  } catch (error) {
    setCover(coverAction, coverBlob);  // restore the label
    coverError(error.message);
    logEvent(`Cover link failed: ${error.message}`, "error");
  } finally {
    button.disabled = false;
  }
});

function showEditorError(message) {
  ed("error").textContent = message;
  ed("error").classList.remove("hidden");
}

async function afterSave() {
  closeEditor();
  await loadTracks();
  loadFilters().catch((error) => console.error(error));  // new counts
}

edForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!editing) return;
  ed("error").classList.add("hidden");

  if (ed("folder").value === DELETE_CHOICE) {
    ed("confirm").classList.remove("hidden");  // asks before deleting
    return;
  }

  const form = new FormData();
  for (const name of ED_TEXT) form.append(name, ed(name).value);
  form.append("album", ed("album").value);
  form.append("genre", ed("genre").value);
  form.append("folder", ed("folder").value);
  form.append("cover_action", coverAction);
  if (coverAction === "replace" && coverBlob) form.append("cover", coverBlob, "cover");

  ed("submit").disabled = true;
  try {
    const before = editing;
    const saved = await api(`/tracks/${editing.song_id}`, { method: "POST", body: form });
    const moved = saved.path !== before.path ? `\n${before.path}\n→ ${saved.path}` : "";
    const status = saved.status !== before.status ? ` (${before.status} → ${saved.status})` : "";
    logEvent(`Saved ${saved.song_id} ${trackLabel(saved)}${status}${moved}`);
    await afterSave();
  } catch (error) {
    showEditorError(error.message);
    logEvent(`Could not save ${editing.song_id}: ${error.message}`, "error");
  } finally {
    ed("submit").disabled = false;
  }
});

ed("confirm-no").addEventListener("click", () => ed("confirm").classList.add("hidden"));
ed("confirm-yes").addEventListener("click", async () => {
  ed("confirm-yes").disabled = true;
  try {
    if (playingTrackId === editing.song_id) closePlayer();
    await api(`/tracks/${editing.song_id}`, { method: "DELETE" });
    logEvent(`Deleted ${editing.song_id} ${trackLabel(editing)} (file removed, row kept)`);
    await afterSave();
  } catch (error) {
    ed("confirm").classList.add("hidden");
    showEditorError(error.message);
  } finally {
    ed("confirm-yes").disabled = false;
  }
});

// Esc closes the dialog without saving; keep the state tidy when it does.
editor.addEventListener("close", () => { if (editing) closeEditor(); });


// --- Tabs -------------------------------------------------------------------

const tabs = {
  library: [document.getElementById("tab-button-library"), document.getElementById("tab-library")],
  playlists: [document.getElementById("tab-button-playlists"), document.getElementById("tab-playlists")],
};

function showTab(name) {
  for (const [key, [button, panel]] of Object.entries(tabs)) {
    button.classList.toggle("active", key === name);
    panel.classList.toggle("hidden", key !== name);
  }
  if (name === "playlists") {
    loadPlaylists().catch((error) => console.error(error));
    loadFolderPlaylists().catch((error) => console.error(error));
  }
}
tabs.library[0].addEventListener("click", () => showTab("library"));
tabs.playlists[0].addEventListener("click", () => showTab("playlists"));

// --- Playlist mode ----------------------------------------------------------
// Turned on with the "Playlist mode" button. A banner shows which playlist
// tracks are added to; every row gets a + at the far left. Tracks already in
// that playlist show ✓ (pressing it adds the track again; repeats are
// allowed). "Undo last" removes the most recent addition.
// Only active tracks can be added.

const modeChip = document.getElementById("mode-chip");
const modeBanner = document.getElementById("mode-banner");
const modeTarget = document.getElementById("mode-target");
const modeUndo = document.getElementById("mode-undo");
const MODE_KEY = "music-playlist-mode-v1";
let playlistMode = false;
let modeTrackIds = new Set();   // song IDs already in the target playlist
let lastAdd = null;             // { playlistId, position, label } for Undo
let playlistsCache = [];

function activePlaylists() {
  return playlistsCache.filter((p) => p.status === "active");
}

function refreshModeTargets() {
  const chosen = modeTarget.value || (savedMode().target || "");
  const list = activePlaylists();
  modeTarget.replaceChildren(...(list.length
    ? list.map((p) => option(String(p.id), `${p.name} (${p.tracks})`))
    : [option("", "No playlists yet: create one in the Playlists tab")]));
  if (list.some((p) => String(p.id) === String(chosen))) modeTarget.value = String(chosen);
}

function savedMode() {
  try { return JSON.parse(localStorage.getItem(MODE_KEY) || "{}") || {}; } catch (_) { return {}; }
}

function saveMode() {
  try { localStorage.setItem(MODE_KEY, JSON.stringify({ on: playlistMode, target: modeTarget.value })); }
  catch (_) { /* ignore */ }
}

async function loadModeTarget() {
  modeTrackIds = new Set();
  if (!modeTarget.value) return;
  try {
    const playlist = await api(`/playlists/${modeTarget.value}`);
    modeTrackIds = new Set(playlist.entries.map((e) => e.song_id));
  } catch (error) {
    logEvent(`Could not load the playlist: ${error.message}`, "error");
  }
}

async function setPlaylistMode(on) {
  playlistMode = on;
  modeChip.setAttribute("aria-pressed", on ? "true" : "false");
  modeBanner.classList.toggle("hidden", !on);
  if (on) {
    await loadPlaylists();
    await loadModeTarget();
  }
  saveMode();
  renderTable();
}

modeChip.addEventListener("click", () => setPlaylistMode(!playlistMode));
document.getElementById("mode-exit").addEventListener("click", () => setPlaylistMode(false));
modeTarget.addEventListener("change", async () => {
  lastAdd = null;
  modeUndo.disabled = true;
  saveMode();
  await loadModeTarget();
  renderTable();
});

async function addToModePlaylist(track, button) {
  const id = modeTarget.value;
  if (!id) {
    logEvent("Choose a playlist in the banner first", "error");
    return;
  }
  const name = modeTarget.selectedOptions[0] ? modeTarget.selectedOptions[0].textContent.replace(/ \(\d+\)$/, "") : id;
  button.disabled = true;
  try {
    const playlist = await api(`/playlists/${id}/tracks`, {
      method: "POST", body: JSON.stringify({ song_ids: [track.song_id] }) });
    modeTrackIds.add(track.song_id);
    lastAdd = { playlistId: Number(id), position: playlist.entries.length,
                label: `${trackLabel(track)} from ${name}` };
    modeUndo.disabled = false;
    button.textContent = "✓";
    button.classList.add("in-playlist");
    logEvent(`Added ${trackLabel(track)} to ${name}`);
    updateCachedPlaylist(playlist);
  } catch (error) {
    logEvent(`Could not add ${trackLabel(track)}: ${error.message}`, "error");
  } finally {
    button.disabled = false;
  }
}

modeUndo.addEventListener("click", async () => {
  if (!lastAdd) return;
  const undo = lastAdd;
  modeUndo.disabled = true;
  try {
    const playlist = await api(`/playlists/${undo.playlistId}`);
    const ids = playlist.entries.map((e) => e.song_id);
    ids.splice(undo.position - 1, 1);  // positions count from 1
    const updated = await api(`/playlists/${undo.playlistId}/tracks`, {
      method: "PUT", body: JSON.stringify({ song_ids: ids }) });
    lastAdd = null;
    logEvent(`Undid: removed ${undo.label}`);
    updateCachedPlaylist(updated);
    if (String(undo.playlistId) === modeTarget.value) {
      modeTrackIds = new Set(updated.entries.map((e) => e.song_id));
      renderTable();
    }
  } catch (error) {
    modeUndo.disabled = false;
    logEvent(`Undo failed: ${error.message}`, "error");
  }
});

function updateCachedPlaylist(playlist) {
  const index = playlistsCache.findIndex((p) => p.id === playlist.id);
  if (index >= 0) playlistsCache[index] = { ...playlistsCache[index], ...playlist, tracks: playlist.entries.length };
  if (openPlaylistId === playlist.id) renderPlaylist(playlist);
  renderPlaylistList();
  refreshModeTargets();
}

// --- Playlists tab ----------------------------------------------------------
// Every change is saved at once (there is no separate Save): the server
// rewrites the playlist files after each one.

const plItems = document.getElementById("pl-items");
const plError = document.getElementById("pl-error");
const plShowArchived = document.getElementById("pl-show-archived");
const plDetailError = document.getElementById("pl-detail-error");
const pl = (name) => document.getElementById(`pl-${name}`);
let openPlaylistId = null;
let openEntries = [];   // the open playlist's entries, in order

function showError(node, message) {
  node.textContent = message;
  node.classList.toggle("hidden", !message);
}

async function loadPlaylists() {
  playlistsCache = await api("/playlists");
  renderPlaylistList();
  refreshModeTargets();
}

function renderPlaylistList() {
  const shown = playlistsCache.filter((p) => plShowArchived.checked || p.status === "active");
  plItems.replaceChildren(...shown.map((p) => {
    const item = el("li");
    const button = el("button", p.id === openPlaylistId ? "selected" : "");
    button.type = "button";
    button.append(el("span", p.status === "archived" ? "archived" : "", p.name),
                  el("span", "muted", p.status === "archived" ? `archived · ${p.tracks}` : String(p.tracks)));
    button.addEventListener("click", () => openPlaylist(p.id));
    item.append(button);
    return item;
  }));
  if (!shown.length) plItems.append(el("li", "muted", "No playlists yet."));
}
plShowArchived.addEventListener("change", renderPlaylistList);

pl("new").addEventListener("submit", async (event) => {
  event.preventDefault();
  showError(plError, "");
  const name = pl("new-name").value.trim();
  if (!name) return;
  try {
    const playlist = await api("/playlists", { method: "POST", body: JSON.stringify({ name }) });
    pl("new-name").value = "";
    logEvent(`Created playlist ${playlist.name}`);
    await loadPlaylists();
    openPlaylist(playlist.id);
  } catch (error) {
    showError(plError, error.message);
    logEvent(`Could not create playlist: ${error.message}`, "error");
  }
});

async function openPlaylist(id) {
  openPlaylistId = id;
  showError(plDetailError, "");
  try {
    renderPlaylist(await api(`/playlists/${id}`));
  } catch (error) {
    showError(plDetailError, error.message);
  }
  renderPlaylistList();
}

function renderPlaylist(playlist) {
  openEntries = playlist.entries;
  pl("none").classList.add("hidden");
  pl("open").classList.remove("hidden");
  pl("name").value = playlist.name;
  pl("archive").textContent = playlist.status === "archived" ? "Unarchive" : "Archive";
  pl("sync").checked = !!playlist.sync;
  pl("sync").disabled = playlist.status === "archived";
  pl("status").textContent = playlist.status === "archived"
    ? "Archived: never synced" : (playlist.sync ? "Synced" : "Not synced");
  pl("file").textContent = playlist.file;
  pl("download").href = `/playlists/${playlist.id}/file`;
  pl("empty").classList.toggle("hidden", openEntries.length > 0);
  pl("entries").replaceChildren(...openEntries.map(renderEntry));
}

function renderEntry(entry, index) {
  const row = el("tr", entry.in_file ? "" : "not-in-file");
  row.draggable = true;
  row.dataset.index = String(index);
  row.append(el("td", "handle", `${index + 1} ⋮⋮`), el("td", "title", entry.title || ""),
             el("td", "", entry.artist || ""), el("td", "wrap", entry.folder),
             el("td", "", formatDuration(entry.duration_s)),
             el("td", "muted", entry.in_file ? "" : `${entry.status}: left out of the file`));
  const actions = el("td", "actions");
  const up = el("button", "button secondary small", "↑");
  const down = el("button", "button secondary small", "↓");
  const remove = el("button", "button danger small", "Remove");
  for (const b of [up, down, remove]) b.type = "button";
  up.disabled = index === 0;
  down.disabled = index === openEntries.length - 1;
  up.addEventListener("click", () => moveEntry(index, index - 1));
  down.addEventListener("click", () => moveEntry(index, index + 1));
  remove.addEventListener("click", () => saveOrder(openEntries.filter((_, i) => i !== index)));
  actions.append(up, down, remove);
  row.append(actions);

  // Drag a row onto another to move it there.
  row.addEventListener("dragstart", (event) => {
    event.dataTransfer.setData("text/plain", String(index));
    event.dataTransfer.effectAllowed = "move";
    row.classList.add("dragging");
  });
  row.addEventListener("dragend", () => row.classList.remove("dragging"));
  row.addEventListener("dragover", (event) => { event.preventDefault(); row.classList.add("drop-target"); });
  row.addEventListener("dragleave", () => row.classList.remove("drop-target"));
  row.addEventListener("drop", (event) => {
    event.preventDefault();
    row.classList.remove("drop-target");
    const from = Number(event.dataTransfer.getData("text/plain"));
    if (Number.isInteger(from) && from !== index) moveEntry(from, index);
  });
  return row;
}

function moveEntry(from, to) {
  if (to < 0 || to >= openEntries.length) return;
  const list = [...openEntries];
  const [moved] = list.splice(from, 1);
  list.splice(to, 0, moved);
  saveOrder(list);
}

async function saveOrder(entries) {
  showError(plDetailError, "");
  try {
    const playlist = await api(`/playlists/${openPlaylistId}/tracks`, {
      method: "PUT", body: JSON.stringify({ song_ids: entries.map((e) => e.song_id) }) });
    updateCachedPlaylist(playlist);
    renderPlaylist(playlist);
    logEvent(`Playlist ${playlist.name}: order saved (${playlist.entries.length} tracks)`);
  } catch (error) {
    showError(plDetailError, error.message);
    logEvent(`Playlist change failed: ${error.message}`, "error");
  }
}

async function changePlaylist(change) {
  showError(plDetailError, "");
  try {
    const playlist = await api(`/playlists/${openPlaylistId}`, { method: "POST", body: JSON.stringify(change) });
    renderPlaylist(playlist);
    const what = Object.entries(change).map(([k, v]) => `${k} = ${v}`).join(", ");
    logEvent(`Playlist ${playlist.name}: ${what}`);
    await loadPlaylists();
  } catch (error) {
    showError(plDetailError, error.message);
    logEvent(`Playlist change failed: ${error.message}`, "error");
    openPlaylist(openPlaylistId);  // show the saved state again
  }
}

pl("play").addEventListener("click", () => {
  // Plays the tracks that are in the file (active ones), in playlist order.
  const queue = openEntries.filter((e) => e.in_file);
  if (queue.length) startTrack(queue[0], queue);
  else logEvent("This playlist has no playable tracks", "error");
});

pl("rename").addEventListener("click", () => changePlaylist({ name: pl("name").value }));
pl("name").addEventListener("keydown", (event) => {
  if (event.key === "Enter") changePlaylist({ name: pl("name").value });
});
pl("archive").addEventListener("click", () => {
  const archived = pl("archive").textContent === "Unarchive";
  changePlaylist({ status: archived ? "active" : "archived" });
});
pl("sync").addEventListener("change", () => changePlaylist({ sync: pl("sync").checked }));

// --- Folder playlists -------------------------------------------------------

async function loadFolderPlaylists() {
  const folders = await api("/folder-playlists");
  document.getElementById("fp-rows").replaceChildren(...folders.map((f) => {
    const row = el("tr");
    const label = el("label", "check");
    const box = el("input");
    box.type = "checkbox";
    box.checked = !!f.playlist;
    box.addEventListener("change", async () => {
      box.disabled = true;
      try {
        await api("/folder-playlists", { method: "POST",
          body: JSON.stringify({ folder: f.folder, playlist: box.checked }) });
        logEvent(`Folder playlist ${f.folder}: ${box.checked ? "on" : "off"}`);
      } catch (error) {
        box.checked = !box.checked;
        showError(plError, error.message);
        logEvent(`Folder playlist change failed: ${error.message}`, "error");
      } finally {
        box.disabled = false;
      }
    });
    label.append(box, el("span", "", f.file.replace("_PLAYLISTS/Folders/", "")));
    const cell = el("td");
    cell.append(label);
    row.append(cell, el("td", "wrap", f.folder), el("td", "", String(f.tracks)),
               el("td", "muted", f.sync ? "yes" : "no"));
    return row;
  }));
}

// --- Start ------------------------------------------------------------------
buildColumnsPanel();
(async () => {
  // Restore the remembered search, filters and sort before the first load.
  const saved = savedFilters();
  searchBox.value = saved.q || "";
  setSelect(statusFilter, saved.status);
  setSelect(sortFilter, saved.sort || "path");
  try { await loadFilters(saved); } catch (error) { logEvent(`Could not load filters: ${error.message}`, "error"); }
  await loadTracks();
  await loadPlaylists().catch((error) => console.error(error));
  if (savedMode().on) await setPlaylistMode(true);
})();
pollLoop();
