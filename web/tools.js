// Finding files and pages, checking links, the schedule and the history.

// Each search gets a number. Python sends it back, and any other number is a late answer.
// It starts from the clock: every answer goes to all open windows, and a reload would start at 0 again.
const requests = { find: Date.now(), crawl: Date.now(), check: Date.now(), source: Date.now() };

/** Which part of a tool shows: "Busy", "Error", "Empty", "Results", or nothing. */
function showPart(tool, part, text = "") {
    for (const name of ["Busy", "Error", "Empty", "Results"]) {
        const el = $(`${tool}${name}`);
        if (el) el.hidden = name !== part;
    }
    // One main button: the search, or what to do with its results
    $(`${tool}Form`).querySelector("button").classList.toggle("fr-button-main", part !== "Results");
    if (part === "Busy" && text) $(`${tool}Busy`).textContent = text;
    if (part === "Error") $(`${tool}Error`).querySelector("p").textContent = text;
}

function formLink(id) {
    const link = $(id).value.trim();
    if (!link) $(id).focus();
    return link;
}

// ── Files on a page ──

const KINDS = { image: "Pictures", video: "Videos", audio: "Sound", document: "Documents", archive: "Archives", software: "Programs", other: "Others" };
let files = null; // the pick list
let fileKind = "all";

function findFiles(link) {
    $("findUrl").value = link;
    location.hash = "#find";
    eel.scan_website(link, ++requests.find);
    showPart("find", "Busy", "Reading the page");
}

$("findForm").addEventListener("submit", (e) => {
    e.preventDefault();
    const link = formLink("findUrl");
    if (link) findFiles(link);
});

eel.expose(scan_progress);
function scan_progress(data, request) {
    if (request !== requests.find) return;
    const words = {
        scanning_pages: `Reading page ${data.current_page} of ${data.total_pages}`,
        probing: `Found ${many(data.found, "file")}, asking for their sizes${data.probed ? `, ${data.probed} of ${data.total_probes}` : ""}`,
    }[data.stage];
    if (words) showPart("find", "Busy", words);
}

eel.expose(scan_error);
function scan_error(text, request) {
    if (request === requests.find) showPart("find", "Error", text);
}

eel.expose(scan_results);
function scan_results(url, resources, request) {
    if (request !== requests.find) return;
    if (resources.length === 0) { showPart("find", "Empty"); return; }
    showPart("find", "Results");
    const several = new Set(resources.map((r) => r.source_page)).size > 1;
    files = pickList($("findList"), {
        items: resources.map((r) => ({ ...r, picked: false })),
        noun: "file",
        row: (r) => ({
            name: r.filename || r.url,
            facts: [KINDS[r.category] ? r.extension !== "?" && r.extension : "", r.size > 0 ? sizeText(r.size) : "size not known", several && r.source_page].filter(Boolean).join(", "),
            picture: r.category === "image" && isWebLink(r.thumbnail || r.url) && smallPicture(r.thumbnail || r.url),
            end: isWebLink(r.url) && h("a", { class: "fr-note", href: r.url, target: "_blank", rel: "noopener noreferrer", "aria-label": `Open ${r.filename} in the browser` }, "Open"),
        }),
        button: (n) => (n === 0 ? "Download" : `Download ${many(n, "file")}`),
        onbutton: askForFolders,
    });
    fileKind = "all";
    const tabs = [["all", "All", resources.length],
        ...Object.entries(KINDS).map(([key, name]) => [key, name, resources.filter((r) => r.category === key).length])];
    $("findKinds").replaceChildren(...tabs.filter(([, , n]) => n > 0).map(([key, name, n]) =>
        h("button", { type: "button", class: "fr-tab", "data-category": key, "aria-pressed": String(key === "all") }, name, h("span", {}, count(n)))));
    $("findFilter").value = "";
    $("findSort").value = "name";
    showFiles();
    say(`Found ${many(resources.length, "file")}`);
}

const ORDER = {
    name: (a, b) => a.filename.localeCompare(b.filename),
    size: (a, b) => b.size - a.size,
    kind: (a, b) => a.category.localeCompare(b.category) || a.filename.localeCompare(b.filename),
    page: (a, b) => (a.source_page || "").localeCompare(b.source_page || ""),
};

function showFiles() {
    const text = $("findFilter").value.trim().toLowerCase();
    files.show((r) => (fileKind === "all" || r.category === fileKind) && r.filename.toLowerCase().includes(text), ORDER[$("findSort").value]);
}

