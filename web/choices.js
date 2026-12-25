// Questions before a download starts: quality, videos of a playlist, several links, folders, cURL.

// ── One video: picture, sound or transcript ──
// Several links can ask at once. They wait here and are shown one after the other.

let waiting = []; // { url, title, thumbnail, duration, formats }, formats is null for social media posts
let kind = "video";

const BEST = 99999;

eel.expose(show_format_picker);
function show_format_picker(url, title, thumbnail, duration, formats) { ask({ url, title, thumbnail, duration, formats }); }

eel.expose(show_social_action_picker);
function show_social_action_picker(url) { ask({ url, title: siteOf(url) || url, formats: null }); }

function ask(item) {
    waiting.push(item);
    if (waiting.length === 1) showQuestion();
    else drawWaiting();
}

function showQuestion() {
    const item = waiting[0];
    if (!item) { closeDialog("mediaDialog"); return; }
    $("mediaTitle").textContent = item.title;
    $("mediaFacts").textContent = [siteOf(item.url), item.duration > 0 ? timeLeft(item.duration) : ""].filter(Boolean).join(", ");
    const picture = $("mediaThumb");
    picture.hidden = !isWebLink(item.thumbnail);
    if (!picture.hidden) picture.src = item.thumbnail;
    const whole = (item.formats || []).filter((f) => f.has_video && f.has_audio);
    $("quality").replaceChildren(...whole.map((f) => h("option", { value: f.format_id, "data-height": f.height },
        f.height === BEST ? "Best there is" : `Up to ${f.resolution}`)));
    $("qualityBox").hidden = $("videoExtras").hidden = !item.formats;
    document.querySelector("#mediaKinds [data-kind=transcript]").hidden = !item.formats;
    document.querySelector("#audioType [value=source]").hidden = !item.formats;
    if (!item.formats && $("audioType").value === "source") $("audioType").value = "mp3";
    setKind(item.formats ? kind : kind === "transcript" ? "video" : kind);
    drawWaiting();
    openDialog("mediaDialog");
}

function setKind(next) {
    kind = next;
    for (const tab of $("mediaKinds").children) tab.setAttribute("aria-pressed", String(tab.dataset.kind === kind));
    for (const panel of document.querySelectorAll("[data-kind-panel]")) panel.hidden = panel.dataset.kindPanel !== kind;
    $("mediaStart").textContent = { video: "Download the video", audio: "Download the sound", transcript: "Download the transcript" }[kind];
    checkSilent();
}

function drawWaiting() {
    const more = waiting.length - 1;
    $("mediaAllBox").hidden = more < 1;
    $("mediaAllBox").querySelector("span").textContent = `The same for ${many(more, "more link")} that ${more === 1 ? "waits" : "wait"}`;
}

/** The format without sound that belongs to the chosen quality, if the site has one. */
function silentFormat() {
    const height = Number($("quality").selectedOptions[0]?.dataset.height);
    const formats = waiting[0]?.formats || [];
    return formats.find((f) => f.has_video && !f.has_audio && f.height === (height === BEST ? 50000 : height - 1));
}

function checkSilent() {
    $("noSound").disabled = !silentFormat();
    if ($("noSound").disabled) $("noSound").checked = false;
}

/** Start the shown link, and the waiting ones if asked. Then show the next. */
function answer(start) {
    const all = $("mediaAll").checked && waiting.length > 1;
    const answered = waiting.splice(0, all ? waiting.length : 1);
    $("mediaAll").checked = false;
    answered.forEach(start);
    showQuestion();
}

function startMedia({ url, formats }, format) {
    if (kind === "audio") {
        const type = $("audioType").value;
        if (type === "source" && formats) eel.start_video_download(url, "bestaudio");
        else eel.extract_audio(url, type === "source" ? "mp3" : type);
    } else if (kind === "transcript" && formats) eel.download_transcript(url, $("transcriptLang").value, $("transcriptType").value);
    else if (formats) eel.start_video_download(url, format);
    else eel.social_download_video(url);
}

$("mediaForm").addEventListener("submit", (e) => {
    e.preventDefault();
    const format = $("noSound").checked ? silentFormat().format_id : $("quality").value || "best";
    eel.set_subtitle_prefs($("withSubs").checked && !$("videoExtras").hidden, $("subsLang").value, true);
    answer((item) => startMedia(item, format));
});
$("mediaKinds").addEventListener("click", (e) => { if (e.target.dataset.kind) setKind(e.target.dataset.kind); });
$("quality").addEventListener("change", checkSilent);
$("withSubs").addEventListener("change", (e) => { $("subsBox").hidden = !e.target.checked; });
$("mediaSkip").addEventListener("click", () => answer(() => {}));
$("mediaThumb").addEventListener("error", (e) => { e.target.hidden = true; });
$("mediaDialog").addEventListener("close", () => { if (waiting.length && !$("mediaDialog").open) answer(() => {}); });  // Escape skips this link

// ── Playlist ──

let playlist = null;            // { url, list }
const closedPlaylists = new Set(); // closed while still loading: their answer is not wanted any more

/** A link was added by hand, so a playlist that was closed before may show again. */
function addLink(link) { closedPlaylists.delete(link); }

