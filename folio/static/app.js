"use strict";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];

const state = {
  path: "",
  find: "",        // library search text; while set, the table shows search results
  findMore: false,
  // Other lists use the same table: "favorites", "recent", "most-played", "playlists" (all of
  // them) or "playlist/5" (the songs in one). "" means a folder.
  list: "",
  listName: "",    // name of the open playlist
  entries: [],
  pages: new Map(),  // folder path -> { letter, page }, so going back returns to the same place
  selected: new Set(),
  folders: [],
  results: [],
  jobsTimer: null,
  lastJobsDone: 0,
  trashSelected: new Set(),
};

// ------------------------------------------------------------------ helpers

async function api(path, opts = {}) {
  const init = { ...opts, headers: { ...(opts.headers || {}) } };
  if (opts.json !== undefined) {
    init.method = init.method || "POST";
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(opts.json);
  }
  // location.origin never carries user:pass@, which fetch() refuses.
  const res = await fetch(new URL(path, location.origin), init);
  if (!res.ok) {
    let msg = res.statusText;
    try { msg = (await res.json()).detail || msg; } catch {}
    throw new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
  }
  return res.json();
}

function toast(msg, isError = false, action = null) {  // action: { label, run }, e.g. Undo
  const el = document.createElement("div");
  el.className = "toast" + (isError ? " error" : "");
  el.textContent = msg;
  if (action) {
    const b = document.createElement("button");
    b.textContent = action.label;
    b.addEventListener("click", () => { el.remove(); guard(action.run); });
    el.append(b);
  }
  $("#toasts").append(el);
  while ($$("#toasts .toast").length > 3) $("#toasts .toast").remove();
  setTimeout(() => el.remove(), action ? 8000 : isError ? 6000 : 3000);
}

async function guard(fn) {
  try { return await fn(); } catch (e) { toast(e.message, true); }
}

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const enc = encodeURIComponent;

function fmtDuration(sec) {
  if (!sec) return "";
  sec = Math.round(sec);
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  return (h ? `${h}:${String(m).padStart(2, "0")}` : m) + ":" + String(s).padStart(2, "0");
}

function fmtSize(b) {
  if (b == null) return "";
  if (b < 1024) return b + " B";
  if (b < 1024 ** 2) return (b / 1024).toFixed(0) + " KB";
  if (b < 1024 ** 3) return (b / 1024 ** 2).toFixed(1) + " MB";
  return (b / 1024 ** 3).toFixed(2) + " GB";
}

const folderLabel = (p) => (p === "" ? "Music (top level)" : p);
const icon = (id) => `<svg class="i"><use href="#i-${id}"/></svg>`;
const coverUrl = (path, size) => `/api/cover?path=${enc(path)}&size=${size}`;
const plural = (n, w) => `${n.toLocaleString()} ${w}${n === 1 ? "" : "s"}`;

function fmtLong(sec) {  // "38 min", "2 h 05 min"
  if (!sec) return "";
  const m = Math.round(sec / 60);
  return m < 60 ? `${m} min` : `${Math.floor(m / 60)} h ${String(m % 60).padStart(2, "0")} min`;
}

// Pressing Enter submits a form with its *first* button, which in these dialogs is Cancel.
// Make Cancel a plain button so Enter means OK.
$$("dialog button[value=cancel]").forEach((b) => {
  b.type = "button";
  b.addEventListener("click", () => b.closest("dialog").close("cancel"));
});

function openDialog(dlg) {
  return new Promise((resolve) => {
    dlg.returnValue = "";
    dlg.addEventListener("close", () => resolve(dlg.returnValue === "ok"), { once: true });
    dlg.showModal();
  });
}

async function askName(title, initial = "") {
  $("#dlg-name-title").textContent = title;
  const input = $("#dlg-name-input");
  input.value = initial;
  const p = openDialog($("#dlg-name"));
  input.focus();
  const dot = initial.lastIndexOf(".");
  input.setSelectionRange(0, dot > 0 ? dot : initial.length);
  return (await p) ? input.value.trim() : null;
}

async function confirmBox(title, text, okLabel = "OK") {
  $("#dlg-confirm-title").textContent = title;
  $("#dlg-confirm-text").textContent = text;
  $("#dlg-confirm-ok").textContent = okLabel;
  return openDialog($("#dlg-confirm"));
}

// ------------------------------------------------------------------ menu

// A small menu of actions: beside the button or pointer, or from the bottom edge on a phone.
let menuFrom = null;

function openMenu(items, { button = null, x = 0, y = 0, title = "" } = {}) {
  const menu = $("#menu");
  menuFrom = button;
  menu.innerHTML = title ? `<div class="menu-title">${esc(title)}</div>` : "";
  for (const it of items.filter(Boolean)) {
    const b = document.createElement("button");
    b.type = "button";
    b.setAttribute("role", "menuitem");
    b.className = `ghost${it.danger ? " danger" : ""}`;
    b.innerHTML = `${icon(it.icon)}<span>${esc(it.label)}</span>`;
    b.addEventListener("click", () => { closeMenu(); it.run(); });
    menu.append(b);
  }
  menu.hidden = $("#menu-back").hidden = false;
  if (matchMedia("(max-width: 860px)").matches) {
    menu.style.left = menu.style.top = "";
  } else {
    if (button) { const r = button.getBoundingClientRect(); x = r.right - menu.offsetWidth; y = r.bottom + 4; }
    if (y + menu.offsetHeight > innerHeight - 8) y = Math.max(8, (button ? button.getBoundingClientRect().top - 4 : y) - menu.offsetHeight);
    menu.style.left = `${Math.max(8, Math.min(x, innerWidth - menu.offsetWidth - 8))}px`;
    menu.style.top = `${y}px`;
  }
  $("button", menu).focus({ preventScroll: true });
}

function closeMenu() {
  if ($("#menu").hidden) return;
  $("#menu").hidden = $("#menu-back").hidden = true;
  menuFrom?.focus({ preventScroll: true });
  menuFrom = null;
}
$("#menu-back").addEventListener("click", closeMenu);
$("#menu-back").addEventListener("contextmenu", (e) => { e.preventDefault(); closeMenu(); });
addEventListener("resize", closeMenu);
$("#menu").addEventListener("keydown", (e) => {
  if (e.key === "Escape" || e.key === "Tab") { e.preventDefault(); e.stopPropagation(); closeMenu(); return; }
  const step = { ArrowDown: 1, ArrowUp: -1 }[e.key];
  if (!step) return;
  e.preventDefault();
  const all = $$("#menu button"), i = all.indexOf(document.activeElement);
  all[(i + step + all.length) % all.length].focus();
});

// ------------------------------------------------------------------ address & Back button

// Every place has an address (#/folder, #favorites, #find/words), so the browser's Back button
// and the phone's back gesture work. `restoring` is set while going to an address from history.
let restoring = false;
const scrolls = new Map();  // address -> how far its list was scrolled
const folderUrl = (path) => `#/${path.split("/").map(enc).join("/")}`;

function setUrl(url, replace = false) {
  if (restoring || replace || location.hash === url) history.replaceState(null, "", url);
  else history.pushState(null, "", url);
}

function readUrl() {
  const raw = location.hash.slice(1);
  try { return decodeURIComponent(raw); } catch { return raw; }  // a "%" typed by hand
}

async function goToUrl() {
  const h = readUrl(), top = scrolls.get(location.hash) || 0;
  restoring = true;
  try {
    if (h.startsWith("find/")) {
      showView("library", false);
      state.list = "";
      state.find = $("#lib-find").value = h.slice(5);
      await runFind();
    } else if (isList(h) || h === "download" || h === "trash") {
      await showView(h);
    } else {
      state.find = $("#lib-find").value = "";
      state.path = h.startsWith("/") ? h.slice(1) : "";
      await showView("library");
    }
    $("#lib-body").scrollTop = top;
  } finally { restoring = false; }
}
addEventListener("popstate", () => { closeMenu(); $$("dialog[open]").forEach((d) => d.close("cancel")); goToUrl(); });
$("#lib-body").addEventListener("scroll", (e) => scrolls.set(location.hash, e.target.scrollTop));

// ------------------------------------------------------------------ tabs & status

function markTab(name) {
  $$(".tab").forEach((t) => t.classList.toggle("active", t.dataset.view === name));
}

const isList = (name) => /^(favorites|recent|most-played|playlists|playlist\/\d+)$/.test(name);
const playlistId = () => (state.list.startsWith("playlist/") ? Number(state.list.slice(9)) : null);

function showView(name, load = true) {
  const view = isList(name) ? "library" : name;  // these lists use the Library page
  document.body.dataset.view = view;
  markTab(name.startsWith("playlist/") ? "playlists" : name === "recent" || name === "most-played" ? "library" : name);
  $$(".view").forEach((v) => v.classList.toggle("active", v.id === "view-" + view));
  if (view === "library") state.list = isList(name) ? name : "";
  if (state.list) { clearTimeout(findTimer); state.find = $("#lib-find").value = ""; }
  if (name === "download") { loadFolders(); pollJobs(); }
  if (name === "trash") loadTrash();
  if (name !== "library") setUrl(`#${name}`);  // a folder's address is set once it's loaded
  if (view === "library" && load) return refreshList();
}

$$(".tab").forEach((t) => t.addEventListener("click", () => {
  if (t.dataset.view === "library") {  // always the start page, wherever you were
    clearTimeout(findTimer);
    state.path = "";
    state.find = $("#lib-find").value = "";
    state.pages.delete("");
  }
  showView(t.dataset.view);
}));

