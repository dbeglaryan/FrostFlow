// The list of downloads. Python owns every state: a card only says what Python has said.

const downloads = new Map(); // id -> what is known about it, and its card
let restoring = false;       // the list is being filled after a start or a reload
let filter = "all";
let search = "";

const CONVERT_TO = { video: ["mp4", "mkv", "webm", "mp3", "m4a", "wav"], audio: ["mp3", "m4a", "wav"] };
const VIDEO = /\.(mp4|mkv|avi|mov|wmv|flv|webm|m4v)$/i;
const AUDIO = /\.(mp3|m4a|wav|flac|ogg|aac|wma|opus)$/i;
const PICTURE = /\.(jpe?g|png|webp|bmp|tiff?)$/i;

// ── Cards ──

function makeCard(id) {
    const d = { id, name: "", link: "", size: 0, done: 0, percent: 0, speed: 0, eta: 0, phase: "", status: "queued", canPause: true };
    d.nameEl = h("h3", { class: "fr-cut" });
    d.factsEl = h("p", { class: "fr-small fr-quiet" });
    d.speedEl = h("span", { class: "fr-num fr-medium" });
    d.timeEl = h("span", { class: "fr-num fr-quiet" });
    d.mainButton = iconButton("pause", "Pause", () => mainAction(d));
    d.cancelButton = iconButton("x", "Cancel", () => cancelDownload(id));
    d.menuButton = iconButton("ellipsis", "More", (e) => openJobMenu(d, e.currentTarget));
    d.menuButton.setAttribute("aria-haspopup", "menu");
    d.fill = h("i");
    d.bar = h("div", { class: "fr-progress", role: "progressbar", "aria-valuemin": "0", "aria-valuemax": "100" }, d.fill);
    d.nameLine = h("div", { class: "fr-line" }, d.nameEl);
    d.help = h("div", { class: "fr-line fr-wrap flow-job-help", hidden: true },
        h("button", { type: "button", class: "fr-button fr-button-small", onclick: () => findFiles(d.link) }, "Find files on this page"),
        h("button", { type: "button", class: "fr-button fr-button-small", onclick: () => eel.resume_download(id, true) }, "Save the page anyway"));
    d.card = h("article", { class: "fr-job", id: `dl-${id}`, tabindex: "-1" },
        h("div", {}, d.nameLine, d.factsEl, d.help), d.speedEl, d.timeEl,
        h("div", { class: "fr-job-acts" }, d.mainButton, d.cancelButton, d.menuButton));
    d.card.addEventListener("contextmenu", (e) => {
        e.preventDefault();
        openJobMenu(d, e.target.closest("button") || d.card, e.clientX || e.clientY ? e : null);
    });
    d.card.addEventListener("keydown", (e) => {
        if (e.key === "Delete" && ["running", "queued", "paused"].includes(d.status)) cancelDownload(id);
    });
    downloads.set(id, d);
    return d;
}

function setButton(button, name, label) {
    if (button.getAttribute("aria-label") === label) return;
    button.setAttribute("aria-label", label);
    button.querySelector("use").setAttribute("href", `#i-${name}`);
    button.querySelector(".fr-tip").textContent = label;
}

const STATE_ICONS = { completed: ["check", "fr-ok", ", done"], error: ["circle-alert", "fr-danger", ", problem"] };

function setText(el, text) { if (el.textContent !== text) el.textContent = text; }

