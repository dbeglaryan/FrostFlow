// Places, keys, dropping, and the start.

const views = [...document.querySelectorAll("[data-view]")];
let work = "";

function setTitle(text = work) {
    work = text;
    const place = views.find((v) => !v.hidden).querySelector("h1").textContent;
    document.title = `${work ? `${work}, ` : ""}${place} - FrostFlow`;
}

const ON_OPEN = {
    history: () => { eel.get_history(); eel.get_download_stats(); },
    schedule: () => { resetSchedule(); eel.get_scheduled_downloads(); },
    settings: () => { eel.get_settings(); eel.get_about_info(); },
};

function openView(focus = true) {
    const name = location.hash.slice(1);
    const view = views.find((v) => v.dataset.view === name) || views[0];
    for (const other of views) other.hidden = other !== view;
    const place = view.dataset.nav || view.dataset.view;
    for (const link of document.querySelectorAll(".fr-nav-link")) {
        if (link.hash === `#${place}`) link.setAttribute("aria-current", "page");
        else link.removeAttribute("aria-current");
    }
    ON_OPEN[view.dataset.view]?.();
    setTitle();
    document.querySelector(".fr-scroll").scrollTop = 0;
    if (focus && !topDialog() && document.activeElement !== $("searchInput")) view.querySelector("h1").focus();
}
window.addEventListener("hashchange", () => openView());
document.querySelector("[data-skip]").addEventListener("click", (e) => { e.preventDefault(); $("main").focus(); });

// ── Search ──

function openSearch() {
    $("search").dataset.state = "open";
    $("searchOpen").setAttribute("aria-expanded", "true");
    $("searchInput").focus();
}

function closeSearch() {
    delete $("search").dataset.state;
    $("searchOpen").setAttribute("aria-expanded", "false");
    $("searchInput").value = search = "";
    drawList();
    if ($("searchOpen").checkVisibility()) $("searchOpen").focus();
    else $("searchInput").blur();
}

$("searchOpen").addEventListener("click", openSearch);
$("searchClose").addEventListener("click", closeSearch);
$("openFolder").addEventListener("click", () => eel.open_folder());
$("openHelp").addEventListener("click", () => openDialog("helpDialog"));

// ── Keys ──

const isField = (el) => el.matches("input:not([type=checkbox], [type=radio]), textarea, select");

document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && $("search").contains(e.target)) { closeSearch(); return; }
    if (topDialog()) return;
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); openSearch(); return; }
    if (e.ctrlKey || e.metaKey || e.altKey || isField(e.target)) return;
    if (e.key === "?") { e.preventDefault(); openDialog("helpDialog"); }
    if (e.key === "/") { e.preventDefault(); location.hash = "#downloads"; openView(false); $("urlInput").focus(); }
});

// A paste outside a field starts a download. A paste of several links always shows the list.
document.addEventListener("paste", (e) => {
    if (topDialog()) return;
    const text = e.clipboardData.getData("text/plain");
    if (e.target === $("urlInput") ? askForSeveral(text) : !isField(e.target)) {
        e.preventDefault();
        if (e.target !== $("urlInput")) startFromText(text);
    }
});

// ── Dropping links and text files ──

let dragDepth = 0;
const showDrop = (on) => { dragDepth = on ? dragDepth : 0; $("dropHint").hidden = !on; };
document.addEventListener("dragenter", (e) => { e.preventDefault(); dragDepth++; if (!topDialog()) showDrop(true); });
document.addEventListener("dragleave", () => { if (--dragDepth <= 0) showDrop(false); });
document.addEventListener("dragover", (e) => e.preventDefault());
document.addEventListener("drop", async (e) => {
    e.preventDefault();
    showDrop(false);
    if (topDialog()) return;
    const file = e.dataTransfer.files[0];
    const text = e.dataTransfer.getData("text/uri-list") || e.dataTransfer.getData("text/plain");
    const links = text || (file && /\.txt$/i.test(file.name) ? await file.text() : "");
    if (!startFromText(links)) notice("There was no link in that. Drop a link, or a .txt file with one link on each line.");
});

// ── Start ──

loadPrefs();
eel.get_jobs();
eel.get_scheduled_downloads();
drawList();
openView(false);
$("urlInput").focus();