async function refreshStatus() {
  try {
    const s = await api("/api/status");
    const n = (x, w) => `${x.toLocaleString()} ${w}${x === 1 ? "" : "s"}`;
    $("#status-text").textContent = `${n(s.tracks, "song")} · ${n(Math.max(0, s.folders - 1), "folder")}` + (s.scanning ? " · listing files…" : "")
      + (s.tags_pending ? ` · reading tags (${s.tags_pending.toLocaleString()} left)` : "");
  } catch {}
}
$("#btn-scan").addEventListener("click", () => guard(async () => {
  await api("/api/scan", { method: "POST" });
  toast("Rescan started");
  setTimeout(refreshStatus, 2500);
}));

// ------------------------------------------------------------------ library

async function loadDir(path) {
  if (state.list) { state.list = ""; markTab("library"); }
  if (state.find) { state.find = ""; $("#lib-find").value = ""; }
  const loading = setTimeout(() => {  // only for slow loads, so fast ones don't flicker
    $("#empty-folder").hidden = true;
    $("#file-rows").innerHTML = `<tr><td colspan="5" class="empty">Loading…</td></tr>`;
  }, 300);
  await guard(async () => {
    const data = await api(`/api/list?path=${enc(path)}`);
    if (state.list) return;  // switched to another list meanwhile
    state.path = data.path;
    state.entries = data.entries;
    state.art = data.art;
    state.link = data.link;
    state.selected.clear();
    renderCrumbs();
    renderRows();
    if ($("#view-library").classList.contains("active")) setUrl(folderUrl(state.path));
  });
  clearTimeout(loading);
}

let findTimer = null, findSeq = 0;

async function runFind() {
  const q = state.find, seq = ++findSeq;
  await guard(async () => {
    const data = await api(`/api/find?q=${enc(q)}`);
    if (seq !== findSeq || state.find !== q) return;  // a newer search is under way
    state.entries = data.entries;
    state.findMore = data.more;
    state.selected.clear();
    setUrl(`#find/${enc(q)}`, location.hash.startsWith("#find/"));  // typing on doesn't fill the history
    renderCrumbs();
    renderRows();
  });
}

async function loadList() {
  const list = state.list, id = playlistId();
  await guard(async () => {
    let data;
    try {
      data = await api(id ? `/api/playlists/${id}` : `/api/${list}`);
    } catch (e) {
      if (id && state.list === list) showView("playlists");  // e.g. deleted on the phone
      throw e;
    }
    if (state.list !== list) return;  // left it meanwhile
    state.entries = data.entries;
    state.listName = data.name || "";
    state.selected.clear();
    renderCrumbs();
    renderRows();
  });
}

// Reload whatever the table shows: a song list, the search results, or the current folder.
function refreshList() {
  if (state.list) return loadList();
  return state.find ? runFind() : loadDir(state.path);
}

$("#lib-find").addEventListener("input", (e) => {
  clearTimeout(findTimer);
  const q = e.target.value.trim();
  if (!q) {  // cleared: back to the folder
    if (state.find) { state.find = ""; findSeq++; loadDir(state.path); }
    return;
  }
  findTimer = setTimeout(() => {
    if (state.list) { state.list = ""; markTab("library"); }  // search covers the whole library
    state.find = q;
    runFind();
  }, 250);
});
$("#lib-find").addEventListener("keydown", (e) => {
  if (e.key === "Escape" && e.target.value) { e.target.value = ""; e.target.dispatchEvent(new Event("input")); }
});

function fmtAgo(iso) {
  if (!iso) return "";
  const s = (Date.now() - new Date(iso)) / 1000;
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return new Date(iso).toLocaleDateString();
}

function linkSummary(r) {
  if (!r) return "";
  const n = r.new ?? r.queued;  // "queued" in results saved before v19
  return `${n ? `${plural(n, "new song")} found` : "no new songs"} · ${r.already} already had`;
}

function renderLink() {
  const link = state.find || state.list ? null : state.link;
  $("#link-bar").hidden = !link;
  $("#btn-link").hidden = !!state.find || !!state.list || !!link;
  if (!link) return;
  const a = $("#link-url");
  a.href = link.url;
  a.textContent = link.url.replace(/^https?:\/\/(www\.)?/, "");
  $("#link-status").textContent = link.last_check
    ? `Checked ${fmtAgo(link.last_check)}: ${linkSummary(link.last_result)}` : "Not checked yet";
}

async function editLink() {
  const input = $("#dlg-link-url");
  input.value = state.link?.url || "";
  const p = openDialog($("#dlg-link"));
  input.focus();
  if (!(await p) || !input.value.trim()) return;
  await guard(async () => {
    state.link = await api("/api/links", { json: { folder: state.path, url: input.value.trim() } });
    renderLink();
    toast("Folder linked. Use Check for new songs to see what's missing.");
  });
}

const checkLink = (folder) => api("/api/links/check", { json: { folder } });

function checkingLinks(on) {  // one check at a time, whichever button started it
  $("#btn-link-check").disabled = $("#btn-check-links").disabled = on;
}

// Show the new songs a check found, [{folder, songs}], and download the ones picked.
async function chooseNew(groups) {
  const all = groups.flatMap((g) => g.songs.map((s) => ({ ...s, folder: g.folder })));
  $("#dlg-new-title").textContent = `${plural(all.length, "new song")} found`;
  let i = 0;
  $("#dlg-new-list").innerHTML = groups.map((g) => `<h4>${esc(folderLabel(g.folder))}</h4>` + g.songs.map((s) => `
    <label><input type="checkbox" data-i="${i++}"><span class="t">${esc(s.title)}</span>
      <span class="d${s.duration >= 1200 ? " long" : ""}">${s.duration ? fmtDuration(s.duration) : ""}</span></label>`).join("")).join("");
  const boxes = $$("#dlg-new-list input"), toggle = $("#dlg-new-all"), ok = $("#dlg-new-ok");
  const picked = () => boxes.filter((b) => b.checked).map((b) => all[b.dataset.i]);
  const paint = () => {
    const p = picked();
    toggle.checked = p.length === all.length;
    toggle.indeterminate = p.length > 0 && p.length < all.length;
    ok.disabled = !p.length;
    const time = fmtLong(p.reduce((n, s) => n + (s.duration || 0), 0));
    ok.textContent = p.length ? `Download ${plural(p.length, "song")}${time ? ` (${time})` : ""}` : "Download";
  };
  $("#dlg-new-list").onchange = paint;
  toggle.onchange = () => { const on = toggle.checked; boxes.forEach((b) => { b.checked = on; }); paint(); };
  paint();
  if (!(await openDialog($("#dlg-new")))) return;
  const songs = picked();
  for (const g of groups) {
    const mine = songs.filter((s) => s.folder === g.folder).map(({ id, title, url }) => ({ id, title, url }));
    if (mine.length) await api("/api/links/download", { json: { folder: g.folder, songs: mine } });
  }
  toast(`${plural(songs.length, "song")} queued · see the Download tab`);
  pollJobs();
}

$("#btn-link").addEventListener("click", editLink);
$("#btn-link-edit").addEventListener("click", editLink);
$("#btn-link-remove").addEventListener("click", async () => {
  if (!(await confirmBox("Unlink this folder?", "The songs stay. Folio just forgets the link.", "Unlink"))) return;
  await guard(async () => {
    await api("/api/links/remove", { json: { folder: state.path } });
    state.link = null;
    renderLink();
  });
});
$("#btn-link-check").addEventListener("click", async () => {
  const btn = $("#btn-link-check"), folder = state.path;
  checkingLinks(true);
  btn.textContent = "Checking…";
  await guard(async () => {
    const r = await checkLink(folder);
    if (state.link?.folder === folder) {  // the user may have opened another folder meanwhile
      state.link = { ...state.link, last_check: new Date().toISOString(), last_result: r };
      renderLink();
    }
    if (r.songs.length) await chooseNew([{ folder, songs: r.songs }]);
    else toast(`No new songs (${r.already} already had)`);
  });
  checkingLinks(false);
  btn.textContent = "Check for new songs";
});

function renderCrumbs() {
  renderLink();
  const nav = $("#crumbs");
  if (state.list) {
    const title = { favorites: "Favorites", playlists: "Playlists", recent: "Recently added",
                    "most-played": "Most played" }[state.list] || state.listName;
    $("#lib-title").textContent = title;
    document.title = `${title} · Folio`;
    nav.innerHTML = playlistId() ? `<a href="#playlists" data-list="playlists">Playlists</a>`
      : state.list === "recent" || state.list === "most-played" ? `<a href="#/" data-path="">Music</a>` : "";
  } else if (state.find) {
    $("#lib-title").textContent = `Results for “${state.find}”`;
    const here = state.path ? state.path.split("/").pop() : "Music";
    nav.innerHTML = `<a href="${esc(folderUrl(state.path))}" data-path="${esc(state.path)}">← Back to ${esc(here)}</a>`;
  } else {
    const parts = state.path ? state.path.split("/") : [];
    $("#lib-title").textContent = parts.length ? parts[parts.length - 1] : "Music";
    document.title = parts.length ? `${parts[parts.length - 1]} · Folio` : "Folio";
    const links = [];
    let acc = "";
    if (parts.length) links.push(`<a href="#/" data-path="">Music</a>`);
    for (const part of parts.slice(0, -1)) {
      acc = acc ? `${acc}/${part}` : part;
      links.push(`<a href="${esc(folderUrl(acc))}" data-path="${esc(acc)}">${esc(part)}</a>`);
    }
    nav.innerHTML = links.join(`<span class="slash">/</span>`);
  }
  $$("#crumbs a").forEach((a) => {
    if (a.dataset.list) {
      a.addEventListener("click", (e) => { e.preventDefault(); showView(a.dataset.list); });
      return;
    }
    a.addEventListener("click", (e) => { e.preventDefault(); loadDir(a.dataset.path); });
    makeDropTarget(a, a.dataset.path);
  });
}