/** The words and buttons of a card. Runs after every change of state, and with each progress message. */
function draw(d) {
    const running = d.status === "running";
    const place = siteOf(d.link);
    const amount = d.size > 0 ? sizeOf(d.done, d.size) : d.done > 0 ? `${sizeText(d.done)} so far` : "";
    let facts;
    if (d.stopping) facts = d.stopping;
    else if (running) facts = [place, d.phase || amount, d.size > 0 && !d.phase ? `${Math.floor(d.percent)}%` : ""].filter(Boolean).join(", ");
    else if (d.status === "queued") facts = [place, "waiting for its turn"].filter(Boolean).join(", ");
    else if (d.status === "paused") facts = amount ? `Paused at ${amount}` : "Paused";
    else if (d.status === "error") facts = `Problem: ${d.error}`;
    else if (d.status === "cancelled") facts = "Cancelled. The unfinished file was deleted.";
    else facts = d.note || "";
    setText(d.nameEl, d.name);
    d.nameEl.title = d.name;
    setText(d.factsEl, facts);
    d.factsEl.hidden = !facts;
    setText(d.speedEl, running && d.speed > 0 ? `${sizeText(d.speed)}/s` : d.status === "completed" && d.size > 0 ? sizeText(d.size) : "");
    setText(d.timeEl, running ? timeLeft(d.eta) : d.status === "completed" ? clock(d.endedAt) : "");

    // A bar only when the whole size is known
    const bar = d.size > 0 && ["running", "paused"].includes(d.status);
    if (bar) {
        d.fill.style.setProperty("--value", `${d.percent}%`);
        d.bar.dataset.state = d.status === "paused" ? "paused" : "";
        d.bar.setAttribute("aria-valuenow", Math.floor(d.percent));
        d.bar.setAttribute("aria-label", `Progress of ${d.name}`);
        if (!d.bar.isConnected) d.card.append(d.bar);
    } else if (d.bar.isConnected) d.bar.remove();
}

/** Everything that changes only with the state: the panel, the icon, the buttons. */
function setState(d, status, more = {}) {
    Object.assign(d, { stopping: "", ...more, status });
    d.card.dataset.status = status;
    d.card.classList.toggle("flow-job-problem", status === "error");
    d.help.hidden = !(status === "error" && d.errorKind === "web_page");
    d.nameLine.querySelectorAll(".fr-icon, .fr-hidden-text").forEach((el) => el.remove());
    if (STATE_ICONS[status]) {
        const [name, colour, words] = STATE_ICONS[status];
        d.nameLine.prepend(icon(name, true, colour));
        d.nameLine.append(h("span", { class: "fr-hidden-text" }, words));
    }
    d.speedEl.className = `fr-num ${status === "completed" ? "fr-note fr-quiet" : "fr-medium"}`;
    d.timeEl.className = `fr-num fr-quiet${status === "completed" ? " fr-note" : ""}`;

    const live = status === "running" || status === "queued";
    if (live) setButton(d.mainButton, "pause", "Pause");
    else if (status === "paused") setButton(d.mainButton, "play", "Continue");
    else if (status === "completed") setButton(d.mainButton, "folder-open", "Show in folder");
    else setButton(d.mainButton, "rotate-cw", "Try again");
    d.mainButton.hidden = live && !d.canPause;
    d.cancelButton.hidden = !live && status !== "paused";
    d.menuButton.hidden = live || status === "paused";
    d.mainButton.disabled = d.cancelButton.disabled = false;
    draw(d);

    // Running work stands in the clear panel, the rest under it. A moved card keeps the focus.
    const home = $(live ? "running" : "ended");
    if (d.card.parentElement !== home) {
        const focused = d.card.contains(document.activeElement) ? document.activeElement : null;
        home.prepend(d.card);
        if (focused) (focused.hidden ? [...d.card.querySelectorAll(".fr-job-acts button")].find((b) => !b.hidden) : focused).focus();
    }
    drawList();
}

/** Which cards show, the numbers on top, the title of the window. */
function drawList() {
    const all = [...downloads.values()];
    const isOpen = (d) => ["running", "queued", "paused"].includes(d.status);
    const fits = { all: () => true, open: isOpen, completed: (d) => d.status === "completed", error: (d) => d.status === "error" };
    let shown = 0;
    for (const d of all) {
        d.card.hidden = !(fits[filter](d) && d.name.toLowerCase().includes(search));
        if (!d.card.hidden) shown++;
    }
    for (const id of ["running", "ended"]) $(id).hidden = !$(id).querySelector(".fr-job:not([hidden])");
    for (const tab of $("filters").children) {
        tab.setAttribute("aria-pressed", String(tab.dataset.filter === filter));
        tab.querySelector("span").textContent = all.filter(fits[tab.dataset.filter]).length;
    }
    $("filterBox").hidden = all.length < 2 && filter === "all";
    $("emptyState").hidden = all.length > 0;
    $("noMatch").hidden = shown > 0 || all.length === 0;
    const live = all.filter((d) => d.status === "running" || d.status === "queued").length;
    $("navActive").textContent = live || "";
    drawTotals();
}