$("findKinds").addEventListener("click", (e) => {
    const tab = e.target.closest("[data-category]");
    if (!tab) return;
    fileKind = tab.dataset.category;
    for (const other of $("findKinds").children) other.setAttribute("aria-pressed", String(other === tab));
    showFiles();
});
$("findFilter").addEventListener("input", showFiles);
$("findSort").addEventListener("change", showFiles);

// ── Pages on a site ──

let pages = null;

$("crawlForm").addEventListener("submit", (e) => {
    e.preventDefault();
    const link = formLink("crawlUrl");
    if (!link) return;
    eel.crawl_website(link, Number($("crawlDepth").value), 500, ++requests.crawl);
    showPart("crawl", "Busy", "Reading the first page");
});

eel.expose(crawl_progress);
function crawl_progress(data, request) {
    if (request === requests.crawl) showPart("crawl", "Busy", `Found ${many(data.pages_found, "page")}, ${count(data.queue_size)} still to read`);
}

eel.expose(crawl_error);
function crawl_error(text, request) {
    if (request === requests.crawl) showPart("crawl", "Error", text);
}

eel.expose(crawl_results);
function crawl_results(url, list, request) {
    if (request !== requests.crawl) return;
    if (list.length === 0) { showPart("crawl", "Empty"); return; }
    showPart("crawl", "Results");
    pages = pickList($("crawlList"), {
        items: list.map((p) => ({ ...p, picked: false })).sort((a, b) => (b.resource_hints || 0) - (a.resource_hints || 0)),
        noun: "page",
        row: (p) => ({
            name: p.title || p.path || p.url,
            facts: `${p.path || p.url}${p.resource_hints > 0 ? `, about ${many(p.resource_hints, "file")}` : ""}`,
            end: isWebLink(p.url) && h("a", { class: "fr-note", href: p.url, target: "_blank", rel: "noopener noreferrer", "aria-label": `Open ${p.title || p.url} in the browser` }, "Open"),
        }),
        button: (n) => (n === 0 ? "Look for files" : `Look for files on ${many(n, "page")}`),
        onbutton: (picked) => {
            location.hash = "#find";
            $("findUrl").value = "";
            eel.scan_selected_pages(picked.map((p) => p.url), ++requests.find);
            showPart("find", "Busy", `Reading ${many(picked.length, "page")}`);
        },
    });
    $("crawlFilter").value = "";
    say(`Found ${many(list.length, "page")}`);
}

$("crawlFilter").addEventListener("input", (e) => {
    const text = e.target.value.trim().toLowerCase();
    pages.show((p) => [p.title, p.path, p.url].some((v) => (v || "").toLowerCase().includes(text)));
});

// ── Page source ──

function sourceProblem(text) {
    $("sourceError").hidden = !text;
    $("sourceError").textContent = text;
}

$("sourceForm").addEventListener("submit", (e) => {
    e.preventDefault();
    const html = $("sourceHtml").value.trim();
    if (!html) { sourceProblem("Paste the HTML of a page first."); $("sourceHtml").focus(); return; }
    sourceProblem("");
    eel.analyze_html(html, $("sourceUrl").value.trim(), ++requests.source);
});

const LEVELS = { low: [1, "Low"], medium: [2, "Medium"], high: [3, "High"] };

eel.expose(analysis_results);
function analysis_results(data, request) {
    if (request !== requests.source) return;
    if (data.error) { sourceProblem(`The source could not be read: ${data.error}`); return; }
    const get = (link) => h("button", { type: "button", class: "fr-button fr-button-small", "aria-label": `Download ${link}`, onclick: () => startDownload(link) }, "Download");
    const panel = (title, ...rows) => rows.length > 0 && h("section", { class: "fr-panel" },
        h("div", { class: "fr-panel-head" }, h("h2", {}, title)), h("ul", { class: "fr-list fr-panel-body" }, ...rows));
    const row = (name, facts, end) => h("li", { class: "fr-row" },
        h("div", { class: "fr-grow" }, h("p", { class: "fr-path" }, name), facts && h("p", { class: "fr-hint" }, facts)), end);
    const meta = Object.entries({ Title: data.meta.title, Description: data.meta.description, Address: data.meta.canonical || data.meta.og_url, Picture: data.meta.og_image, Video: data.meta.og_video })
        .filter(([, value]) => value);
    const total = data.resources.length + data.players.length;
    const parts = [
        h("div", { class: "fr-head" }, h("h2", { class: "fr-hero", tabindex: "-1" }, total === 0 ? "No files in this source." : `${many(data.resources.length, "file")}${data.players.length ? ` and ${many(data.players.length, "player")}` : ""} in this source.`),
            h("button", { type: "button", class: "fr-button", onclick: resetSource }, "Look through another page")),
        panel("Files", ...data.resources.map((r) => row(r.url, [r.type, r.label, r.source].filter(Boolean).join(", "), isWebLink(r.url) && get(r.url)))),
        panel("Players from other sites", ...data.players.map((p) => row(p.embed_url, p.platform, isWebLink(p.direct_url || p.embed_url) && get(p.direct_url || p.embed_url)))),
        panel("What may stand in the way of a download", ...data.security.map((s) => row(s.description || s.type, s.evidence,
            h("span", { class: "fr-level", "data-level": (LEVELS[s.severity] || LEVELS.medium)[0] }, h("i"), h("i"), h("i"), h("i"), (LEVELS[s.severity] || LEVELS.medium)[1])))),
        meta.length > 0 && h("section", { class: "fr-panel" }, h("div", { class: "fr-panel-head" }, h("h2", {}, "About the page")),
            h("dl", { class: "fr-facts fr-panel-body" }, ...meta.flatMap(([name, value]) => [h("dt", {}, name), h("dd", {}, value)]))),
    ];
    $("sourceResults").replaceChildren(...parts.filter(Boolean));
    $("sourceInput").hidden = true;
    $("sourceResults").hidden = false;
    $("sourceResults").querySelector("h2").focus();
}