// A folder of songs with cover art (and no subfolders) is shown like an album:
// big cover, numbered track list.
function albumInfo() {
  if (state.find || state.list || state.entries.some((e) => e.type === "dir")) return null;
  const songs = state.entries.filter(isAudio);
  const withArt = songs.find((e) => e.track?.has_art);  // the cover comes from the songs' own metadata
  if (!withArt) return null;
  const common = (key) => {
    const vals = new Set(songs.map((e) => e.track?.[key]).filter(Boolean));
    return vals.size === 1 ? [...vals][0] : null;
  };
  const artist = common("album_artist") || common("artist")
    || (songs.some((e) => e.track?.artist) ? "Various artists" : "");
  return { songs, artist, album: common("album"), year: common("year"), cover: withArt.path };
}

// Folders with many subfolders are shown in pages, with letters to jump to.
const PAGE_SIZE = 50;

function letterOf(name) {
  const c = name.trim().normalize("NFD").charAt(0).toUpperCase();
  if (/\p{Script=Bengali}/u.test(c)) return "বাংলা";
  return /\p{L}/u.test(c) ? c : "#";
}

// Which entries of the current list are on screen. `pages` is 0 for lists that aren't paged.
function pageInfo() {
  const all = state.entries, dirs = all.filter((e) => e.type === "dir");
  if (state.find || state.list || dirs.length <= PAGE_SIZE) return { shown: all, pages: 0 };
  const letters = [...new Set(dirs.map((e) => letterOf(e.name)))];
  const view = state.pages.get(state.path) || { letter: "", page: 0 };
  const letter = letters.includes(view.letter) ? view.letter : "";  // its last folder may be gone
  const list = letter ? dirs.filter((e) => letterOf(e.name) === letter) : all;
  const pages = Math.ceil(list.length / PAGE_SIZE);
  const page = Math.min(view.page, pages - 1);
  const start = page * PAGE_SIZE;
  return { shown: list.slice(start, start + PAGE_SIZE), pages, page, letter, letters, start, total: list.length };
}

function goToPage(letter, page) {
  state.pages.set(state.path, { letter, page });
  state.selected.clear();  // never leave something selected that isn't on screen
  renderRows();
}

function renderPager(info) {
  const bar = $("#letters"), pager = $("#pager");
  bar.hidden = !info.pages;
  pager.hidden = info.pages < 2;
  if (!info.pages) return;
  bar.innerHTML = ["", ...info.letters].map((l) =>
    `<button class="ghost small" data-letter="${esc(l)}" aria-pressed="${l === info.letter}">${esc(l || "All")}</button>`).join("");
  const on = $("[aria-pressed=true]", bar);  // on a phone the letters scroll sideways
  bar.scrollLeft = on.offsetLeft - (bar.clientWidth - on.offsetWidth) / 2;
  $("#page-text").textContent = `${info.start + 1}–${info.start + info.shown.length} of ${info.total}`;
  $("#page-prev").disabled = info.page === 0;
  $("#page-next").disabled = info.page === info.pages - 1;
}

$("#letters").addEventListener("click", (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  goToPage(b.dataset.letter, 0);
  $("#letters [aria-pressed=true]").focus({ preventScroll: true });  // the buttons were redrawn
});
for (const [id, step] of [["#page-prev", -1], ["#page-next", 1]]) {
  $(id).addEventListener("click", () => {
    const { letter, page } = pageInfo();
    goToPage(letter, page + step);
  });
}

// Turn to the page a new or renamed entry is on.
function showEntry(path) {
  const i = state.entries.findIndex((e) => e.path === path);
  if (i < 0 || !pageInfo().pages) return;
  if (!pageInfo().shown.some((e) => e.path === path)) goToPage("", Math.floor(i / PAGE_SIZE));
  $(`#file-rows tr[data-path="${CSS.escape(path)}"]`)?.scrollIntoView({ block: "center" });
}

function renderRows() {
  const album = albumInfo();
  if (album && album.songs.every((e) => e.track?.track_no)) {  // play order = track order
    const key = (e) => (isAudio(e) ? [e.track.disc_no || 1, e.track.track_no] : [1e9, 0]);
    state.entries.sort((a, b) => {
      const ka = key(a), kb = key(b);
      return ka[0] - kb[0] || ka[1] - kb[1] || a.name.localeCompare(b.name);
    });
  }
  $("#lib-body").classList.toggle("album", !!album);
  $("#album-art").hidden = !album;
  if (album) {
    const img = $("#album-img");
    const src = coverUrl(album.cover, 600);
    if (img.getAttribute("src") !== src) img.src = src;
    $("#album-caption").textContent = [album.album, album.year && `(${album.year})`].filter(Boolean).join(" ");
  }

  // summary line under the title
  const dirs = state.entries.filter((e) => e.type === "dir").length;
  const songs = state.entries.filter(isAudio);
  const total = songs.reduce((n, e) => n + (e.track?.duration || 0), 0);
  state.metaHtml = (state.find
    ? [plural(state.entries.length, "result") + (state.findMore ? " (the first ones; add words to narrow down)" : "")]
    : [album?.artist && `By <strong>${esc(album.artist)}</strong>`, album?.year,
       state.list === "playlists" && state.entries.length && plural(state.entries.length, "playlist"),
       dirs && plural(dirs, "folder"), songs.length && plural(songs.length, "song"), fmtLong(total)]
  ).filter(Boolean).join(" · ");

  const tbody = $("#file-rows");
  tbody.innerHTML = "";
  $("#empty-folder").hidden = state.entries.length > 0 || !!state.find || !!state.list;
  $("#find-empty").hidden = state.entries.length > 0 || !(state.find || state.list);
  $("#find-empty").textContent = state.list ? {
    favorites: "No favorites yet. Click the heart next to a song to add it.",
    recent: "No songs in the library yet.",
    "most-played": "Nothing here yet. Songs show up once you've listened to at least half of them.",
    playlists: "No playlists yet. Create one here, or choose Add to playlist in the ⋯ menu of a song or folder.",
  }[state.list] || "This playlist is empty. Choose Add to playlist in the ⋯ menu of a song or folder."
    : `No folders or songs match “${state.find}”.`;
  const info = pageInfo();
  renderPager(info);
  let n = 0;
  for (const e of info.shown) {
    const tr = document.createElement("tr");
    tr.dataset.path = e.path;
    tr.draggable = e.type !== "playlist";
    tr.className = e.type === "dir" || e.type === "playlist" ? "is-dir" : e.audio ? "is-song" : "is-file";
    const t = e.track;
    let lead, main, sub = "";
    if (e.type === "dir") {
      lead = `<span class="thumb folder">${icon("folder")}</span>`;  // folders: icon and name only
      main = `<a href="${esc(folderUrl(e.path))}" class="open title">${esc(e.name)}</a>`;
    } else if (e.type === "playlist") {
      lead = `<span class="thumb folder">${icon("list")}</span>`;
      main = `<a href="#${esc(e.path)}" class="open title">${esc(e.name)}</a>`;
      sub = [plural(e.count, "song"), fmtLong(e.duration)].filter(Boolean).join(" · ");
    } else if (e.audio) {
      n += 1;
      lead = album ? `<span class="num">${t?.track_no || n}</span>`
        : t?.has_art ? `<img class="thumb" loading="lazy" src="${coverUrl(e.path, 96)}" alt="">`
        : `<span class="thumb">${icon("note")}</span>`;
      main = `<button class="play title" title="Play">${esc(t?.title || e.name)}</button>`;
      const artist = t?.artist || "";
      sub = album ? (artist && artist !== album.artist ? artist : "")
        : [e.plays && plural(e.plays, "play"), artist, t?.album].filter(Boolean).join(" · ");
    } else {
      lead = `<span class="thumb">▢</span>`;
      main = `<span class="title plain">${esc(e.name)}</span>`;
      sub = fmtSize(e.size);
    }
    const where = (state.find || state.list) && e.dir !== undefined
      ? `<a class="where" href="${esc(folderUrl(e.dir))}" data-path="${esc(e.dir)}">in ${esc(e.dir || "Music")}</a>` : "";
    tr.innerHTML = `
      <td class="c-lead">${lead}</td>
      <td class="c-name"${e.audio ? "" : ` colspan="3"`}>${main}${sub ? `<span class="sub">${esc(sub)}</span>` : ""}${where}</td>
      ${e.audio ? `<td class="c-fav">${t?.id ? `<button class="ghost heart">${icon("heart")}</button>` : ""}</td>
      <td class="c-num">${fmtDuration(t?.duration)}</td>` : ""}
      <td class="c-more"><button class="ghost more" aria-label="Actions for ${esc(t?.title || e.name)}" title="More actions">${icon("more")}</button></td>`;
    const more = $(".more", tr);
    more.addEventListener("click", (ev) => { ev.stopPropagation(); rowMenu(e, { button: more }); });
    tr.addEventListener("contextmenu", (ev) => { ev.preventDefault(); rowMenu(e, { x: ev.clientX, y: ev.clientY }); });
    if (e.type === "playlist") {
      tr.addEventListener("click", (ev) => { ev.preventDefault(); showView(e.path); });
      tbody.append(tr);
      continue;
    }
    if (e.type !== "dir") tr.title = `${e.name} · ${fmtSize(e.size)}`;
    tr.addEventListener("click", (ev) => {
      if (ev.target.closest(".where, .heart")) return;
      ev.preventDefault();
      if (state.selected.size || ev.metaKey || ev.ctrlKey) toggleSelect(e.path, !state.selected.has(e.path));  // picking several
      else if (e.type === "dir") loadDir(e.path);
      else if (e.audio) playList(state.entries, e);  // this song, then the rest
    });
    $(".where", tr)?.addEventListener("click", (ev) => { ev.preventDefault(); loadDir(e.dir); });
    const heart = $(".heart", tr);
    if (heart) {
      paintHeart(heart, t);
      heart.addEventListener("click", () => toggleFavorite(t));
    }
    tr.addEventListener("dragstart", (ev) => {
      if (!state.selected.has(e.path)) {  // only for the drag: not left selected afterwards
        clearSelection();
        toggleSelect(e.path, true);
        tr.addEventListener("dragend", unselect, { once: true });
      }
      ev.dataTransfer.setData("application/x-folio-paths", JSON.stringify([...state.selected]));
      ev.dataTransfer.effectAllowed = "move";
    });
    if (e.type === "dir") makeDropTarget(tr, e.path);
    if (playlistId()) makeOrderTarget(tr, e.path);
    tbody.append(tr);
  }
  $("#lib-body").scrollTop = 0;
  updateActions();
  markPlayingRow();
}

