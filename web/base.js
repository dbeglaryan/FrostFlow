// Small helpers for every part of the page. Text always goes in as text, never as HTML.

const $ = (id) => document.getElementById(id);

/** Make an element: h("p", { class: "fr-note", onclick: f }, "text", otherElement) */
function h(tag, props = {}, ...children) {
    const el = document.createElement(tag);
    for (const [name, value] of Object.entries(props)) {
        if (value === undefined || value === null || value === false) continue;
        if (name.startsWith("on")) el.addEventListener(name.slice(2), value);
        else el.setAttribute(name, value === true ? "" : value);
    }
    el.append(...children.filter((c) => c !== null && c !== undefined && c !== false));
    return el;
}

function icon(name, small = false, more = "") {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("class", `fr-icon${small ? " fr-icon-small" : ""}${more ? ` ${more}` : ""}`);
    svg.setAttribute("aria-hidden", "true");
    const use = document.createElementNS(ns, "use");
    use.setAttribute("href", `#i-${name}`);
    svg.append(use);
    return svg;
}

/** A button with only an icon. The tooltip repeats its name. */
function iconButton(name, label, onclick) {
    return h("button", { type: "button", class: "fr-button fr-button-quiet fr-button-icon", "aria-label": label, onclick },
        icon(name), h("span", { class: "fr-tip", "aria-hidden": "true" }, label));
}

const isWebLink = (url) => /^https?:\/\//i.test(url || "");

// ── Words and numbers ──

const count = (n) => n.toLocaleString("en-US");
const many = (n, one, more = `${one}s`) => `${count(n)} ${n === 1 ? one : more}`;

function sizeParts(bytes) {
    const units = ["bytes", "KB", "MB", "GB", "TB"];
    let step = 0;
    let value = Math.max(0, bytes || 0);
    while (value >= 1023.95 && step < units.length - 1) { value /= 1024; step++; }
    const digits = step > 0 && value < 99.95 ? 1 : 0;
    return [value.toFixed(digits).replace(/\.0$/, ""), units[step]];
}

const sizeText = (bytes) => sizeParts(bytes).join(" ");

/** "3.4 of 5.7 GB", or "812 MB of 1.9 GB" */
function sizeOf(done, total) {
    const [a, unitA] = sizeParts(done);
    const [b, unitB] = sizeParts(total);
    return unitA === unitB ? `${a} of ${b} ${unitB}` : `${a} ${unitA} of ${b} ${unitB}`;
}

function timeLeft(seconds) {
    const s = Math.round(seconds);
    if (!(s > 0) || !Number.isFinite(s)) return "";
    if (s < 60) return `${s} s`;
    if (s < 600) return `${Math.floor(s / 60)} min ${s % 60} s`;
    if (s < 3600) return `${Math.round(s / 60)} min`;
    if (s < 86400) return `${Math.floor(s / 3600)} h ${Math.floor(s % 3600 / 60)} min`;
    return "over a day";
}

const clock = (ms) => new Date(ms).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });
const fullDate = (ms) => `${new Date(ms).toLocaleDateString("en-GB", { day: "numeric", month: "long", year: "numeric" })}, ${clock(ms)}`;

/** "09:41" today, "Yesterday", or "14 October 2026" */
function shortDate(ms) {
    const day = (t) => new Date(t).setHours(0, 0, 0, 0);
    const days = Math.round((day(Date.now()) - day(ms)) / 86400000);
    if (days === 0) return clock(ms);
    if (days === 1) return "Yesterday";
    return new Date(ms).toLocaleDateString("en-GB", { day: "numeric", month: "long", year: "numeric" });
}

function siteOf(url) {
    try {
        const parsed = new URL(url);
        return /^(https?|ftp):$/.test(parsed.protocol) ? parsed.host : "";
    } catch { return ""; }
}

/** Every web link in a text. Lines that start with # are comments. */
function linksIn(text) {
    const lines = (text || "").split(/[\r\n]+/).filter((line) => !line.trim().startsWith("#")).join("\n");
    return [...new Set(lines.match(/(?:https?|ftp):\/\/\S+/gi) || [])];
}

// ── Messages ──

/** For screen readers only. */
function say(text, problem = false) {
    const el = $(problem ? "spokenProblem" : "spoken");
    el.textContent = "";
    setTimeout(() => { el.textContent = text; }, 50);
}

/** Short good news at the bottom. It goes away after 10 seconds. */
function toast(text, action = null) {
    let left = 10;
    const item = h("li", { class: "fr-toast" }, h("span", { class: "fr-grow" }, text),
        action && h("button", { type: "button", class: "fr-button fr-button-small", onclick: () => { action.run(); close(); } }, action.label),
        h("button", { type: "button", class: "fr-button fr-button-quiet fr-button-icon fr-button-small", "aria-label": "Close", onclick: () => close() }, icon("x", true)));
    const timer = setInterval(() => {
        if (!item.matches(":hover, :focus-within") && --left <= 0) close();
    }, 1000);
    const close = () => { clearInterval(timer); item.remove(); };
    const list = $("toasts");
    list.append(item);
    while (list.children.length > 3) list.firstElementChild.querySelector("[aria-label=Close]").click();
}