function drawTotals() {
    const running = [...downloads.values()].filter((d) => d.status === "running");
    const speed = running.reduce((sum, d) => sum + d.speed, 0);
    setText($("totals"), running.length === 0 ? "" : `${count(running.length)} running${speed > 0 ? `, ${sizeText(speed)}/s${running.length > 1 ? " together" : ""}` : ""}`);
    const sized = running.filter((d) => d.size > 0);
    const percent = sized.length ? Math.floor(sized.reduce((sum, d) => sum + d.percent, 0) / sized.length) : null;
    setTitle(running.length ? `${percent === null ? "" : `${percent}%, `}${count(running.length)} running` : "");
}

// ── What the person does ──

function mainAction(d) {
    if (d.status === "running" || d.status === "queued") pauseDownload(d.id);
    else if (d.status === "completed") eel.open_folder(d.id);
    else resumeDownload(d.id);
}

function askToStop(d, words) {
    if (d.stopping) return;
    d.stopping = words;
    d.mainButton.disabled = d.cancelButton.disabled = true;
    draw(d);
}

function pauseDownload(id) { askToStop(downloads.get(id), "Pausing"); eel.pause_download(id); }
function cancelDownload(id) { askToStop(downloads.get(id), "Cancelling"); eel.cancel_download(id); }
function resumeDownload(id) { eel.resume_download(id); }  // Python still has its link, headers, format and folder

async function removeDownload(d) {
    const next = d.card.nextElementSibling || d.card.previousElementSibling;
    if (!await eel.remove_download(d.id)()) return;
    downloads.delete(d.id);
    d.card.remove();
    drawList();
    (next?.isConnected ? [...next.querySelectorAll("button")].find((b) => !b.hidden) : $("urlInput")).focus();
}

function copyText(text, what) {
    navigator.clipboard.writeText(text).then(() => toast(`${what} copied`), () => notice(`The ${what.toLowerCase()} could not be copied.`));
}

// ── The menu of a card ──

const jobMenu = $("jobMenu");
let menuOpener = null;

function menuItem(name, text, run, risk = false) {
    return h("button", { type: "button", role: "menuitem", class: `fr-menu-item${risk ? " fr-menu-item-risk" : ""}`, onclick: run }, icon(name, true), text);
}

function openJobMenu(d, opener, point = null) {
    const act = (run) => () => { jobMenu.hidePopover(); run(); };
    const items = [];
    const done = d.status === "completed";
    if (done) {
        items.push(menuItem("file", "Open the file", act(() => eel.open_file(d.id))));
        items.push(menuItem("folder-open", "Show in folder", act(() => eel.open_folder(d.id))));
    }
    if (isWebLink(d.link)) items.push(menuItem("link-2", "Copy the link", act(() => copyText(d.link, "Link"))));
    if (done && d.hash) items.push(menuItem("copy", "Copy the SHA-256 checksum", act(() => copyText(d.hash, "Checksum"))));
    const formats = VIDEO.test(d.name) ? CONVERT_TO.video : AUDIO.test(d.name) ? CONVERT_TO.audio : [];
    if (done && (formats.length || PICTURE.test(d.name))) {
        items.push(h("hr", { class: "fr-menu-line" }));
        if (formats.length) items.push(menuItem("chevron-right", "Convert to another format", () => showFormats(d, formats)));
        if (!AUDIO.test(d.name)) items.push(menuItem("archive", "Make a smaller copy", act(() => compressFile(d))));
    }
    if (["completed", "error", "cancelled"].includes(d.status)) {
        items.push(h("hr", { class: "fr-menu-line" }), menuItem("x", "Remove from the list", act(() => removeDownload(d))));
    }
    if (items.length === 0) return;
    if (items[0].tagName === "HR") items.shift();
    menuOpener = opener;
    jobMenu.replaceChildren(...items);
    if (!jobMenu.matches(":popover-open")) jobMenu.showPopover();
    placeMenu(point);
    jobMenu.querySelector("button").focus();
}

function showFormats(d, formats) {
    const has = d.name.split(".").pop().toLowerCase();
    jobMenu.replaceChildren(...formats.filter((f) => f !== has).map((f) => menuItem(VIDEO.test(`.${f}`) ? "film" : "music", `Convert to ${f === "webm" ? "WebM" : f.toUpperCase()}`, () => {
        jobMenu.hidePopover();
        eel.convert_file(d.id, f);
    })));
    placeMenu(null);
    jobMenu.querySelector("button").focus();
}