function resetSource() {
    $("sourceForm").reset();
    $("sourceInput").hidden = false;
    $("sourceResults").hidden = true;
    $("sourceHtml").focus();
}

// ── Check a link ──

$("checkForm").addEventListener("submit", (e) => {
    e.preventDefault();
    const link = formLink("checkUrl");
    if (!link) return;
    eel.inspect_url(link, ++requests.check);
    showPart("check", "Busy");
});

eel.expose(inspection_results);
function inspection_results(data, request) {
    if (request !== requests.check) return;
    if (data.error) { showPart("check", "Error", data.error); return; }
    showPart("check", "Results");
    const facts = [
        ["Answer", `${data.status} ${data.status_text}`], ["Kind", data.content_type || "Not said"],
        ["Size", data.content_length > 0 ? sizeText(data.content_length) : "Not said"],
        ["Pause and continue", data.accepts_ranges ? "Yes" : "The server does not offer it"],
        ["Server", data.server], ["Certificate from", data.ssl_issuer],
        ...data.redirects.map((r) => [`Sent on from (${r.status})`, r.url]),
    ].filter(([, value]) => value);
    const good = data.status < 400;
    $("checkResults").replaceChildren(
        h("section", { class: "fr-panel fr-panel-main" },
            h("h2", { class: "fr-hero" }, good ? "The server has this link." : "The server refused this link."),
            h("dl", { class: "fr-facts" }, ...facts.flatMap(([name, value]) => [h("dt", {}, name), h("dd", {}, value)])),
            good && h("div", {}, h("button", { type: "button", class: "fr-button fr-button-main", onclick: () => startDownload(data.requested || data.url) }, "Download it"))),
        h("section", { class: "fr-panel" }, h("div", { class: "fr-panel-head" }, h("h2", {}, "Headers of the answer")),
            h("dl", { class: "fr-facts fr-panel-body" }, ...Object.entries(data.headers).flatMap(([name, value]) => [h("dt", {}, name), h("dd", { class: "fr-path" }, value)]))));
    say(good ? "The server has this link" : `The server refused this link: ${data.status}`);
}

// ── Speed test and clipboard ──

$("speedTest").addEventListener("click", () => {
    $("speedTest").disabled = true;
    $("speedResult").textContent = "Testing, up to 5 seconds";
    eel.run_speed_test();
});

eel.expose(speed_test_result);
function speed_test_result(result) {
    $("speedTest").disabled = false;
    $("speedResult").textContent = result.error ? `The test did not work: ${result.error}` : `${result.speed_formatted} from ${result.server}`;
}

let clipboardTimer = null;
let lastCopied = "";

$("watchClipboard").addEventListener("change", async (e) => {
    clearInterval(clipboardTimer);
    if (!e.target.checked) return;
    try {
        lastCopied = (await navigator.clipboard.readText()).trim();  // what is there now is old
        clipboardTimer = setInterval(checkClipboard, 1500);
    } catch {
        e.target.checked = false;
        notice("The browser does not let FrostFlow read the clipboard. Allow it in the site settings of this window and turn the switch on again.");
    }
});

async function checkClipboard() {
    if (topDialog() || !document.hasFocus()) return;
    let text;
    try { text = (await navigator.clipboard.readText()).trim(); } catch { return; }
    if (text === lastCopied) return;
    lastCopied = text;
    if (startFromText(text) === 1) toast("Started the link you copied");
}

// ── Schedule ──
// Python owns the schedule and starts the downloads. The page only shows it.

let scheduled = [];
let missedShown = false;