// What can be done with one row: its ⋯ button, or a right click / long press.
function rowMenu(e, at) {
  const inList = !!playlistId();
  if (e.type === "playlist") {
    const id = Number(e.path.split("/")[1]);
    return openMenu([
      { label: "Open", icon: "list", run: () => showView(e.path) },
      { label: "Rename", icon: "edit", run: () => renamePlaylist(id, e.name) },
      { label: "Delete playlist", icon: "trash", danger: true, run: () => deletePlaylist(id, e.name) },
    ], { ...at, title: e.name });
  }
  if (state.selected.size > 1 && state.selected.has(e.path)) return selectionMenu(at);
  const dir = e.type === "dir";
  openMenu([
    dir && { label: "Play folder", icon: "play", run: () => playFolder(e.path) },
    dir && { label: "Add folder to queue", icon: "queue-add", run: () => playFolder(e.path, true) },
    e.audio && { label: "Play", icon: "play", run: () => playList(state.entries, e) },
    e.audio && { label: "Play next", icon: "next", run: () => playNext(e) },
    e.audio && { label: "Add to queue", icon: "queue-add", run: () => enqueue([e]) },
    e.dir !== undefined && { label: "Show in folder", icon: "folder", run: async () => { await loadDir(e.dir); showEntry(e.path); } },
    ...editItems([e]),
    !state.selected.has(e.path) && { label: "Select several", icon: "check", run: () => toggleSelect(e.path, true) },
    { label: "Cancel", icon: "x", run: unselect },
  ], { ...at, title: e.track?.title || e.name });
}

// The same for all the selected rows.
function selectionMenu(at) {
  const sel = selectedEntries(), songs = sel.filter(isAudio);
  openMenu([
    songs.length && { label: `Play ${plural(songs.length, "song")}`, icon: "play", run: () => playList(songs) },
    songs.length && { label: "Add to queue", icon: "queue-add", run: () => enqueue(songs) },
    ...editItems(sel),
    { label: "Select all", icon: "check", run: selectAll },
    { label: "Cancel", icon: "x", run: unselect },
  ], { ...at, title: `${sel.length} selected` });
}

// Folders are only deleted one at a time, so a slip can't take a big part of the library.
const canDelete = (sel) => sel.length === 1 || !sel.some((e) => e.type === "dir");

// Inside a playlist, Delete would trash the file itself, so there is only Remove from playlist.
function editItems(sel) {
  const inList = !!playlistId(), one = sel.length === 1 && sel[0];
  return [
    inList && { label: "Move up", icon: "up", run: () => moveRows(sel, -1) },
    inList && { label: "Move down", icon: "down", run: () => moveRows(sel, 1) },
    sel.some((e) => e.audio || e.type === "dir") && { label: "Add to playlist", icon: "list", run: () => addToPlaylist(sel) },
    one && !inList && { label: "Rename", icon: "edit", run: () => renameEntry(one) },
    !inList && { label: "Move", icon: "folder", run: () => moveEntries(sel) },
    one && one.audio && { label: "Edit tags", icon: "note", run: () => editTags(one) },
    inList && { label: "Remove from playlist", icon: "trash", danger: true, run: () => removeFromPlaylist(sel) },
    !inList && canDelete(sel) && { label: "Delete", icon: "trash", danger: true, run: () => deleteEntries(sel) },
  ];
}

$("#btn-more").addEventListener("click", (ev) => {
  const folder = !state.find && !state.list;
  openMenu([
    folder && { label: "New folder", icon: "folder-add", run: () => $("#btn-mkdir").click() },
    folder && { label: "Upload files", icon: "upload", run: () => $("#upload-input").click() },
    folder && !state.link && { label: "Link to a playlist", icon: "link", run: editLink },
    state.entries.length && state.list !== "playlists" && { label: "Select all", icon: "check", run: selectAll },
    { label: "Rescan the music folder", icon: "clock", run: () => $("#btn-scan").click() },
  ], { button: ev.currentTarget });
});

// ------------------------------------------------------------------ playlists

$$("#shortcuts a").forEach((a) => a.addEventListener("click", (e) => { e.preventDefault(); showView(a.dataset.list); }));

$("#btn-pl-new").addEventListener("click", async () => {
  const name = await askName("New playlist");
  if (!name) return;
  await guard(async () => {
    const r = await api("/api/playlists", { json: { name } });
    showView(`playlist/${r.id}`);
  });
});

$("#btn-pl-rename").addEventListener("click", () => renamePlaylist(playlistId(), state.listName));

async function renamePlaylist(id, old) {
  const name = await askName("Rename playlist", old);
  if (!name || name === old) return;
  await guard(async () => {
    await api(`/api/playlists/${id}/rename`, { json: { name } });
    await refreshList();
  });
}

$("#btn-pl-delete").addEventListener("click", () => deletePlaylist(playlistId(), state.listName));

async function deletePlaylist(id, name) {
  if (!(await confirmBox("Delete this playlist?", `“${name}” will be deleted here and in your phone apps. The songs stay in your library.`, "Delete playlist"))) return;
  await guard(async () => {
    await api(`/api/playlists/${id}/delete`, { method: "POST" });
    toast("Playlist deleted");
    showView("playlists");
  });
}

async function addToPlaylist(entries_) {
  const paths = entries_.map((e) => e.path);
  const list = $("#dlg-pl-list"), name = $("#dlg-pl-name"), okBtn = $("#dlg-pl-ok");
  await guard(async () => {
    const { entries } = await api("/api/playlists");
    let chosen = null;
    const paint = () => {
      $$("li", list).forEach((li) => li.classList.toggle("chosen", Number(li.dataset.id) === chosen));
      okBtn.disabled = !chosen && !name.value.trim();
    };
    list.hidden = !entries.length;
    list.innerHTML = entries.map((p) => `<li data-id="${p.id}">${esc(p.name)} <span class="muted small">${plural(p.count, "song")}</span></li>`).join("");
    $$("li", list).forEach((li) => {
      li.addEventListener("click", () => { chosen = Number(li.dataset.id); name.value = ""; paint(); });
      li.addEventListener("dblclick", () => $("#dlg-pl").close("ok"));
    });
    name.value = "";
    name.oninput = () => { chosen = null; paint(); };
    paint();
    if (!(await openDialog($("#dlg-pl")))) return;
    const r = chosen ? await api(`/api/playlists/${chosen}/add`, { json: { paths } })
      : await api("/api/playlists", { json: { name: name.value, paths } });
    toast(`${r.added ? `Added ${plural(r.added, "song")} to` : "No new songs for"} “${r.name}”`
      + (r.already ? ` (${r.already} already there)` : ""));
    clearSelection();
    updateActions();
    if (playlistId() === r.id) loadList();
  });
}

const removeFromPlaylist = (sel) => guard(async () => {
  const id = playlistId(), before = state.entries.map((e) => e.track.id);
  await api(`/api/playlists/${id}/remove`, { json: { ids: sel.map((e) => e.track.id) } });
  await refreshList();
  toast(`Removed ${plural(sel.length, "song")} from the playlist`, false, { label: "Undo", run: async () => {
    await api(`/api/playlists/${id}/add`, { json: { paths: sel.map((e) => e.path) } });
    await api(`/api/playlists/${id}/order`, { json: { ids: before } });
    if (playlistId() === id) await loadList();
  } });
});

// Show the new order at once, then save it.
async function reorder(entries) {
  const body = $("#lib-body"), top = body.scrollTop, keep = [...state.selected];
  state.entries = entries;
  renderRows();
  keep.forEach((p) => toggleSelect(p, true));
  body.scrollTop = top;
  try {
    await api(`/api/playlists/${playlistId()}/order`, { json: { ids: entries.map((e) => e.track.id) } });
  } catch (e) {
    toast(e.message, true);
    refreshList();
  }
}

function moveRows(sel, step) {
  const list = [...state.entries], picked = (e) => sel.includes(e);
  const order = list.map((_, i) => i);
  if (step > 0) order.reverse();
  for (const i of order) {  // each picked song swaps with its neighbour, unless that is picked too
    const j = i + step;
    if (picked(list[i]) && list[j] && !picked(list[j])) [list[i], list[j]] = [list[j], list[i]];
  }
  reorder(list);
}

// Inside a playlist, dropping rows on another row puts them before or after it.
function makeOrderTarget(tr, path) {
  const clear = () => tr.classList.remove("drop-before", "drop-after");
  const after = (ev) => { const r = tr.getBoundingClientRect(); return ev.clientY > r.top + r.height / 2; };
  tr.addEventListener("dragover", (ev) => {
    if (!ev.dataTransfer.types.includes("application/x-folio-paths")) return;
    ev.preventDefault();
    clear();
    tr.classList.add(after(ev) ? "drop-after" : "drop-before");
  });
  tr.addEventListener("dragleave", clear);
  tr.addEventListener("drop", (ev) => {
    clear();
    if (!ev.dataTransfer.types.includes("application/x-folio-paths")) return;
    ev.preventDefault();
    if (state.selected.has(path)) return;
    const moved = selectedEntries(), rest = state.entries.filter((e) => !state.selected.has(e.path));
    rest.splice(rest.findIndex((e) => e.path === path) + (after(ev) ? 1 : 0), 0, ...moved);
    reorder(rest);
  });
}

