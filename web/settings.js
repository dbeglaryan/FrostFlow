// Settings. A change is saved at once. A value that Python refuses is not kept.

const PROBLEMS = {
    download_dir: "Enter the full path of a folder, for example C:\\Users\\you\\Downloads.",
    max_concurrent_downloads: "Enter a number from 1 to 20.",
    max_connections_per_download: "Enter a number from 1 to 64.",
    bandwidth_limit: "Enter 0 or a whole number.",
    webhook_url: "Enter an address that starts with http:// or https://, or nothing.",
    ffmpeg_path: "There is no ffmpeg in this folder.",
};

const fields = [...document.querySelectorAll("[data-setting]")];
const helpOf = (field) => $(`help-${field.dataset.setting}`);
for (const field of fields) helpOf(field).dataset.help = helpOf(field).textContent;

function setProblem(field, text) {
    const help = helpOf(field);
    help.textContent = text || help.dataset.help;
    help.classList.toggle("fr-hint-error", !!text);
    if (text) field.setAttribute("aria-invalid", "true");
    else field.removeAttribute("aria-invalid");
}

function readField(field) {
    if (field.type === "checkbox") return field.checked;
    if (field.type !== "number") return field.value.trim();
    return field.value === "" ? null : Math.round(Number(field.value) * Number(field.dataset.times || 1));
}

function saveSetting(field) {
    eel.save_settings({ [field.dataset.setting]: readField(field) })((refused) => {
        const text = refused.includes("config.json") ? "This could not be saved. Look at the file config.json in the folder .frostflow."
            : refused.length ? PROBLEMS[field.dataset.setting] || "This value cannot be saved." : "";
        setProblem(field, text);
        say(text ? `${text} The old value counts.` : "Saved", !!text);
    });
}

for (const field of fields) field.addEventListener("change", () => saveSetting(field));

eel.expose(load_settings);
function load_settings(settings) {
    for (const field of fields) {
        const value = settings[field.dataset.setting];
        if (field.type === "checkbox") field.checked = !!value;
        else field.value = field.type === "number" ? value / Number(field.dataset.times || 1) : value || "";
        setProblem(field, "");
    }
}

// ── Look and sound ──

const prefs = { ui_theme: "system", ui_sound: "chime" };

function savePref(key, value) {
    prefs[key] = value;
    eel.save_ui_pref(key, value)((saved) => {
        if (!saved) notice("This choice could not be saved, so it only counts until you close FrostFlow. Look at the file config.json in the folder .frostflow.");
    });
}

function applyTheme() {
    document.documentElement.dataset.theme = prefs.ui_theme;
    for (const tab of $("themes").children) tab.setAttribute("aria-pressed", String(tab.dataset.themePick === prefs.ui_theme));
}

async function loadPrefs() {
    Object.assign(prefs, await eel.get_ui_prefs()());
    applyTheme();
    $("soundPick").value = prefs.ui_sound;
}

$("themes").addEventListener("click", (e) => {
    if (!e.target.dataset.themePick) return;
    savePref("ui_theme", e.target.dataset.themePick);
    applyTheme();
});
$("soundPick").addEventListener("change", (e) => { savePref("ui_sound", e.target.value); playSound(); });

// Notes as [Hz, start, length], played without any file
const SOUNDS = {
    chime: [[523, 0, 0.25], [659, 0.15, 0.25]],
    bell: [[830, 0, 0.6]],
    success: [[523, 0, 0.3], [659, 0.12, 0.3], [784, 0.24, 0.3]],
    none: [],
};
let audio = null;

function playSound() {
    const notes = SOUNDS[prefs.ui_sound] || [];
    if (!notes.length) return;
    audio ||= new AudioContext();
    for (const [pitch, start, length] of notes) {
        const from = audio.currentTime + start;
        const tone = audio.createOscillator();
        const volume = audio.createGain();
        tone.frequency.value = pitch;
        volume.gain.setValueAtTime(0.2, from);
        volume.gain.exponentialRampToValueAtTime(0.01, from + length);
        tone.connect(volume).connect(audio.destination);
        tone.start(from);
        tone.stop(from + length);
    }
}

// ── ffmpeg, cookies, about ──

$("browseFfmpeg").addEventListener("click", () => eel.browse_ffmpeg_folder());

eel.expose(set_ffmpeg_path);
function set_ffmpeg_path(folder) {
    const field = $("set-ffmpeg_path");
    field.value = folder;
    saveSetting(field);
}

$("makeCookies").addEventListener("click", () => {
    $("makeCookies").disabled = true;
    $("cookieStatus").textContent = "Reading the cookies";
    $("cookieStatus").classList.remove("fr-hint-error");
    eel.extract_browser_cookies($("cookieBrowser").value);
});

eel.expose(cookies_extracted);
function cookies_extracted(worked, message, path, number) {
    $("makeCookies").disabled = false;
    $("cookieStatus").textContent = worked ? `Saved ${many(number, "cookie")}.` : message;
    $("cookieStatus").classList.toggle("fr-hint-error", !worked);
    if (worked) $("set-cookie_file").value = path;
}

eel.expose(show_about);
function show_about(info) {
    $("aboutVersion").textContent = info.version;
    $("aboutFacts").replaceChildren(...info.facts.flatMap(([name, value]) => [h("dt", {}, name), h("dd", {}, value)]));
}