function placeMenu(point) {
    const box = menuOpener.getBoundingClientRect();
    const left = point ? point.clientX : box.right - jobMenu.offsetWidth;
    const top = point ? point.clientY : box.bottom + 4;
    jobMenu.style.left = `${Math.max(8, Math.min(left, innerWidth - jobMenu.offsetWidth - 8))}px`;
    jobMenu.style.top = `${Math.max(8, Math.min(top, innerHeight - jobMenu.offsetHeight - 8))}px`;
}

jobMenu.addEventListener("keydown", (e) => {
    const items = [...jobMenu.querySelectorAll("button")];
    const at = items.indexOf(document.activeElement);
    const to = { ArrowDown: at + 1, ArrowUp: at - 1, Home: 0, End: items.length - 1 }[e.key];
    if (e.key === "Tab") { jobMenu.hidePopover(); return; }
    if (to === undefined) return;
    e.preventDefault();
    items[(to + items.length) % items.length].focus();
});
jobMenu.addEventListener("toggle", (e) => {
    if (e.newState === "closed" && (document.activeElement === document.body || jobMenu.contains(document.activeElement))) menuOpener?.focus();
});

function compressFile(d) {
    d.note = "Making a smaller copy";
    draw(d);
    eel.compress_file(d.id);
}

eel.expose(compression_complete);
function compression_complete(id, before, after, name) {
    const d = downloads.get(id);
    const text = `Made ${name}, ${sizeText(after)} in place of ${sizeText(before)}. The original is still there.`;
    if (d) { d.note = text; draw(d); }
    say(text);
}

eel.expose(compression_failed);
function compression_failed(id, message) {
    const d = downloads.get(id);
    if (d) { d.note = `No smaller copy: ${message}`; draw(d); }
    say(message, true);
}

// ── What Python says ──

eel.expose(add_download_card);
function add_download_card(id, name, link, size, canPause = true) {
    const d = downloads.get(id) || makeCard(id);
    const isNew = !d.name;
    Object.assign(d, { name: name || link, link, canPause });
    if (size > 0) d.size = size;
    if (isNew) setState(d, "queued");
    else draw(d);
}

eel.expose(update_progress);
function update_progress(data) {
    const d = downloads.get(data.download_id);
    // A late message must not bring a stopped card back to life
    if (!d || d.stopping || ["completed", "cancelled", "error"].includes(d.status)) return;
    d.percent = Math.min(data.percent || 0, 100);
    d.speed = data.speed || 0;
    d.eta = data.eta || 0;
    if (data.file_size > 0) d.size = data.file_size;
    if (data.downloaded !== undefined) d.done = data.downloaded;
    // Before and after the transfer the speed says what goes on: "Starting...", "Merging streams..."
    const words = data.speed_formatted || "";
    d.phase = d.speed > 0 || /^[\d.]|^\.*$/.test(words) ? "" : words.replace(/\.+$/, "");
    draw(d);
    drawTotals();
}

eel.expose(download_queued);
function download_queued(id) {
    const d = downloads.get(id);
    if (d) setState(d, "queued", { speed: 0, eta: 0 });
}

eel.expose(download_running);
function download_running(id) {
    const d = downloads.get(id);
    if (!d) return;
    setState(d, "running", { phase: "Starting", note: "", error: "", errorKind: null });
    if (!restoring) say(`Downloading ${d.name}`);
}

eel.expose(download_paused);
function download_paused(id) {
    const d = downloads.get(id);
    if (!d) return;
    setState(d, "paused", { speed: 0, eta: 0 });
    if (!restoring) say(`Paused ${d.name}`);
}

eel.expose(download_cancelled);
function download_cancelled(id) {
    const d = downloads.get(id);
    if (!d) return;
    setState(d, "cancelled", { speed: 0, eta: 0, size: 0, done: 0, percent: 0 });
    if (!restoring) say(`Cancelled ${d.name}`);
}

eel.expose(download_completed);
function download_completed(id, name, hash, size, endedAt = 0) {
    const d = downloads.get(id);
    if (!d) return;
    setState(d, "completed", { name: name || d.name, hash, size: size || 0, speed: 0, endedAt: endedAt ? endedAt * 1000 : Date.now() });
    if (restoring) return;
    toast(`${d.name} is done`, { label: "Show in folder", run: () => eel.open_folder(id) });
    playSound();
}