// ------------------------------------------------------------------ favorites

function paintHeart(btn, track) {
  const on = !!track.favorite;
  btn.dataset.track = track.id;
  btn.setAttribute("aria-pressed", String(on));
  btn.title = on ? "Remove from favorites" : "Add to favorites";
  btn.setAttribute("aria-label", btn.title);
}

async function toggleFavorite(track) {
  await guard(async () => {
    const r = await api("/api/favorites", { json: { id: track.id, on: !track.favorite } });
    // the same song can be in the list and, as a copy, in the queue
    for (const e of [...state.entries, ...player.queue]) if (e.track?.id === r.id) e.track.favorite = r.favorite;
    if (state.list === "favorites" && !r.favorite) {
      const body = $("#lib-body"), top = body.scrollTop;
      state.entries = state.entries.filter((e) => e.track.id !== r.id);
      state.selected.forEach((p) => { if (!state.entries.some((e) => e.path === p)) state.selected.delete(p); });
      const keep = [...state.selected];
      renderRows();
      keep.forEach((p) => toggleSelect(p, true));
      body.scrollTop = top;
    } else if (state.list === "favorites") {
      loadList();  // added from the player bar while looking at the list
    }
    $$(`.heart[data-track="${r.id}"]`).forEach((b) => paintHeart(b, r));
    toast(r.favorite ? "Added to favorites" : "Removed from favorites");
  });
}

$("#player-fav").addEventListener("click", () => {
  const t = currentEntry()?.track;
  if (t?.id) toggleFavorite(t);
});

function clearSelection() {
  state.selected.clear();
  $$("#file-rows tr").forEach((tr) => tr.classList.remove("selected"));
}

function unselect() {
  clearSelection();
  updateActions();
}

const selectAll = () => pageInfo().shown.forEach((e) => toggleSelect(e.path, true));

function toggleSelect(path, on) {
  on ? state.selected.add(path) : state.selected.delete(path);
  const tr = $(`#file-rows tr[data-path="${CSS.escape(path)}"]`);
  if (tr) { tr.classList.toggle("selected", on); tr.setAttribute("aria-selected", String(on)); }
  updateActions();
}

function selectedEntries() {
  return state.entries.filter((e) => state.selected.has(e.path));
}

function updateActions() {
  const sel = selectedEntries();
  const selAudio = sel.filter(isAudio).length;
  // "Play all" includes the songs in the folders inside this one
  const atTop = !state.find && !state.list && state.path === "";
  const anyAudio = state.entries.some(isAudio) || (!atTop && !state.find && state.entries.some((e) => e.type === "dir"));
  $("#btn-play span").textContent = selAudio ? `Play ${selAudio}` : state.find ? "Play results" : "Play all";
  $("#btn-enqueue span").textContent = selAudio ? `Queue ${selAudio}` : "Add to queue";
  // New folder and upload go into the current folder, which a results list doesn't have.
  const noFolder = !!state.find || !!state.list;
  $("#btn-mkdir").hidden = $("label[for=upload-input]").hidden = !!state.list;
  $("#shortcuts").hidden = noFolder || state.path !== "";
  // Playlists: what can be done with the list, and with songs in it. Delete would trash the
  // file itself, so inside a playlist there is only Remove from playlist.
  const all_ = state.list === "playlists", one = !!playlistId();
  $("#btn-play").hidden = $("#btn-enqueue").hidden = all_ || !anyAudio || (atTop && !selAudio);
  $("#btn-pl-new").hidden = !all_;
  $("#btn-pl-rename").hidden = $("#btn-pl-delete").hidden = !one;
  $("#btn-mkdir").disabled = noFolder;
  $("#btn-random").hidden = noFolder || state.path !== "";
  $("label[for=upload-input]").classList.toggle("disabled", noFolder);
  $(".selbar").classList.toggle("has-sel", sel.length > 0);
  $("#lib-meta").innerHTML = sel.length ? `<strong>${sel.length} selected</strong>` : (state.metaHtml || "");
}

function makeDropTarget(el, destPath) {
  el.addEventListener("dragover", (ev) => {
    if (!ev.dataTransfer.types.includes("application/x-folio-paths")) return;
    ev.preventDefault();
    ev.stopPropagation();
    el.classList.add("drop-target");
  });
  el.addEventListener("dragleave", () => el.classList.remove("drop-target"));
  el.addEventListener("drop", (ev) => {
    const raw = ev.dataTransfer.getData("application/x-folio-paths");
    el.classList.remove("drop-target");
    if (!raw) return;
    ev.preventDefault();
    ev.stopPropagation();
    const paths = JSON.parse(raw).filter((p) => p !== destPath);
    if (paths.length) moveTo(paths, destPath);
  });
}

async function moveTo(paths, dest) {
  await guard(async () => {
    const r = await api("/api/move", { json: { paths, dest } });
    if (r.moved.length) toast(`Moved ${r.moved.length} item${r.moved.length === 1 ? "" : "s"} to ${folderLabel(dest)}`);
    r.errors.forEach((e) => toast(e, true));
    await refreshList();
  });
}

$("#btn-mkdir").addEventListener("click", async () => {
  const name = await askName("New folder");
  if (!name) return;
  await guard(async () => {
    const r = await api("/api/mkdir", { json: { path: state.path ? `${state.path}/${name}` : name } });
    await refreshList();
    showEntry(r.path);
  });
});

$("#btn-unselect").addEventListener("click", unselect);
$("#btn-selection").addEventListener("click", (ev) => selectionMenu({ button: ev.currentTarget }));

async function renameEntry(e) {
  const name = await askName(`Rename "${e.name}"`, e.name);
  if (!name || name === e.name) return;
  await guard(async () => {
    const r = await api("/api/rename", { json: { path: e.path, name } });
    await refreshList();
    showEntry(r.path);
  });
}

async function deleteEntries(sel) {
  const what = sel.length === 1 ? `"${sel[0].name}"` : `${sel.length} items`;
  if (!(await confirmBox("Move to trash?", `${what} will be moved to the trash. You can restore it from the Trash tab.`, "Move to trash"))) return;
  await guard(async () => {
    const { trashed } = await api("/api/delete", { json: { paths: sel.map((e) => e.path) } });
    toast(`Moved ${what} to trash`, false, { label: "Undo", run: async () => {
      await api("/api/trash/restore", { json: { paths: trashed } });
      toast(`Restored ${what}`);
      if ($("#view-trash").classList.contains("active")) loadTrash(); else await refreshList();
    } });
    await refreshList();
  });
}

// Move dialog
async function moveEntries(sel) {
  await loadFolders();
  const blocked = sel.filter((e) => e.type === "dir").map((e) => e.path);
  const choices = state.folders.filter((f) => !blocked.some((b) => f === b || f.startsWith(b + "/")) && f !== state.path);
  let chosen = null;
  const list = $("#dlg-move-list");
  const filter = $("#dlg-move-filter");
  const okBtn = $("#dlg-move-ok");
  const draw = () => {
    const q = filter.value.toLowerCase();
    list.innerHTML = "";
    for (const f of choices.filter((x) => folderLabel(x).toLowerCase().includes(q))) {
      const li = document.createElement("li");
      li.textContent = folderLabel(f);
      if (f === chosen) li.classList.add("chosen");
      li.addEventListener("click", () => { chosen = f; okBtn.disabled = false; draw(); });
      li.addEventListener("dblclick", () => { chosen = f; $("#dlg-move").close("ok"); });
      list.append(li);
    }
  };
  filter.value = "";
  filter.oninput = draw;
  okBtn.disabled = true;
  draw();
  if (await openDialog($("#dlg-move")) && chosen !== null) moveTo(sel.map((e) => e.path), chosen);
}

// Tag editor
async function editTags(e) {
  const form = $("#dlg-tags form");
  await guard(async () => {
    const tags = await api(`/api/tags?path=${enc(e.path)}`);
    $("#dlg-tags-file").textContent = e.path;
    for (const [k, v] of Object.entries(tags)) if (form.elements[k]) form.elements[k].value = v;
    if (!(await openDialog($("#dlg-tags")))) return;
    const body = { path: e.path };
    for (const k of Object.keys(tags)) body[k] = form.elements[k].value;
    await api("/api/tags", { json: body });
    toast("Tags saved");
    setTimeout(refreshList, 2500);
  });
}

// Upload: button and drag-and-drop from the desktop
$("#upload-input").addEventListener("change", (e) => { uploadFiles([...e.target.files]); e.target.value = ""; });
const zone = $("#drop-zone");
zone.addEventListener("dragover", (e) => {
  if (!e.dataTransfer.types.includes("Files")) return;
  e.preventDefault();
  zone.classList.add("dragging-files");
});
zone.addEventListener("dragleave", (e) => { if (!zone.contains(e.relatedTarget)) zone.classList.remove("dragging-files"); });
zone.addEventListener("drop", (e) => {
  zone.classList.remove("dragging-files");
  if (!e.dataTransfer.files.length) return;
  e.preventDefault();
  uploadFiles([...e.dataTransfer.files]);
});