/** Something the person has to know. It stays on top of the page until it is closed. */
function notice(text, kind = "danger") {
    const list = $("messages");
    for (const old of list.children) if (old.dataset.text === text) old.remove();
    const item = h("div", { class: `fr-notice fr-notice-${kind}`, "data-text": text },
        icon(kind === "ok" ? "check" : "circle-alert"), h("p", { class: "fr-grow flow-notes" }, text),
        iconButton("x", "Close this message", () => item.remove()));
    list.append(item);
    while (list.children.length > 4) list.firstElementChild.remove();
    say(text, kind === "danger");
}

eel.expose(show_error);
function show_error(text) { notice(text); }

// ── Dialogs ──
// A native dialog holds the focus, closes with Escape and gives the focus back.

const topDialog = () => [...document.querySelectorAll("dialog[open]")].pop() || null;

/** The rest of the page is asleep behind a dialog, so messages move into the open one. */
function placeMessages() {
    const dialog = topDialog();
    const body = dialog && dialog.querySelector(".fr-dialog-body");
    if (body) body.prepend($("messages"));
    else document.querySelector(".fr-page").prepend($("messages"));
    (dialog || document.body).append($("toasts"), $("spoken"), $("spokenProblem"));
}

function openDialog(id) {
    if ($(id).open) return;
    $(id).showModal();
    placeMessages();
}

function closeDialog(id) { if ($(id).open) $(id).close(); }

for (const dialog of document.querySelectorAll("dialog")) {
    dialog.addEventListener("close", placeMessages);
    dialog.addEventListener("click", (e) => { if (e.target.closest("[data-close]")) dialog.close(); });
}

// ── A list to pick from ──

/**
 * Fill box with items that can be ticked, and one button for the ticked ones.
 *   items     objects. Each gets .picked
 *   row       (item) => { name, facts, end, picture } to show it
 *   button    (number) => text of the button, or leave it out
 *   onbutton  (picked items) => what the button does
 *   onchange  (number of picked items)
 * Returns { show(test), picked() }. show keeps only the rows that pass the test.
 */
function pickList(box, { items, noun, row, button, onbutton, onchange }) {
    let shown = items;
    const all = h("input", { type: "checkbox", class: "fr-check" });
    const allText = h("span");
    const facts = h("p", { class: "fr-note fr-quiet", role: "status" });
    const act = button && h("button", { type: "button", class: "fr-button fr-button-main", onclick: () => onbutton(picked()) });
    const none = h("li", { class: "fr-row fr-quiet", hidden: true }, `No ${noun} fits this search.`);
    const list = h("ul", { class: "fr-list fr-list-long fr-panel-body flow-scroll" });
    const picked = () => items.filter((item) => item.picked);

    for (const item of items) {
        const { name, facts: small, end, picture } = row(item);
        item.box = h("input", { type: "checkbox", class: "fr-check", onchange: () => { item.picked = item.box.checked; recount(); } });
        item.row = h("li", { class: "fr-row" },
            h("label", { class: "fr-option fr-grow" }, item.box, picture, h("span", {}, name, small && h("span", { class: "fr-hint" }, small))), end);
        list.append(item.row);
    }
    list.append(none);

    function recount() {
        const n = picked().length;
        const here = shown.filter((item) => item.picked).length;
        all.checked = shown.length > 0 && here === shown.length;
        all.indeterminate = here > 0 && here < shown.length;
        all.disabled = shown.length === 0;
        allText.textContent = `Pick all ${count(shown.length)}`;
        facts.textContent = `${count(n)} of ${count(items.length)} picked`;
        if (act) { act.disabled = n === 0; act.textContent = button(n); }
        if (onchange) onchange(n);
    }
    function draw() {
        const visible = new Set(shown);
        for (const item of items) { item.row.hidden = !visible.has(item); item.box.checked = !!item.picked; }
        none.hidden = shown.length > 0;
        recount();
    }
    all.addEventListener("change", () => { for (const item of shown) item.picked = all.checked; draw(); });
    list.addEventListener("keydown", (e) => {
        const step = { ArrowDown: 1, ArrowUp: -1 }[e.key];
        if (!step || !e.target.matches(".fr-check")) return;
        e.preventDefault();
        const rows = shown.map((item) => item.box);
        rows[rows.indexOf(e.target) + step]?.focus();
    });

    box.replaceChildren(h("div", { class: "fr-panel-head" }, h("label", { class: "fr-option" }, all, allText), facts, act), list);
    draw();
    return {
        picked,
        /** test decides what is shown, compare puts the rows in order */
        show(test, compare) {
            if (compare) { items.sort(compare); list.prepend(...items.map((item) => item.row)); }
            shown = items.filter(test);
            draw();
        },
    };
}

// ── Languages for subtitles ──

const LANGUAGES = { en: "English", es: "Spanish", fr: "French", de: "German", pt: "Portuguese", ar: "Arabic", ja: "Japanese", ko: "Korean", zh: "Chinese", hi: "Hindi", ru: "Russian" };
for (const select of document.querySelectorAll("[data-languages]")) {
    select.append(...Object.entries(LANGUAGES).map(([code, name]) => h("option", { value: code }, name)));
}