function resetSchedule() {
    const t = new Date(Date.now() + 3600000); // an hour from now, in local time
    const two = (n) => String(n).padStart(2, "0");
    $("schedDate").value = `${t.getFullYear()}-${two(t.getMonth() + 1)}-${two(t.getDate())}`;
    $("schedTime").value = `${two(t.getHours())}:${two(t.getMinutes())}`;
}

function scheduleProblem(text) {
    $("scheduleError").hidden = !text;
    $("scheduleError").textContent = text || "";
}

$("scheduleForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const url = $("schedUrl").value.trim();
    const when = new Date(`${$("schedDate").value}T${$("schedTime").value}`);
    if (!url) { scheduleProblem("Enter a link first."); $("schedUrl").focus(); return; }
    if (Number.isNaN(when.getTime())) { scheduleProblem("Choose a day and a time."); $("schedDate").focus(); return; }
    if (when <= new Date()) { scheduleProblem("This time has passed. Choose a later one."); $("schedTime").focus(); return; }
    const problem = await eel.schedule_download(url, when.toISOString(), "")();
    scheduleProblem(problem);
    if (problem) return;
    $("schedUrl").value = "";
    toast(`Scheduled for ${fullDate(when.getTime())}`);
});

eel.expose(load_scheduled_downloads);
function load_scheduled_downloads(items) {
    scheduled = items.map((i) => ({ id: i.id, url: i.url, time: new Date(i.scheduled_time).getTime(), missed: i.status === "missed" }));
    $("navScheduled").textContent = scheduled.length || "";
    $("scheduleEmpty").hidden = scheduled.length > 0;
    $("scheduledList").replaceChildren(...scheduled.map((item) => {
        item.left = h("span", { class: item.missed ? "fr-warn" : "" });
        return h("li", { class: "fr-row" },
            h("div", { class: "fr-grow" }, h("p", { class: "fr-path" }, item.url), h("p", { class: "fr-hint" }, h("span", {}, `${fullDate(item.time)}, `, item.left))),
            h("button", { type: "button", class: "fr-button fr-button-small", "aria-label": `Start ${item.url} now`, onclick: () => eel.run_scheduled_now(item.id) }, "Start now"),
            iconButton("trash-2", `Remove ${item.url} from the schedule`, () => eel.cancel_scheduled_download(item.id)));
    }));
    drawCountdowns();
    if (!missedShown && scheduled.some((i) => i.missed)) {
        missedShown = true;
        notice("A scheduled download was missed while FrostFlow was closed. It waits in Schedule.");
    }
}

function drawCountdowns() {
    for (const item of scheduled) setText(item.left, item.missed ? "missed, FrostFlow was closed" : `starts in ${timeLeft((item.time - Date.now()) / 1000) || "a moment"}`);
}

resetSchedule();
setInterval(drawCountdowns, 1000);

// ── History ──

eel.expose(load_history);
function load_history(entries) {
    $("historyEmpty").hidden = entries.length > 0;
    $("historyBox").hidden = $("historyFoot").hidden = entries.length === 0;
    $("historyRows").replaceChildren(...entries.map((entry) => h("tr", {},
        h("td", { class: "fr-medium flow-notes" }, entry.filename, h("span", { class: "fr-hint" }, siteOf(entry.url)),
            h("span", { class: "fr-hint flow-only-narrow" }, [entry.file_size > 0 && sizeText(entry.file_size), entry.avg_speed > 0 && `${sizeText(entry.avg_speed)}/s`].filter(Boolean).join(", "))),
        h("td", { class: "fr-num fr-hide-narrow" }, entry.file_size > 0 ? sizeText(entry.file_size) : ""),
        h("td", { class: "fr-num fr-hide-narrow" }, entry.avg_speed > 0 ? `${sizeText(entry.avg_speed)}/s` : ""),
        h("td", { class: "fr-num", title: fullDate(entry.completed_at * 1000) }, shortDate(entry.completed_at * 1000)),
        h("td", { class: "fr-num" }, iconButton("download", `Download ${entry.filename} again`, () => startDownload(entry.url))))));
}

eel.expose(show_download_stats);
function show_download_stats(stats) {
    const text = stats.total_downloads === 0 ? "" : [
        `${many(stats.total_downloads, "finished download")}, ${sizeText(stats.total_bytes)} in total.`,
        stats.avg_speed > 0 && `${sizeText(stats.avg_speed)}/s on average, ${sizeText(stats.peak_speed)}/s at best.`,
        stats.top_domains.length > 1 && `Most came from ${stats.top_domains[0].domain}.`,
    ].filter(Boolean).join(" ");
    $("historyFacts").textContent = text;
}