async function uploadFiles(files) {
  if (state.find || state.list) { toast("Open a folder first, then upload into it"); return; }
  if (!files.length) return;
  const fd = new FormData();
  fd.append("path", state.path);
  files.forEach((f) => fd.append("files", f));
  toast(`Uploading ${files.length} file${files.length === 1 ? "" : "s"}…`);
  await guard(async () => {
    const r = await api("/api/upload", { method: "POST", body: fd });
    toast(`Uploaded ${r.saved.length}` + (r.skipped.length ? `, skipped ${r.skipped.length} (not audio/image)` : ""));
    await refreshList();
  });
}

// ------------------------------------------------------------------ player & queue

// random: playing random songs from the whole library; more are added as the queue runs out
const player = { queue: [], order: [], pos: -1, shuffle: false, random: false };
const audioEl = $("#audio");

const isAudio = (e) => e.type === "file" && e.audio;
const currentEntry = () => player.queue[player.order[player.pos]];

function shuffled(arr) {
  const a = [...arr];
  for (let i = a.length - 1; i > 0; i--) {
    const j = Math.floor(Math.random() * (i + 1));
    [a[i], a[j]] = [a[j], a[i]];
  }
  return a;
}

// Play order: queue indexes in order, or shuffled with the given song first.
function buildOrder(startIdx) {
  const idx = player.queue.map((_, i) => i);
  if (player.shuffle) {
    const rest = shuffled(idx.filter((i) => i !== startIdx));
    player.order = [startIdx, ...rest];
  } else {
    player.order = idx;
  }
  player.pos = player.order.indexOf(startIdx);
}

function playList(entries, startEntry = null) {
  const songs = entries.filter(isAudio);
  if (!songs.length) return;
  player.random = false;
  player.queue = songs.map((e) => ({ ...e }));
  const startIdx = startEntry ? Math.max(0, songs.findIndex((e) => e.path === startEntry.path)) : 0;
  buildOrder(player.shuffle && !startEntry ? Math.floor(Math.random() * songs.length) : startIdx);
  playCurrent();
}

function enqueue(entries) {
  const songs = entries.filter(isAudio);
  if (!songs.length) return;
  if (player.pos < 0) return playList(songs);
  for (const e of songs) {
    player.queue.push({ ...e });
    player.order.push(player.queue.length - 1);
  }
  toast(`Added ${songs.length} song${songs.length === 1 ? "" : "s"} to the queue`);
  renderQueue();
}

// Everything in a folder, with the folders inside it.
const playFolder = (path, queue = false) => guard(async () => {
  const { entries } = await api(`/api/songs?path=${enc(path)}`);
  if (!entries.length) { toast("No songs in this folder"); return; }
  queue ? enqueue(entries) : playList(entries);
});

function playNext(e) {
  if (player.pos < 0) return playList([e]);
  player.queue.push({ ...e });
  player.order.splice(player.pos + 1, 0, player.queue.length - 1);
  toast("Plays next");
  renderQueue();
}

async function playRandom() {
  const { entries } = await api("/api/random");
  if (!entries.length) { toast("No songs in the library yet"); return; }
  playList(entries);
  player.random = true;
  addRandom();
}

let addingRandom = false;

async function addRandom() {
  if (!player.random || addingRandom || player.order.length - player.pos > 10) return;
  addingRandom = true;
  const queue = player.queue;
  await guard(async () => {
    const { entries } = await api("/api/random");
    if (!player.random || player.queue !== queue) return;  // something else was started meanwhile
    const had = new Set(queue.map((e) => e.path));
    const fresh = entries.filter((e) => !had.has(e.path));
    for (const e of fresh.length ? fresh : entries) {  // a small library starts over
      queue.push(e);
      player.order.push(queue.length - 1);
    }
    renderQueue();
  });
  addingRandom = false;
}

function playCurrent() {
  const entry = currentEntry();
  if (!entry) return;
  player.counted = false;
  audioEl.src = `/api/raw?path=${enc(entry.path)}`;
  audioEl.play().catch(() => {});
  $("#player").hidden = false;
  document.body.classList.add("has-player");
  const t = entry.track || {};
  const title = t.title || entry.name;
  const artist = t.artist || "";
  $("#player-title").textContent = title;
  $("#player-sub").textContent = [artist, t.album, t.year].filter(Boolean).join(" · ");
  $("#player-fav").hidden = !t.id;
  if (t.id) paintHeart($("#player-fav"), t);
  const art = $("#player-art");
  const cover = t.has_art ? coverUrl(entry.path, 160) : "";
  art.src = cover;
  art.classList.toggle("none", !cover);
  if ("mediaSession" in navigator) {
    navigator.mediaSession.metadata = new MediaMetadata({
      title, artist, album: t.album || "",
      artwork: cover ? [{ src: new URL(coverUrl(entry.path, 512), location.origin).href, sizes: "512x512", type: "image/jpeg" }] : [],
    });
  }
  renderQueue();
  markPlayingRow();
  addRandom();
}

function step(delta) {
  const next = player.pos + delta;
  if (next < 0 || next >= player.order.length) {
    if (delta > 0) { audioEl.pause(); toast("End of queue"); }
    return;
  }
  player.pos = next;
  playCurrent();
}

function previous() {
  if (audioEl.currentTime > 3) audioEl.currentTime = 0;  // like most players: restart, then go back
  else step(-1);
}

function stopPlayer() {
  audioEl.pause();
  audioEl.removeAttribute("src");
  audioEl.load();
  player.queue = []; player.order = []; player.pos = -1; player.random = false;
  $("#player").hidden = true;
  document.body.classList.remove("has-player");
  $("#queue-panel").classList.remove("open");
  renderQueue();
  markPlayingRow();
}

function removeFromQueue(pos) {
  const wasCurrent = pos === player.pos;
  player.order.splice(pos, 1);
  if (!player.order.length) return stopPlayer();
  if (pos < player.pos) player.pos -= 1;
  if (wasCurrent) {
    player.pos = Math.min(pos, player.order.length - 1);
    playCurrent();
  } else {
    renderQueue();
  }
}

function renderQueue() {
  const n = player.order.length;
  $("#queue-count").textContent = n ? `${player.pos + 1} / ${n}` : "";
  $("#player-prev").disabled = player.pos <= 0 && audioEl.currentTime <= 3;
  $("#player-next").disabled = player.pos >= n - 1;
  $("#queue-empty").hidden = n > 0;
  $("#queue-clear").disabled = !n;
  const list = $("#queue-list");
  list.hidden = !n;
  list.innerHTML = "";
  const frag = document.createDocumentFragment();
  player.order.forEach((qi, pos) => {
    const e = player.queue[qi];
    const t = e.track || {};
    const li = document.createElement("li");
    li.className = pos === player.pos ? "current" : "";
    li.innerHTML = `
      <span class="q-mark">${pos === player.pos ? icon("play") : pos + 1}</span>
      ${t.has_art ? `<img class="thumb" loading="lazy" src="${coverUrl(e.path, 96)}" alt="">` : `<span class="thumb">${icon("note")}</span>`}
      <span class="q-text"><span class="q-title">${esc(t.title || e.name)}</span><span class="q-sub">${esc([t.artist, t.album].filter(Boolean).join(" – "))}</span></span>
      <span class="q-dur">${fmtDuration(t.duration)}</span>
      <button class="ghost q-remove" title="Remove from the queue" aria-label="Remove from the queue">${icon("x")}</button>`;
    li.addEventListener("click", (ev) => {
      if (ev.target.closest(".q-remove")) { removeFromQueue(pos); return; }
      player.pos = pos;
      playCurrent();
    });
    frag.append(li);
  });
  list.append(frag);
  const cur = list.querySelector(".current");
  if (cur) list.scrollTop = Math.max(0, cur.offsetTop - list.clientHeight / 3);
}

function markPlayingRow() {
  const playing = player.pos >= 0 ? currentEntry()?.path : null;
  $$("#file-rows tr").forEach((tr) => tr.classList.toggle("playing", tr.dataset.path === playing));
}

// --- player bar controls
const seekEl = $("#p-seek"), volEl = $("#p-vol"), toggleBtn = $("#player-toggle");
let seeking = false;