eel.expose(download_error);
function download_error(id, message, kind) {
    const d = downloads.get(id);
    if (!d) return;
    setState(d, "error", { error: message, errorKind: kind, speed: 0, eta: 0 });
    if (!restoring) say(`${d.name} has a problem: ${message}`, true);
}

eel.expose(load_jobs);
function load_jobs(jobs) {
    restoring = true;
    for (const job of jobs) {
        const id = job.download_id;
        const p = job.progress || {};
        add_download_card(id, job.title, job.url, p.file_size || job.size || 0, job.can_pause);
        const d = downloads.get(id);
        Object.assign(d, { done: p.downloaded || 0, percent: p.percent || 0 });
        if (job.status === "queued") download_queued(id);
        else if (job.status === "running") download_running(id);
        else if (job.status === "completed") download_completed(id, job.filename, job.hash, job.size, job.ended_at);
        else if (job.status === "failed") download_error(id, job.error || "It stopped without a reason", job.error_kind);
        else if (job.status === "cancelled") download_cancelled(id);
        else download_paused(id);  // paused, or interrupted by the end of the program
        if (job.status === "running" && p.percent !== undefined) update_progress(p);
    }
    restoring = false;
}

// Closing the window stops the program, so ask first while work is running
window.addEventListener("beforeunload", (e) => {
    if ([...downloads.values()].some((d) => d.status === "running" || d.status === "queued")) e.preventDefault();
});

// ── Adding a download ──

/** Only the form passes headers. Paste, drop and history must never send headers typed for another site. */
function startDownload(text, headers = null) {
    const link = text.trim();
    if (!link || askForSeveral(link)) return false;
    addLink(link);
    eel.trigger_download(link, headers);
    if (location.hash !== "#downloads") location.hash = "#downloads";
    return true;
}

/** Text from the clipboard or a file: download its link, or show a list of several. Returns how many it holds. */
function startFromText(text) {
    const links = linksIn(text);
    if (links.length > 1) askForSeveral(text);
    else if (links.length === 1) startDownload(links[0]);
    return links.length;
}

$("addForm").addEventListener("submit", (e) => {
    e.preventDefault();
    const input = $("urlInput");
    const headers = typedHeaders();
    const used = Object.keys(headers).length > 0;
    if (startDownload(input.value, used ? headers : null)) {
        input.value = "";
        if (used) { clearHeaders(); toast("The headers went with this download and were cleared"); }
    } else if (used && linksIn(input.value).length > 1) {
        clearHeaders();  // or they would go out with the next link, maybe to another site
        notice("Headers work with one link at a time, so they were cleared.");
    }
    input.focus();
});

function addHeaderRow() {
    const n = $("headerRows").children.length + 1;
    const row = h("div", { class: "flow-header-row" },
        h("input", { class: "fr-field", placeholder: "Name", "aria-label": `Name of header ${n}`, autocomplete: "off", spellcheck: "false" }),
        h("input", { class: "fr-field", placeholder: "Value", "aria-label": `Value of header ${n}`, autocomplete: "off", spellcheck: "false" }),
        iconButton("x", "Remove this header", () => { row.remove(); if (!$("headerRows").children.length) addHeaderRow(); $("addHeader").focus(); }));
    $("headerRows").append(row);
    return row;
}

function typedHeaders() {
    const headers = {};
    for (const row of $("headerRows").children) {
        const [name, value] = [...row.querySelectorAll("input")].map((input) => input.value.trim());
        if (name && value) headers[name] = value;
    }
    return headers;
}

function clearHeaders() { $("headerRows").replaceChildren(); addHeaderRow(); }

clearHeaders();
$("addHeader").addEventListener("click", () => addHeaderRow().querySelector("input").focus());
$("headersToggle").addEventListener("click", () => {
    const open = $("headersPanel").hidden;
    $("headersPanel").hidden = !open;
    $("headersToggle").setAttribute("aria-expanded", String(open));
});

$("filters").addEventListener("click", (e) => {
    const tab = e.target.closest("[data-filter]");
    if (tab) { filter = tab.dataset.filter; drawList(); }
});
$("searchInput").addEventListener("input", (e) => {
    search = e.target.value.trim().toLowerCase();
    if (location.hash !== "#downloads" && search) { location.hash = "#downloads"; }
    drawList();
});