eel.expose(playlist_loading);
function playlist_loading(text, url) {
    if (closedPlaylists.has(url) || playlist?.list) return;
    playlist = { url };
    $("playlistTitle").textContent = "Playlist";
    $("playlistBusy").hidden = false;
    $("playlistBusy").textContent = text;
    $("playlistReady").hidden = true;
    $("playlistStart").disabled = true;
    openDialog("playlistDialog");
}

eel.expose(show_playlist);
function show_playlist(title, videos, url) {
    if (closedPlaylists.has(url)) return;
    $("playlistTitle").textContent = title || "Playlist";
    $("playlistBusy").hidden = true;
    $("playlistReady").hidden = false;
    const list = pickList($("playlistList"), {
        items: videos.map((video) => ({ ...video, picked: true })),
        noun: "video",
        row: (v) => ({
            name: v.title || "Without a title",
            facts: [`Number ${v.index}`, v.duration > 0 ? timeLeft(v.duration) : ""].filter(Boolean).join(", "),
            picture: isWebLink(v.thumbnail) && smallPicture(v.thumbnail, true),
        }),
        onchange: (n) => {
            $("playlistStart").disabled = n === 0;
            $("playlistStart").textContent = `Download ${many(n, "video")}`;
        },
    });
    playlist = { url, list };
    openDialog("playlistDialog");
}

eel.expose(playlist_error);
function playlist_error(text, url) {
    if (closedPlaylists.has(url)) return;
    closeDialog("playlistDialog");
    notice(text);
}

// At once, not in "close": that event comes later, and the next message would open the dialog again
function dismissPlaylist() {
    if (playlist && !playlist.list) closedPlaylists.add(playlist.url);
}
$("playlistDialog").addEventListener("cancel", dismissPlaylist);
$("playlistDialog").querySelector("[data-close]").addEventListener("click", dismissPlaylist);
$("playlistDialog").addEventListener("close", () => {
    if ($("playlistDialog").open) return;
    playlist = null;
    $("playlistList").replaceChildren();
});
$("playlistQuality").addEventListener("change", (e) => {
    const transcript = e.target.value === "transcript";
    for (const field of document.querySelectorAll("[data-for-transcript]")) field.hidden = !transcript;
    $("playlistMutedBox").hidden = transcript || e.target.value === "audio";
});
$("playlistStart").addEventListener("click", () => {
    const videos = playlist.list.picked().map(({ url, title, thumbnail }) => ({ url, title, thumbnail }));
    const quality = $("playlistQuality").value;
    if (quality === "transcript") eel.download_playlist_transcripts(videos, $("playlistLang").value, $("playlistType").value);
    else eel.download_playlist(videos, quality, $("playlistMuted").checked && !$("playlistMutedBox").hidden);
    closeDialog("playlistDialog");
});

function smallPicture(url, wide = false) {
    return h("img", { class: `flow-picture${wide ? " flow-picture-wide" : ""}`, src: url, alt: "", loading: "lazy", onerror: (e) => e.target.replaceWith(h("span", { class: e.target.className })) });
}

// ── Several links at once ──

let batch = null;

/** Show the links of a text to pick from. False when there is only one, or none. */
function askForSeveral(text) {
    const links = linksIn(text);
    if (links.length < 2) return false;
    if ($("batchDialog").open) return true;  // do not replace a list the person is looking at
    $("batchTitle").textContent = `${count(links.length)} links to download`;
    batch = pickList($("batchList"), {
        items: links.map((url) => ({ url, picked: true })),
        noun: "link",
        row: (item) => ({ name: h("span", { class: "fr-path" }, item.url) }),
        onchange: (n) => {
            $("batchStart").disabled = n === 0;
            $("batchStart").textContent = `Download ${many(n, "link")}`;
        },
    });
    openDialog("batchDialog");
    return true;
}

$("batchStart").addEventListener("click", () => {
    for (const { url } of batch.picked()) { addLink(url); eel.trigger_download(url); }
    $("urlInput").value = "";
    closeDialog("batchDialog");
    location.hash = "#downloads";
});

// ── Folders for the files of a page ──

let found = [];

function askForFolders(files) {
    found = files;
    $("foldersTitle").textContent = `Which folders for ${many(files.length, "file")}?`;
    $("foldersStart").textContent = `Download ${many(files.length, "file")}`;
    openDialog("foldersDialog");
}

$("foldersForm").addEventListener("change", () => { $("ownRuleBox").hidden = $("foldersForm").elements.folders.value !== "own"; });
$("foldersForm").addEventListener("submit", (e) => {
    e.preventDefault();
    const how = e.target.elements.folders.value;
    const rule = { kind: "{domain}/{category}", own: $("ownRule").value.trim() || "{domain}/{path_slug}" }[how] || "";
    eel.download_selected_resources(found.map((f) => ({ url: f.url, filename: f.filename, category: f.category, size: f.size || 0, source_page: f.source_page || "" })),
        rule, how !== "flat");
    closeDialog("foldersDialog");
    location.hash = "#downloads";
});

// ── cURL ──

$("openCurl").addEventListener("click", () => { $("curlInput").value = ""; openDialog("curlDialog"); });
$("curlForm").addEventListener("submit", (e) => {
    e.preventDefault();
    const command = $("curlInput").value.trim();
    if (!command) { $("curlInput").focus(); return; }
    closeDialog("curlDialog");
    eel.import_curl(command);
});

eel.expose(curl_import_success);
function curl_import_success(url, headers) {
    toast(`Started with ${many(headers, "header")} from the command`);
    location.hash = "#downloads";
}