function paintRange(el) {  // filled part of a slider, in the accent colour
  el.style.setProperty("--p", `${(100 * (el.value - el.min)) / (el.max - el.min)}%`);
}
function syncPlayButton() {
  const playing = !audioEl.paused;
  $("use", toggleBtn).setAttribute("href", playing ? "#i-pause" : "#i-play");
  toggleBtn.setAttribute("aria-label", playing ? "Pause" : "Play");
}
audioEl.addEventListener("play", syncPlayButton);
audioEl.addEventListener("pause", syncPlayButton);
audioEl.addEventListener("ended", () => step(1));
audioEl.addEventListener("error", () => {
  if (player.pos < 0 || !audioEl.getAttribute("src")) return;
  toast(`Can't play "${currentEntry()?.name}", skipping`, true);
  setTimeout(() => step(1), 800);
});
audioEl.addEventListener("durationchange", () => {
  $("#p-dur").textContent = fmtDuration(audioEl.duration) || "0:00";
});
audioEl.addEventListener("timeupdate", () => {
  $("#player-prev").disabled = player.pos <= 0 && audioEl.currentTime <= 3;
  // half the song, or four minutes of a long one, counts as a play (as phone apps do)
  if (!player.counted && audioEl.duration && audioEl.currentTime >= Math.min(audioEl.duration / 2, 240)) {
    player.counted = true;
    const id = currentEntry()?.track?.id;
    if (id) api("/api/played", { json: { id } }).catch(() => {});
  }
  if (seeking) return;
  $("#p-cur").textContent = fmtDuration(audioEl.currentTime) || "0:00";
  seekEl.value = audioEl.duration ? (1000 * audioEl.currentTime) / audioEl.duration : 0;
  paintRange(seekEl);
});
seekEl.addEventListener("input", () => {
  seeking = true;
  paintRange(seekEl);
  if (audioEl.duration) $("#p-cur").textContent = fmtDuration((seekEl.value / 1000) * audioEl.duration) || "0:00";
});
seekEl.addEventListener("change", () => {
  if (audioEl.duration) audioEl.currentTime = (seekEl.value / 1000) * audioEl.duration;
  seeking = false;
});
volEl.value = localStorage.getItem("folio.volume") ?? 1;
audioEl.volume = Number(volEl.value);
paintRange(volEl);
volEl.addEventListener("input", () => {
  audioEl.volume = Number(volEl.value);
  localStorage.setItem("folio.volume", volEl.value);
  paintRange(volEl);
});
toggleBtn.addEventListener("click", () => {
  if (player.pos < 0) return;
  audioEl.paused ? audioEl.play().catch(() => {}) : audioEl.pause();
});
document.addEventListener("keydown", (e) => {  // "/": search; Escape: drop the selection
  if (e.target.closest("input, textarea, select, dialog, .menu") || e.metaKey || e.ctrlKey || e.altKey) return;
  if (e.key === "/") {
    e.preventDefault();
    const box = document.body.dataset.view === "download" ? $("#search-q") : $("#lib-find");
    if (box.offsetParent) { box.focus(); box.select(); }
  } else if (e.key === "Escape" && state.selected.size) unselect();
});
document.addEventListener("keydown", (e) => {  // space: play / pause, unless typing
  if (e.key !== " " || player.pos < 0 || e.target.closest("input, textarea, select, button, dialog")) return;
  e.preventDefault();
  toggleBtn.click();
});
$("#player-next").addEventListener("click", () => step(1));
$("#player-prev").addEventListener("click", previous);
$("#player-shuffle").addEventListener("click", () => {
  player.shuffle = !player.shuffle;
  $("#player-shuffle").setAttribute("aria-pressed", String(player.shuffle));
  if (player.pos >= 0) buildOrder(player.order[player.pos]);  // keep the current song playing
  renderQueue();
});
// The queue is docked beside the Library on wide screens; elsewhere it slides up on demand.
$("#player-queue").addEventListener("click", () => $("#queue-panel").classList.toggle("open"));
$("#queue-hide").addEventListener("click", () => $("#queue-panel").classList.remove("open"));
$("#queue-clear").addEventListener("click", stopPlayer);
$("#player-close").addEventListener("click", stopPlayer);

if ("mediaSession" in navigator) {  // lock screen, headphones and keyboard media keys
  navigator.mediaSession.setActionHandler("nexttrack", () => step(1));
  navigator.mediaSession.setActionHandler("previoustrack", previous);
}

$("#btn-play").addEventListener("click", () => {
  const sel = selectedEntries().filter(isAudio);
  if (!sel.length && inFolderWithFolders()) return playFolder(state.path);
  playList(sel.length ? sel : state.entries);
});
const inFolderWithFolders = () => !state.find && !state.list && state.entries.some((e) => e.type === "dir");
$("#btn-random").addEventListener("click", () => guard(playRandom));
$("#btn-enqueue").addEventListener("click", () => {
  const sel = selectedEntries().filter(isAudio);
  if (!sel.length && inFolderWithFolders()) return playFolder(state.path, true);
  enqueue(sel.length ? sel : state.entries);
});

// ------------------------------------------------------------------ downloads

// Type-to-search folder picker on top of a (hidden) <select>, which keeps the value.
// Matches any part of the path, every word; Enter or click picks; typing a path that
// doesn't exist offers it as a new folder (downloads create it).
function folderPicker(select) {
  const box = document.createElement("div");
  box.className = "fpick";
  box.innerHTML = `<input type="search" class="fpick-input" autocomplete="off" spellcheck="false"
      placeholder="Search folders…" aria-label="Folder" role="combobox" aria-expanded="false">
    <ul class="fpick-list" role="listbox" hidden></ul>`;
  select.after(box);
  const input = $("input", box), list = $("ul", box);
  let items = [], active = 0;

  const label = () => folderLabel(select.value);
  const show = () => { input.value = label(); };
  const close = () => { list.hidden = true; input.setAttribute("aria-expanded", "false"); };
  const options = () => [...select.options].map((o) => o.value);

  function pick(value) {
    if (![...select.options].some((o) => o.value === value)) {
      select.append(new Option(`${folderLabel(value)} (new)`, value));
    }
    select.value = value;
    select.dispatchEvent(new Event("change"));
    show();
    close();
  }

  function draw() {
    const q = input.value.trim().toLowerCase();
    const words = q.split(/\s+/).filter(Boolean);
    const all = options();
    items = all.filter((f) => words.every((w) => folderLabel(f).toLowerCase().includes(w)));
    // folders whose own name matches come first
    const own = (f) => (f.split("/").pop() || "").toLowerCase();
    items.sort((a, b) => (words.length && own(b).includes(words[words.length - 1])) - (words.length && own(a).includes(words[words.length - 1]))
      || a.localeCompare(b));
    const typed = input.value.trim().replace(/^\/+|\/+$/g, "").replace(/\/{2,}/g, "/");
    const isNew = typed && !all.some((f) => f.toLowerCase() === typed.toLowerCase())
      && !typed.split("/").some((part) => part.startsWith(".") || part === "..");
    list.innerHTML = "";
    items.slice(0, 200).forEach((f, i) => {
      const li = document.createElement("li");
      li.role = "option";
      const lbl = folderLabel(f), cut = lbl.lastIndexOf("/");
      li.innerHTML = cut > 0 ? `<span class="muted">${esc(lbl.slice(0, cut + 1))}</span>${esc(lbl.slice(cut + 1))}` : esc(lbl);
      if (f === select.value) li.classList.add("current");
      li.addEventListener("mousedown", (e) => { e.preventDefault(); pick(f); });
      list.append(li);
    });
    if (items.length > 200) list.insertAdjacentHTML("beforeend", `<li class="note">${items.length - 200} more, type to narrow down</li>`);
    if (isNew) {
      const li = document.createElement("li");
      li.className = "new";
      li.innerHTML = `+ New folder: <strong>${esc(typed)}</strong>`;
      li.addEventListener("mousedown", (e) => { e.preventDefault(); pick(typed); });
      list.append(li);
      items.push(typed);
    }
    if (!list.children.length) list.innerHTML = `<li class="note">No folder matches</li>`;
    active = 0;
    mark();
    list.hidden = false;
    input.setAttribute("aria-expanded", "true");
  }
  function mark() {
    const lis = [...list.querySelectorAll("li:not(.note)")];
    lis.forEach((li, i) => li.classList.toggle("active", i === active));
    lis[active]?.scrollIntoView({ block: "nearest" });
  }

  input.addEventListener("focus", () => { input.select(); input.value = ""; draw(); });
  input.addEventListener("input", draw);
  input.addEventListener("blur", () => { show(); close(); });
  input.addEventListener("keydown", (e) => {
    const n = list.querySelectorAll("li:not(.note)").length;
    if (e.key === "ArrowDown") { e.preventDefault(); if (list.hidden) draw(); else { active = Math.min(active + 1, n - 1); mark(); } }
    else if (e.key === "ArrowUp") { e.preventDefault(); active = Math.max(active - 1, 0); mark(); }
    else if (e.key === "Enter") {
      e.preventDefault();  // don't submit the dialog: pick the highlighted folder
      const li = list.querySelectorAll("li:not(.note)")[active];
      if (!list.hidden && li) li.dispatchEvent(new MouseEvent("mousedown"));
    } else if (e.key === "Escape" && !list.hidden) { e.preventDefault(); e.stopPropagation(); show(); close(); input.blur(); }
  });
  select.addEventListener("change", show);
  return { refresh: show };
}

const savePicker = folderPicker($("#save-folder"));
const dlPicker = folderPicker($("#dlg-dl-folder"));

async function loadFolders() {
  await guard(async () => {
    const [{ folders }, status] = await Promise.all([api("/api/folders"), api("/api/status")]);
    state.folders = folders;
    const sel = $("#save-folder");
    const current = sel.value || localStorage.getItem("folio.saveFolder") || status.download_dir;
    const opts = new Set([...folders, status.download_dir, current]);  // current may be a new folder you typed
    sel.innerHTML = [...opts].sort((a, b) => a.localeCompare(b)).map((f) =>
      `<option value="${esc(f)}">${esc(folderLabel(f))}${!folders.includes(f) ? " (new)" : ""}</option>`).join("");
    sel.value = opts.has(current) ? current : status.download_dir;
  });
  savePicker.refresh();
}
$("#save-folder").addEventListener("change", (e) => localStorage.setItem("folio.saveFolder", e.target.value));

$("#search-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const q = $("#search-q").value.trim();
  if (!q) return;
  const box = $("#results");
  box.innerHTML = `<div class="empty">Searching…</div>`;
  $("#btn-download-all").hidden = true;
  await guard(async () => {
    const { results, source } = await api(`/api/search?q=${enc(q)}&source=${$("#search-source").value}`);
    state.results = results;
    state.source = source;  // the pasted link, if any: a playlist gets linked to the folder
    renderResults();
  });
  if (!state.results.length) box.innerHTML = `<div class="empty">No results.</div>`;
});

function renderResults() {
  const box = $("#results");
  box.innerHTML = "";
  $("#btn-download-all").hidden = state.results.length < 2;
  const note = $("#spotify-note"), spotify = /open\.spotify\.com/.test(state.source || "") && state.results.length;
  note.hidden = !spotify;
  note.textContent = "Spotify songs are downloaded from YouTube Music."
    + (state.results.length >= 100 ? " Spotify shows only the first 100 songs of a list." : "");
  for (const r of state.results) {
    const el = document.createElement("div");
    el.className = "result";
    el.innerHTML = `
      ${r.thumbnail ? `<img loading="lazy" src="${esc(r.thumbnail)}" alt="">` : `<span class="no-img">${icon("note")}</span>`}
      <div class="meta">
        <div class="title">${esc(r.title)}</div>
        <div class="sub">${esc([r.channel, fmtDuration(r.duration)].filter(Boolean).join(" · "))}</div>
        ${r.in_library ? `<a class="in-lib" href="${esc(folderUrl(r.in_library.split("/").slice(0, -1).join("/")))}"
            title="Looks like you have it: ${esc(r.in_library)}">✓ In library · ${esc(r.in_library.includes("/") ? r.in_library.split("/").slice(0, -1).join("/") : "Music")}</a>` : ""}
      </div>
      <div class="btns">
        <a class="button ghost small" href="${esc(r.url)}" target="_blank" rel="noopener" title="Open the original page">↗</a>
        <button class="ghost small edit" title="Choose title, artist and folder">Edit…</button>
        <button class="primary small get">Download</button>
      </div>`;
    el.dataset.url = r.url;
    $(".get", el).addEventListener("click", () => startDownload({ url: r.url, label: r.title }));
    $(".edit", el).addEventListener("click", () => editDownload(r));
    $(".in-lib", el)?.addEventListener("click", (ev) => {
      ev.preventDefault();
      state.path = r.in_library.split("/").slice(0, -1).join("/");
      showView("library");
    });
    box.append(el);
  }
}

$("#btn-download-all").addEventListener("click", async () => {
  if (!(await confirmBox("Download all?", `Queue ${state.results.length} songs into ${folderLabel($("#save-folder").value)}?`, "Download all"))) return;
  const songs = state.results, source = state.source, folder = $("#save-folder").value;
  let linked = false;
  for (const r of songs) linked = (await startDownload({ url: r.url, label: r.title, folder, source }, true)) || linked;
  toast(`Queued ${songs.length} downloads${linked ? " · folder linked" : ""}`);
});

async function startDownload(body, quiet = false) {
  body.folder = body.folder ?? $("#save-folder").value;
  let linked = false;
  await guard(async () => {
    ({ linked } = await api("/api/downloads", { json: { source: state.source, ...body } }));
    const btn = $(`.result[data-url="${CSS.escape(body.url)}"] .get`);
    if (btn) { btn.textContent = "Added"; btn.classList.remove("primary"); }  // still works, for another folder
    if (!quiet) toast(`Queued: ${body.title || body.label}${linked ? " · folder linked" : ""}`);
    pollJobs();
  });
  return linked;
}

async function editDownload(r) {
  const form = $("#dlg-dl form");
  form.elements.title.value = r.guess_title || r.title;
  form.elements.artist.value = r.guess_artist || "";
  form.elements.album.value = "";
  const sel = $("#dlg-dl-folder");
  sel.innerHTML = $("#save-folder").innerHTML;
  sel.value = $("#save-folder").value;
  dlPicker.refresh();
  if (!(await openDialog($("#dlg-dl")))) return;
  startDownload({
    url: r.url,
    title: form.elements.title.value.trim() || null,
    artist: form.elements.artist.value.trim() || null,
    album: form.elements.album.value.trim() || null,
    folder: sel.value,
    label: form.elements.title.value.trim() || r.title,
  });
}

async function pollJobs() {
  clearTimeout(state.jobsTimer);
  let active = false;
  try {
    const { jobs } = await api("/api/downloads");
    renderJobs(jobs);
    active = jobs.some((j) => ["queued", "downloading", "converting"].includes(j.status));
    const done = jobs.filter((j) => j.status === "done").length;
    if (done > state.lastJobsDone) refreshStatus();
    state.lastJobsDone = done;
  } catch {}
  if (active) state.jobsTimer = setTimeout(pollJobs, 1000);
}

function renderJobs(jobs) {
  const ul = $("#jobs");
  const active = jobs.filter((j) => ["queued", "downloading", "converting"].includes(j.status)).length;
  const failed = jobs.filter((j) => j.status === "error").length;
  $("#dl-badge").hidden = !active;
  $("#dl-badge").textContent = active;
  $("#jobs-count").textContent = [active && `${active} left`, failed && `${failed} failed`].filter(Boolean).join(" · ");
  $("#btn-clear-jobs").hidden = jobs.length === active;
  $("#btn-stop-jobs").hidden = !jobs.some((j) => j.status === "queued" || (j.status === "downloading" && !j.stop));
  if (!jobs.length) { ul.innerHTML = `<li class="empty">Songs you download show up here.</li>`; return; }
  ul.innerHTML = "";
  const words = { queued: "Waiting", downloading: "Downloading", converting: "Converting to MP3", done: "Saved",
    skipped: "Skipped", stopped: "Stopped", error: "Failed" };
  for (const j of jobs) {
    const li = document.createElement("li");
    li.className = `job ${j.status}`;
    const where = j.status === "done" ? j.result : folderLabel(j.folder);
    const skipped = j.status === "skipped"
      ? `<div class="skip">${esc(j.result)}<button class="ghost small again">Download anyway</button></div>` : "";
    li.innerHTML = `
      <div class="label" title="${esc(j.label)}">${esc(j.label)}</div>
      <div class="state"><span>${j.status !== "downloading" ? words[j.status] : j.stop ? "Stopping…" : `Downloading ${Math.round(j.progress)}%`}</span>
        <span class="muted" title="${esc(where)}">${esc(where.length > 34 ? "…" + where.slice(-33) : where)}</span></div>
      ${["downloading", "converting"].includes(j.status) ? `<div class="progress"><div style="width:${j.status === "converting" ? 100 : j.progress}%"></div></div>` : ""}
      ${skipped}
      ${j.error ? `<div class="err">${esc(j.error)}</div>` : ""}
      ${j.error || j.status === "stopped" ? `<button class="small retry" style="margin-top:6px">Retry</button>` : ""}`;
    $(".again", li)?.addEventListener("click", () => guard(async () => { await api(`/api/downloads/${j.id}/retry`, { method: "POST" }); pollJobs(); }));
    $(".retry", li)?.addEventListener("click", () => guard(async () => { await api(`/api/downloads/${j.id}/retry`, { method: "POST" }); pollJobs(); }));
    ul.append(li);
  }
}

$("#btn-check-links").addEventListener("click", async () => {
  const btn = $("#btn-check-links");
  checkingLinks(true);
  await guard(async () => {
    const { links } = await api("/api/links");
    if (!links.length) { toast("No folder is linked yet. Open a folder in the Library and choose Link playlist."); return; }
    const groups = [];
    let failed = 0;
    for (const [i, l] of links.entries()) {
      btn.textContent = `Checking ${i + 1}/${links.length}…`;
      try {
        const { songs } = await checkLink(l.folder);
        if (songs.length) groups.push({ folder: l.folder, songs });
      } catch (e) { failed++; toast(`${folderLabel(l.folder)}: ${e.message}`, true); }
    }
    btn.textContent = "Check linked folders";
    if (groups.length) await chooseNew(groups);
    else toast(`Checked ${plural(links.length, "linked folder")}: no new songs${failed ? `, ${failed} failed` : ""}`);
  });
  checkingLinks(false);
  btn.textContent = "Check linked folders";
});

$("#btn-stop-jobs").addEventListener("click", async () => {
  if (!(await confirmBox("Stop all downloads?", "Songs already saved stay. A song being converted is still finished. You can retry any stopped download.", "Stop downloads"))) return;
  await guard(async () => {
    const { stopped } = await api("/api/downloads/stop", { method: "POST" });
    toast(stopped ? `${plural(stopped, "download")} stopped` : "Nothing to stop");
    pollJobs();
  });
});

$("#btn-clear-jobs").addEventListener("click", () => guard(async () => { await api("/api/downloads/clear", { method: "POST" }); pollJobs(); }));

// ------------------------------------------------------------------ trash

async function loadTrash() {
  await guard(async () => {
    const { items } = await api("/api/trash");
    state.trashSelected.clear();
    const ul = $("#trash-list");
    ul.innerHTML = items.length ? "" : `<li class="empty">Trash is empty.</li>`;
    for (const it of items) {
      const li = document.createElement("li");
      const d = it.deleted.replace(/^(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2}).*/, "$1-$2-$3 $4:$5");
      li.innerHTML = `<input type="checkbox"><span>${it.type === "dir" ? "📁" : "♪"}</span><span>${esc(it.original)}</span><span class="when">deleted ${esc(d)}</span>`;
      $("input", li).addEventListener("change", (e) => {
        e.target.checked ? state.trashSelected.add(it.id) : state.trashSelected.delete(it.id);
        $("#btn-restore").disabled = state.trashSelected.size === 0;
      });
      ul.append(li);
    }
    $("#btn-restore").disabled = true;
    $("#btn-empty-trash").disabled = items.length === 0;
  });
}

$("#btn-restore").addEventListener("click", () => guard(async () => {
  const r = await api("/api/trash/restore", { json: { paths: [...state.trashSelected] } });
  toast(`Restored ${r.restored.length} item${r.restored.length === 1 ? "" : "s"}`);
  loadTrash();
}));

$("#btn-empty-trash").addEventListener("click", async () => {
  if (!(await confirmBox("Empty trash?", "Everything in the trash will be permanently deleted. This cannot be undone.", "Delete forever"))) return;
  await guard(async () => { await api("/api/trash/empty", { method: "POST" }); toast("Trash emptied"); loadTrash(); });
});

// ------------------------------------------------------------------ start

function start() {
  goToUrl();
  renderQueue();
  refreshStatus();
  setInterval(refreshStatus, 15000);
  pollJobs();
}
start();
