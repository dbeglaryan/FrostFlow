// ── State ──
const downloads = new Map();
let currentTab = "downloads";
let peakSpeed = 0;
let clipboardMonitorActive = false;
let clipboardInterval = null;
let lastClipboardUrl = "";

// ── Scanner State ──
let scannedResources = [];
let currentFilter = "all";
let currentSearch = "";
let currentSort = "name";

// ── Crawler State ──
let crawledPages = [];
let crawlerSearch = "";
let _pendingDownloadResources = [];

// ── Playlist State ──
let playlistVideos = [];

// ── Session Stats ──
const sessionStart = Date.now();
let sessionTotalBytes = 0;
let sessionCompletedCount = 0;
let globalSpeedHistory = [];
let selectedDownloadId = null;

// ── Download Filter State ──
let downloadFilterStatus = "all";
let downloadSearchQuery = "";

// ── Scheduler State ──
let scheduledDownloads = [];
let schedulerCountdownInterval = null;

// ── Queue Panel State ──
let queuePanelOpen = false;

// ── Animated Number Targets ──
const animatedValues = new Map();

// ── Sound (Web Audio API) ──
const NOTIFICATION_SOUNDS = {
    chime: function() {
        // Original chime — two-tone ascending
        const ctx = new (window.AudioContext || window.webkitAudioContext)();
        const osc = ctx.createOscillator();
        const gain = ctx.createGain();
        osc.connect(gain);
        gain.connect(ctx.destination);
        osc.frequency.setValueAtTime(523, ctx.currentTime); // C5
        osc.frequency.setValueAtTime(659, ctx.currentTime + 0.15); // E5
        gain.gain.setValueAtTime(0.3, ctx.currentTime);
        gain.gain.exponentialRampToValueAtTime(0.01, ctx.currentTime + 0.4);
        osc.start(ctx.currentTime);
        osc.stop(ctx.currentTime + 0.4);
    },
    bell: function() {
        const ctx = new (window.AudioContext || window.webkitAudioContext)();
        const osc = ctx.createOscillator();
        const gain = ctx.createGain();
        osc.connect(gain);
        gain.connect(ctx.destination);
        osc.type = 'sine';
        osc.frequency.setValueAtTime(880, ctx.currentTime); // A5
        gain.gain.setValueAtTime(0.4, ctx.currentTime);
        gain.gain.exponentialRampToValueAtTime(0.01, ctx.currentTime + 0.6);
        osc.start(ctx.currentTime);
        osc.stop(ctx.currentTime + 0.6);
    },
    success: function() {
        const ctx = new (window.AudioContext || window.webkitAudioContext)();
        [523, 659, 784].forEach((freq, i) => {
            const osc = ctx.createOscillator();
            const gain = ctx.createGain();
            osc.connect(gain);
            gain.connect(ctx.destination);
            osc.frequency.value = freq;
            gain.gain.setValueAtTime(0.2, ctx.currentTime + i * 0.12);
            gain.gain.exponentialRampToValueAtTime(0.01, ctx.currentTime + i * 0.12 + 0.3);
            osc.start(ctx.currentTime + i * 0.12);
            osc.stop(ctx.currentTime + i * 0.12 + 0.3);
        });
    },
};

function playNotificationSound() {
    const soundType = localStorage.getItem('frostflow-sound-type') || 'chime';
    if (soundType === 'none') return;
    try {
        const player = NOTIFICATION_SOUNDS[soundType];
        if (player) player();
    } catch (e) {}
}

function playChime() {
    playNotificationSound();
}

function previewSound() {
    const sel = document.getElementById("settSoundType");
    const type = sel ? sel.value : "chime";
    if (type !== 'none' && NOTIFICATION_SOUNDS[type]) {
        NOTIFICATION_SOUNDS[type]();
    }
}

// ── Download Control ──

// Only the Download button and Enter pass useHeaders. Clipboard, drop, history
// and scheduled starts must never send headers typed for another site.
function startDownload(useHeaders = false) {
    const input = document.getElementById("urlInput");
    const rawText = input.value.trim();
    if (!rawText) return;

    // Detect multiple URLs (newline separated)
    const lines = rawText.split(/[\n\r]+/).map(l => l.trim()).filter(l => l && !l.startsWith('#'));

    if (lines.length > 1) {
        // Multiple URLs detected — show batch modal
        if (useHeaders && Object.keys(getCustomHeaders()).length > 0) {
            clearCustomHeaders();  // or they would go out with the next link, maybe to another site
            showToast("Custom headers work with a single link only, so they were cleared", "warning");
        }
        showBatchModal(lines);
        return;
    }

    // Single URL — proceed as normal
    input.value = "";
    updateUrlHelper();
    const headers = useHeaders ? getCustomHeaders() : {};
    const hasHeaders = Object.keys(headers).length > 0;
    eel.trigger_download(rawText, hasHeaders ? headers : null);
    if (hasHeaders) {
        clearCustomHeaders();
        showToast("Custom headers go with this download only and were cleared", "info");
    }
}

// ── Download Type Icons ──

function getTypeIcon(filename) {
    const ext = (filename || "").split(".").pop().toLowerCase();
    const videoExts = ["mp4","webm","mkv","avi","mov","flv","wmv","m4v","3gp"];
    const audioExts = ["mp3","m4a","wav","flac","ogg","aac","wma","opus"];
    const imageExts = ["jpg","jpeg","png","gif","webp","svg","bmp","ico","tiff"];
    const docExts = ["pdf","doc","docx","xls","xlsx","ppt","pptx","txt","csv","epub"];
    const archiveExts = ["zip","rar","7z","tar","gz","bz2","xz","dmg","iso"];

    if (videoExts.includes(ext)) return '<svg class="w-4 h-4 text-blue-400 flex-shrink-0" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M15 10l4.553-2.276A1 1 0 0121 8.618v6.764a1 1 0 01-1.447.894L15 14M5 18h8a2 2 0 002-2V8a2 2 0 00-2-2H5a2 2 0 00-2 2v8a2 2 0 002 2z"/></svg>';
    if (audioExts.includes(ext)) return '<svg class="w-4 h-4 text-pink-400 flex-shrink-0" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 19V6l12-3v13M9 19c0 1.105-1.343 2-3 2s-3-.895-3-2 1.343-2 3-2 3 .895 3 2zm12-3c0 1.105-1.343 2-3 2s-3-.895-3-2 1.343-2 3-2 3 .895 3 2zM9 10l12-3"/></svg>';
    if (imageExts.includes(ext)) return '<svg class="w-4 h-4 text-purple-400 flex-shrink-0" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 16l4.586-4.586a2 2 0 012.828 0L16 16m-2-2l1.586-1.586a2 2 0 012.828 0L20 14m-6-6h.01M6 20h12a2 2 0 002-2V6a2 2 0 00-2-2H6a2 2 0 00-2 2v12a2 2 0 002 2z"/></svg>';
    if (docExts.includes(ext)) return '<svg class="w-4 h-4 text-yellow-400 flex-shrink-0" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z"/></svg>';
    if (archiveExts.includes(ext)) return '<svg class="w-4 h-4 text-orange-400 flex-shrink-0" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M5 8h14M5 8a2 2 0 110-4h14a2 2 0 110 4M5 8v10a2 2 0 002 2h10a2 2 0 002-2V8m-9 4h4"/></svg>';
    return '<svg class="w-4 h-4 text-gray-500 flex-shrink-0" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M7 21h10a2 2 0 002-2V9.414a1 1 0 00-.293-.707l-5.414-5.414A1 1 0 0012.586 3H7a2 2 0 00-2 2v14a2 2 0 002 2z"/></svg>';
}

// ── Exposed to Python ──

eel.expose(add_download_card);
function add_download_card(downloadId, filename, url, fileSize, canPause = true) {
    const container = document.getElementById("downloadsContainer");
    document.getElementById("emptyState").classList.add("hidden");

    // If card already exists, update it instead of creating duplicate
    const existing = document.getElementById(`dl-${downloadId}`);
    if (existing) {
        const nameEl = existing.querySelector(".dl-filename");
        if (nameEl) { nameEl.textContent = filename; nameEl.title = filename; }
        const sizeEl = document.getElementById(`size-${downloadId}`);
        if (sizeEl && fileSize > 0) sizeEl.textContent = formatSize(fileSize);
        return;
    }

    const sizeText = fileSize > 0 ? formatSize(fileSize) : "";
    const typeIcon = getTypeIcon(filename);

    const card = document.createElement("div");
    card.id = `dl-${downloadId}`;
    card.className = "glass-card rounded-xl p-4 fade-in";
    card.setAttribute("data-status", "downloading");
    card.setAttribute("data-filename", filename.toLowerCase());
    card.oncontextmenu = (e) => { e.preventDefault(); showContextMenu(e, downloadId); };
    card.onclick = () => { selectDownloadCard(downloadId); };
    card.innerHTML = `
        <div class="flex items-start justify-between mb-3">
            <div class="flex items-center gap-3 min-w-0 flex-1">
                <div class="status-dot active flex-shrink-0" id="dot-${downloadId}"></div>
                ${typeIcon}
                <div class="min-w-0 flex-1">
                    <p class="text-sm font-medium truncate dl-filename" title="${escapeHtml(filename)}">${escapeHtml(filename)}</p>
                    <p class="text-[11px] text-gray-500 truncate mt-0.5" title="${escapeHtml(url)}">${escapeHtml(url)}</p>
                </div>
            </div>
            <div class="flex items-center gap-2 flex-shrink-0 ml-3">
                <button onclick="event.stopPropagation();pauseDownload('${downloadId}')" class="p-1.5 rounded-lg hover:bg-white/5 transition-colors" title="Pause" id="pauseBtn-${downloadId}"${canPause ? "" : ' style="display:none"'}>
                    <svg class="w-4 h-4 text-gray-400" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M10 9v6m4-6v6m7-3a9 9 0 11-18 0 9 9 0 0118 0z"/></svg>
                </button>
                <button onclick="event.stopPropagation();cancelDownload('${downloadId}')" class="p-1.5 rounded-lg hover:bg-white/5 transition-colors" title="Cancel" id="cancelBtn-${downloadId}">
                    <svg class="w-4 h-4 text-gray-400" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M6 18L18 6M6 6l12 12"/></svg>
                </button>
            </div>
        </div>

        <div class="flex items-center gap-3 mb-2">
            <div class="flex-1">
                <div class="progress-track rounded-full h-2 overflow-hidden">
                    <div class="progress-bar h-full rounded-full" id="bar-${downloadId}" style="width: 0%"></div>
                </div>
            </div>
            <span class="text-xs font-medium stat-value text-omni-400 w-10 text-right" id="pct-${downloadId}">0%</span>
        </div>

        <div class="chunk-viz mb-2" id="chunks-${downloadId}"></div>

        <div class="speed-graph mb-2 rounded-lg overflow-hidden bg-surface-900/40 border border-white/5">
            <canvas id="graph-${downloadId}" width="300" height="40"></canvas>
        </div>

        <div class="flex items-center justify-between text-[11px] text-gray-500">
            <div class="flex items-center gap-4">
                <span class="flex items-center gap-1">
                    <svg class="w-3 h-3" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M13 17h8m0 0V9m0 8l-8-8-4 4-6-6"/></svg>
                    <span id="speed-${downloadId}" class="stat-value font-medium text-gray-400">--</span>
                </span>
                <span class="flex items-center gap-1">
                    <svg class="w-3 h-3" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 8v4l3 3m6-3a9 9 0 11-18 0 9 9 0 0118 0z"/></svg>
                    <span id="eta-${downloadId}" class="stat-value">--:--</span>
                </span>
                <span id="conns-${downloadId}" class="text-gray-600"></span>
            </div>
            <div class="flex items-center gap-2">
                <span id="actions-${downloadId}"></span>
                <span id="size-${downloadId}" class="text-gray-500">${sizeText}</span>
                <span id="status-${downloadId}" class="font-medium text-omni-400">Downloading</span>
            </div>
        </div>
    `;

    container.insertBefore(card, container.firstChild);

    downloads.set(downloadId, {
        filename, url, fileSize, canPause,
        percent: 0, speed: 0, status: "downloading",
        speedHistory: [],
        lastDownloaded: 0
    });

    updateQueuePanel();
    updateDownloadsTabBadge();
}

eel.expose(update_progress);
function update_progress(data) {
    const id = data.download_id;
    if (!id) return;

    const dl = downloads.get(id);
    // A late tick must not bring a stopped card back to life
    if (dl && data.status === "downloading") {
        if (dl.stopping || ["completed", "cancelled", "error"].includes(dl.status)) return;
        if (dl.status !== "downloading") setCardRunning(id);
    }
    if (dl) {
        dl.percent = data.percent;
        dl.speed = data.speed || 0;
        dl.status = data.status;

        // Track bytes for session total
        if (data.downloaded && data.downloaded > (dl.lastDownloaded || 0)) {
            if (!_restoringJobs) sessionTotalBytes += (data.downloaded - (dl.lastDownloaded || 0));
            dl.lastDownloaded = data.downloaded;
        }

        // Track speed history for sparkline (last 30 samples)
        dl.speedHistory.push(dl.speed);
        if (dl.speedHistory.length > 30) dl.speedHistory.shift();
        drawSparkline(id, dl.speedHistory);

        // Track peak speed
        if (dl.speed > peakSpeed) {
            peakSpeed = dl.speed;
        }
    }

    const bar = document.getElementById(`bar-${id}`);
    if (bar) bar.style.width = `${Math.min(data.percent, 100)}%`;

    const pct = document.getElementById(`pct-${id}`);
    if (pct) pct.textContent = `${Math.round(Math.min(data.percent, 100))}%`;

    const speed = document.getElementById(`speed-${id}`);
    if (speed && data.speed_formatted) speed.textContent = data.speed_formatted;

    const eta = document.getElementById(`eta-${id}`);
    if (eta) eta.textContent = data.eta_formatted || "--:--";

    const conns = document.getElementById(`conns-${id}`);
    if (conns && data.connections !== undefined) {
        conns.textContent = data.connections > 0 ? `${data.connections} conns` : "";
    }

    const size = document.getElementById(`size-${id}`);
    if (size && data.file_size > 0) {
        size.textContent = `${formatSize(data.downloaded || 0)} / ${formatSize(data.file_size)}`;
    }

    if (data.chunk_states) updateChunkViz(id, data.chunk_states);

    updateGlobalStats();
}

const PAUSE_ICON = '<svg class="w-4 h-4 text-gray-400" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M10 9v6m4-6v6m7-3a9 9 0 11-18 0 9 9 0 0118 0z"/></svg>';

// A finished or cancelled card has nothing left to pause or cancel
function hideCardButtons(id) {
    for (const prefix of ["pauseBtn", "cancelBtn"]) {
        const button = document.getElementById(`${prefix}-${id}`);
        if (button) button.style.display = "none";
    }
}

// Put a card into the running or queued look, from whatever state it was in
function setCardRunning(id, label = "Downloading", state = "downloading") {
    const set = (prefix, fn) => { const el = document.getElementById(`${prefix}-${id}`); if (el) fn(el); };
    set("dl", el => { el.style.opacity = ""; el.setAttribute("data-status", state); });
    set("dot", el => { el.className = `status-dot ${state === "queued" ? "queued" : "active"} flex-shrink-0`; });
    set("status", el => { el.textContent = label; el.className = "font-medium text-omni-400"; el.title = ""; });
    set("bar", el => { el.style.animation = ""; el.style.background = ""; });
    set("actions", el => { el.innerHTML = ""; });
    const dl = downloads.get(id);
    set("cancelBtn", el => { el.style.display = ""; });
    set("pauseBtn", el => {
        el.style.display = dl && dl.canPause ? "" : "none";
        el.title = "Pause";
        el.onclick = (e) => { e.stopPropagation(); pauseDownload(id); };
        el.innerHTML = PAUSE_ICON;
    });
    if (dl) { dl.status = state; dl.stopping = false; }
}

eel.expose(download_running);
function download_running(id) {
    setCardRunning(id);
    updateGlobalStats();
    updateQueuePanel();
    updateDownloadsTabBadge();
}

eel.expose(download_queued);
function download_queued(id) {
    setCardRunning(id, "Queued", "queued");
    updateGlobalStats();
    updateQueuePanel();
}

eel.expose(download_cancelled);
function download_cancelled(id) {
    const card = document.getElementById(`dl-${id}`);
    if (card) { card.style.opacity = "0.4"; card.setAttribute("data-status", "cancelled"); }
    const status = document.getElementById(`status-${id}`);
    if (status) status.textContent = "Cancelled";
    const speed = document.getElementById(`speed-${id}`);
    if (speed) speed.textContent = "--";
    hideCardButtons(id);
    const dl = downloads.get(id);
    if (dl) { dl.status = "cancelled"; dl.stopping = false; dl.speed = 0; }
    updateGlobalStats();
    updateQueuePanel();
}

eel.expose(download_completed);
function download_completed(downloadId, filename, hash, size) {
    const dot = document.getElementById(`dot-${downloadId}`);
    if (dot) dot.className = "status-dot completed flex-shrink-0";

    const card = document.getElementById(`dl-${downloadId}`);
    if (card) card.setAttribute("data-status", "completed");

    const status = document.getElementById(`status-${downloadId}`);
    if (status) { status.textContent = "Completed"; status.className = "font-medium text-green-400"; }

    const bar = document.getElementById(`bar-${downloadId}`);
    if (bar) { bar.style.width = "100%"; bar.style.animation = "none"; bar.style.background = "#22c55e"; }

    const pct = document.getElementById(`pct-${downloadId}`);
    if (pct) { pct.textContent = "100%"; pct.className = "text-xs font-medium stat-value text-green-400 w-10 text-right"; }

    const speed = document.getElementById(`speed-${downloadId}`);
    if (speed) speed.textContent = "Done";

    const eta = document.getElementById(`eta-${downloadId}`);
    if (eta) eta.textContent = "";

    hideCardButtons(downloadId);
    const sizeEl = document.getElementById(`size-${downloadId}`);
    if (sizeEl) sizeEl.textContent = size > 0 ? formatSize(size) : "";

    // Update filename if provided
    if (filename) {
        const nameEl = document.querySelector(`#dl-${downloadId} .dl-filename`);
        if (nameEl) { nameEl.textContent = filename; nameEl.title = filename; }
        if (card) card.setAttribute("data-filename", filename.toLowerCase());
    }

    // Show file hash if available
    if (hash) {
        const cardEl = document.getElementById(`dl-${downloadId}`);
        if (cardEl) {
            const nameContainer = cardEl.querySelector(".dl-filename")?.parentElement;
            if (nameContainer && !cardEl.querySelector(".dl-hash")) {
                const hashEl = document.createElement("p");
                hashEl.className = "dl-hash text-[10px] text-gray-600 font-mono truncate mt-0.5";
                hashEl.title = hash;
                hashEl.textContent = `SHA-256: ${hash}`;
                nameContainer.appendChild(hashEl);
            }
        }
    }

    showCompressButton(downloadId);

    const dl = downloads.get(downloadId);
    if (dl) {
        dl.status = "completed";
        dl.stopping = false;
        dl.filename = filename || dl.filename;
    }

    sessionCompletedCount++;

    if (!_restoringJobs) {
        showToast(`${filename || "File"} downloaded successfully`, "success");
        playChime();
    }

    updateGlobalStats();
    updateQueuePanel();
    updateDownloadsTabBadge();
    updateHistoryBadge();
    applyDownloadFilters();
}

eel.expose(download_error);
function download_error(downloadId, errorMsg, kind) {
    const dot = document.getElementById(`dot-${downloadId}`);
    if (dot) dot.className = "status-dot error flex-shrink-0";

    const card = document.getElementById(`dl-${downloadId}`);
    if (card) card.setAttribute("data-status", "failed");

    const status = document.getElementById(`status-${downloadId}`);
    if (status) {
        status.textContent = "Failed";
        status.className = "font-medium text-red-400";
        status.title = errorMsg;
    }

    const bar = document.getElementById(`bar-${downloadId}`);
    if (bar) { bar.style.animation = "none"; bar.style.background = "#ef4444"; }

    const speed = document.getElementById(`speed-${downloadId}`);
    if (speed) speed.textContent = errorMsg.length > 40 ? "Error" : errorMsg;

    // Show retry + copy error buttons
    const actionsEl = document.getElementById(`actions-${downloadId}`);
    if (actionsEl) {
        const dl = downloads.get(downloadId);
        const dlUrl = dl ? dl.url : "";
        const saveAnyway = kind === "web_page"
            ? `<button onclick="event.stopPropagation();retryDownload('${downloadId}', true)" class="retry-btn" title="Save the web page the site sent">Save anyway</button>`
            : "";
        actionsEl.innerHTML = `${saveAnyway}
            <button onclick="event.stopPropagation();retryDownload('${downloadId}')" class="retry-btn" title="Retry download">
                <svg class="w-3 h-3" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15"/></svg>
                Retry
            </button>
            <button data-copy-error class="p-1 rounded hover:bg-white/5 text-gray-500" title="Copy error">
                <svg class="w-3 h-3" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M8 16H6a2 2 0 01-2-2V6a2 2 0 012-2h8a2 2 0 012 2v2m-6 12h8a2 2 0 002-2v-8a2 2 0 00-2-2h-8a2 2 0 00-2 2v8a2 2 0 002 2z"/></svg>
            </button>`;
        actionsEl.querySelector("[data-copy-error]").addEventListener("click", (e) => {
            e.stopPropagation();
            copyToClipboard(errorMsg);
        });
    }

    const dl = downloads.get(downloadId);
    if (dl) { dl.status = "error"; dl.stopping = false; dl.speed = 0; }

    updateGlobalStats();
    updateQueuePanel();
    if (!_restoringJobs) showToast(errorMsg, "error");
    applyDownloadFilters();
}

eel.expose(download_paused);
function download_paused(downloadId) {
    const dot = document.getElementById(`dot-${downloadId}`);
    if (dot) dot.className = "status-dot paused flex-shrink-0";

    const card = document.getElementById(`dl-${downloadId}`);
    if (card) card.setAttribute("data-status", "paused");

    const status = document.getElementById(`status-${downloadId}`);
    if (status) { status.textContent = "Paused"; status.className = "font-medium text-yellow-400"; }

    const bar = document.getElementById(`bar-${downloadId}`);
    if (bar) bar.style.animation = "none";

    // Swap pause button to resume/play button
    const pauseBtn = document.getElementById(`pauseBtn-${downloadId}`);
    if (pauseBtn) {
        pauseBtn.style.display = "";
        pauseBtn.onclick = function() { resumeDownload(downloadId); };
        pauseBtn.title = "Resume";
        pauseBtn.innerHTML = '<svg class="w-4 h-4 text-green-400" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M14.752 11.168l-3.197-2.132A1 1 0 0010 9.87v4.263a1 1 0 001.555.832l3.197-2.132a1 1 0 000-1.664z"/><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M21 12a9 9 0 11-18 0 9 9 0 0118 0z"/></svg>';
    }

    const dl = downloads.get(downloadId);
    if (dl) { dl.status = "paused"; dl.stopping = false; dl.speed = 0; }

    updateGlobalStats();
    updateQueuePanel();
}

// ── Format / Quality Picker ──

// Several links can ask at once. They wait here and are shown one after the other.
let _formatQueue = [];

eel.expose(show_format_picker);
function show_format_picker(...picker) {
    _formatQueue.push(picker);
    if (_formatQueue.length === 1) renderFormatPicker(...picker);
    updateFormatCount();
}

function updateFormatCount() {
    const waiting = _formatQueue.length - 1;
    const box = document.getElementById("fmtApplyAllBox");
    if (!box) return;
    box.classList.toggle("hidden", waiting < 1);
    document.getElementById("fmtApplyAllText").textContent =
        `Use this choice for ${waiting} more waiting link${waiting === 1 ? "" : "s"}`;
}

// Run start(url) for the shown link, and for the waiting ones if asked. Then show the next.
function answerFormatPicker(start) {
    const all = document.getElementById("fmtApplyAll")?.checked;
    const answered = _formatQueue.splice(0, all ? _formatQueue.length : 1);
    answered.forEach(([url]) => start(url));
    nextFormatPicker();
}

function nextFormatPicker() {
    if (_formatQueue.length > 0) {
        renderFormatPicker(..._formatQueue[0]);
        updateFormatCount();
    } else {
        document.getElementById("formatModal").classList.add("hidden");
    }
}

function renderFormatPicker(url, title, thumbnail, duration, formats) {

    document.getElementById("fmtTitle").textContent = title;

    const thumb = document.getElementById("fmtThumbnail");
    if (thumbnail) {
        thumb.src = thumbnail;
        thumb.classList.remove("hidden");
    } else {
        thumb.classList.add("hidden");
    }

    const dur = document.getElementById("fmtDuration");
    if (duration > 0) {
        const h = Math.floor(duration / 3600);
        const m = Math.floor((duration % 3600) / 60);
        const s = Math.floor(duration % 60);
        dur.textContent = h > 0 ? `${h}h ${m}m ${s}s` : `${m}m ${s}s`;
    } else {
        dur.textContent = "";
    }

    // Add subtitle and audio extraction options before format list
    const subtitleHtml = `
    <div class="flex items-center justify-between glass-card rounded-lg p-2.5 mb-3">
        <div class="flex items-center gap-2">
            <svg class="w-4 h-4 text-yellow-400" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M7 8h10M7 12h4m1 8l-4-4H5a2 2 0 01-2-2V6a2 2 0 012-2h14a2 2 0 012 2v8a2 2 0 01-2 2h-3l-4 4z"/></svg>
            <span class="text-xs font-medium text-gray-300">Download Subtitles</span>
        </div>
        <div class="flex items-center gap-2">
            <select id="fmtSubLang" class="bg-surface-900/80 border border-white/5 rounded px-2 py-1 text-[10px] focus:outline-none">
                <option value="en">English</option>
                <option value="es">Spanish</option>
                <option value="fr">French</option>
                <option value="de">German</option>
                <option value="pt">Portuguese</option>
                <option value="ar">Arabic</option>
                <option value="ja">Japanese</option>
                <option value="ko">Korean</option>
                <option value="zh">Chinese</option>
                <option value="hi">Hindi</option>
                <option value="ru">Russian</option>
            </select>
            <label class="relative inline-flex items-center cursor-pointer">
                <input type="checkbox" id="fmtSubEnabled" class="sr-only peer">
                <div class="w-8 h-4 bg-surface-900 rounded-full peer peer-checked:bg-yellow-500 transition-colors after:content-[''] after:absolute after:top-0.5 after:left-0.5 after:bg-white after:rounded-full after:h-3 after:w-3 after:transition-all peer-checked:after:translate-x-4"></div>
            </label>
        </div>
    </div>`;

    const audioExtractHtml = `
    <div class="flex items-center justify-between glass-card rounded-lg p-2.5 mb-3">
        <div class="flex items-center gap-2">
            <svg class="w-4 h-4 text-pink-400" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 19V6l12-3v13M9 19c0 1.105-1.343 2-3 2s-3-.895-3-2 1.343-2 3-2 3 .895 3 2zm12-3c0 1.105-1.343 2-3 2s-3-.895-3-2 1.343-2 3-2 3 .895 3 2zM9 10l12-3"/></svg>
            <span class="text-xs font-medium text-gray-300">Extract Audio Only</span>
        </div>
        <button onclick="extractAudioFromPicker()" class="text-xs text-pink-400 hover:text-pink-300 font-medium px-3 py-1 rounded-lg border border-pink-500/20 hover:bg-pink-500/10 transition-all">
            Extract MP3
        </button>
    </div>`;

    const transcriptHtml = `
    <div class="glass-card rounded-lg p-2.5 mb-3">
        <div class="flex items-center gap-2 mb-2">
            <svg class="w-4 h-4 text-cyan-400" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z"/></svg>
            <span class="text-xs font-medium text-gray-300">Download Transcript</span>
        </div>
        <div class="flex items-center gap-2">
            <select id="fmtTranscriptLang" class="bg-surface-900/80 border border-white/5 rounded px-2 py-1 text-[10px] focus:outline-none flex-shrink-0">
                <option value="en">English</option>
                <option value="es">Spanish</option>
                <option value="fr">French</option>
                <option value="de">German</option>
                <option value="pt">Portuguese</option>
                <option value="ar">Arabic</option>
                <option value="ja">Japanese</option>
                <option value="ko">Korean</option>
                <option value="zh">Chinese</option>
                <option value="hi">Hindi</option>
                <option value="ru">Russian</option>
            </select>
            <button onclick="downloadTranscript('srt')" class="text-[10px] text-cyan-400 hover:text-cyan-300 font-medium px-2 py-1 rounded-lg border border-cyan-500/20 hover:bg-cyan-500/10 transition-all">SRT</button>
            <button onclick="downloadTranscript('txt')" class="text-[10px] text-cyan-400 hover:text-cyan-300 font-medium px-2 py-1 rounded-lg border border-cyan-500/20 hover:bg-cyan-500/10 transition-all">TXT</button>
            <button onclick="downloadTranscript('json')" class="text-[10px] text-cyan-400 hover:text-cyan-300 font-medium px-2 py-1 rounded-lg border border-cyan-500/20 hover:bg-cyan-500/10 transition-all">JSON</button>
        </div>
    </div>`;

    const list = document.getElementById("formatList");
    const applyAllHtml = `
    <label id="fmtApplyAllBox" class="hidden flex items-center gap-2 glass-card rounded-lg p-2.5 mb-3 text-xs cursor-pointer">
        <input type="checkbox" id="fmtApplyAll" class="w-4 h-4 rounded">
        <span id="fmtApplyAllText"></span>
    </label>`;
    list.innerHTML = applyAllHtml + subtitleHtml + audioExtractHtml + transcriptHtml + formats.map(f => {
        const isTurbo = f.format_id === "bestvideo+bestaudio/best";
        const isRecommended = f.format_id === "best";
        const isAudio = !f.has_video && f.has_audio;
        const isVideoOnly = f.has_video && !f.has_audio;

        let badge = "";
        if (isTurbo) badge = `<span class="px-1.5 py-0.5 rounded text-[10px] font-bold bg-omni-500/20 text-omni-400">TURBO</span>`;
        else if (isRecommended) badge = `<span class="px-1.5 py-0.5 rounded text-[10px] font-bold bg-green-500/20 text-green-400">FAST</span>`;
        else if (isAudio) badge = `<span class="px-1.5 py-0.5 rounded text-[10px] font-medium bg-purple-500/20 text-purple-400">AUDIO</span>`;
        else if (isVideoOnly) badge = `<span class="px-1.5 py-0.5 rounded text-[10px] font-medium bg-yellow-500/20 text-yellow-400">VIDEO ONLY</span>`;

        return `
            <button onclick="selectFormat('${f.format_id}')"
                class="w-full text-left glass-card rounded-lg p-3 flex items-center justify-between group
                       hover:border-omni-500/30 transition-all ${isRecommended ? 'border-omni-500/20' : ''}">
                <div class="flex items-center gap-3">
                    <div class="w-8 h-8 rounded-md bg-surface-900 flex items-center justify-center text-xs font-bold
                                ${isRecommended ? 'text-omni-400' : 'text-gray-400'}">
                        ${isAudio ? '&#9834;' : f.resolution === 'best' ? '&#9733;' : (f.height ? f.height + 'p' : '?')}
                    </div>
                    <div>
                        <p class="text-sm font-medium">${escapeHtml(f.label)}</p>
                        <p class="text-[11px] text-gray-500 mt-0.5">
                            ${f.ext.toUpperCase()}
                            ${f.fps ? ` &middot; ${f.fps}fps` : ''}
                            ${f.filesize_formatted !== 'auto' && f.filesize_formatted !== '~' ? ` &middot; ${f.filesize_formatted}` : ''}
                        </p>
                    </div>
                </div>
                <div class="flex items-center gap-2">
                    ${badge}
                    <svg class="w-4 h-4 text-gray-600 group-hover:text-omni-400 transition-colors" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                        <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 16v1a3 3 0 003 3h10a3 3 0 003-3v-1m-4-4l-4 4m0 0l-4-4m4 4V4"/>
                    </svg>
                </div>
            </button>
        `;
    }).join("");

    document.getElementById("formatModal").classList.remove("hidden");
}

function selectFormat(formatId) {
    const subEnabled = document.getElementById("fmtSubEnabled")?.checked || false;
    const subLang = document.getElementById("fmtSubLang")?.value || "en";
    if (subEnabled) eel.set_subtitle_prefs(true, subLang, true);
    else eel.set_subtitle_prefs(false);
    answerFormatPicker(url => eel.start_video_download(url, formatId));
}

function extractAudioFromPicker() {
    answerFormatPicker(url => eel.extract_audio(url, "mp3"));
}

function downloadTranscript(outputFormat) {
    const lang = document.getElementById("fmtTranscriptLang")?.value || "en";
    answerFormatPicker(url => eel.download_transcript(url, lang, outputFormat));
}

eel.expose(close_format_picker);
function close_format_picker() {
    answerFormatPicker(() => {});  // skip this link, or all of them if ticked
}

// Keep the non-eel version for internal use
function closeFormatPicker() { close_format_picker(); }

// ── Social Media Action Picker ──
let _socialQueue = [];

eel.expose(show_social_action_picker);
function show_social_action_picker(url) {
    _socialQueue.push(url);
    renderSocialPicker();
}

function renderSocialPicker() {
    const modal = document.getElementById("socialActionModal");
    modal.classList.toggle("hidden", _socialQueue.length === 0);
    if (_socialQueue.length === 0) return;
    const urlEl = document.getElementById("socialActionUrl");
    urlEl.textContent = _socialQueue[0];
    urlEl.title = _socialQueue[0];
    const waiting = _socialQueue.length - 1;
    document.getElementById("socialApplyAllBox").classList.toggle("hidden", waiting < 1);
    document.getElementById("socialApplyAllText").textContent =
        `Use this choice for ${waiting} more waiting link${waiting === 1 ? "" : "s"}`;
}

function answerSocialPicker(start) {
    const box = document.getElementById("socialApplyAll");
    const urls = _socialQueue.splice(0, box.checked ? _socialQueue.length : 1);
    if (_socialQueue.length === 0) box.checked = false;
    urls.forEach(start);
    renderSocialPicker();
}

function closeSocialActionPicker() { answerSocialPicker(() => {}); }

function socialDownloadVideo() {
    answerSocialPicker(url => eel.social_download_video(url));
}

function socialExtractAudio() {
    const fmt = document.getElementById("socialAudioFormat")?.value || "mp3";
    answerSocialPicker(url => eel.social_extract_audio(url, fmt));
}

// ── Duplicate Detection ──

eel.expose(duplicate_detected);
function duplicate_detected(url, filename, completedAt) {
    const date = completedAt ? new Date(completedAt * 1000).toLocaleDateString() : "unknown date";
    const msg = `"${filename}" was already downloaded on ${date}. Download again?`;
    if (confirm(msg)) {
        eel.trigger_download(url);
    }
}

// ── Toast Notifications ──

eel.expose(show_error);
function show_error(msg) {
    showToast(msg, "error");
}

function showToast(message, type = "info") {
    const container = document.getElementById("toastContainer");
    const toast = document.createElement("div");

    let iconSvg = "";
    if (type === "success") {
        iconSvg = `<svg class="w-4 h-4 flex-shrink-0" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M5 13l4 4L19 7"/></svg>`;
    } else if (type === "error") {
        iconSvg = `<svg class="w-4 h-4 flex-shrink-0" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 8v4m0 4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z"/></svg>`;
    } else if (type === "warning") {
        iconSvg = `<svg class="w-4 h-4 flex-shrink-0" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 9v2m0 4h.01m-6.938 4h13.856c1.54 0 2.502-1.667 1.732-2.5L13.732 4c-.77-.833-1.964-.833-2.732 0L4.082 16.5c-.77.833.192 2.5 1.732 2.5z"/></svg>`;
    } else {
        iconSvg = `<svg class="w-4 h-4 flex-shrink-0" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M13 16h-1v-4h-1m1-4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z"/></svg>`;
    }

    toast.className = `toast toast-${type}`;
    toast.innerHTML = `${iconSvg}<span>${escapeHtml(message)}</span>`;
    container.appendChild(toast);

    // Limit visible toasts to 5
    while (container.children.length > 5) {
        container.removeChild(container.firstChild);
    }

    setTimeout(() => {
        toast.style.opacity = "0";
        toast.style.transform = "translateX(24px)";
        toast.style.transition = "all 0.3s ease";
        setTimeout(() => toast.remove(), 300);
    }, 4000);
}

// ── Settings ──

eel.expose(load_settings);
function load_settings(settings) {
    document.getElementById("settDownloadDir").value = settings.download_dir || "";
    document.getElementById("settMaxConns").value = settings.max_connections_per_download || 32;
    document.getElementById("settConcurrent").value = settings.max_concurrent_downloads || 5;
    document.getElementById("settBandwidth").value = (settings.bandwidth_limit || 0) / 1024;
    document.getElementById("settCategorize").checked = settings.auto_categorize !== false;
    document.getElementById("settChecksum").checked = settings.checksum_verify !== false;
    document.getElementById("settAutoRetry").checked = !!settings.auto_retry;
    const soundType = localStorage.getItem('frostflow-sound-type') || 'chime';
    const soundSel = document.getElementById("settSoundType");
    if (soundSel) soundSel.value = soundType;
    document.getElementById("settAutoCompress").checked = !!settings.auto_compress;
    const cookieEl = document.getElementById("settCookieFile");
    if (cookieEl) cookieEl.value = settings.cookie_file || "";
    document.getElementById("settBrowserCookies").checked = !!settings.read_browser_cookies;
    const webhookEl = document.getElementById("settWebhookUrl");
    if (webhookEl) webhookEl.value = settings.webhook_url || "";
    const compressEl = document.getElementById("settCompressQuality");
    if (compressEl) compressEl.value = settings.compress_quality || "medium";
    const subtitleEl = document.getElementById("settSubtitleLang");
    if (subtitleEl) subtitleEl.value = settings.subtitle_lang || "none";
    const ffmpegEl = document.getElementById("settFfmpegPath");
    if (ffmpegEl) ffmpegEl.value = settings.ffmpeg_path || "";
}

eel.expose(load_history);
function load_history(entries) {
    const container = document.getElementById("historyContainer");
    const empty = document.getElementById("historyEmpty");

    if (!entries || entries.length === 0) {
        empty.classList.remove("hidden");
        container.innerHTML = "";
        return;
    }

    empty.classList.add("hidden");
    container.innerHTML = entries.map(entry => `
        <div class="glass-card rounded-lg p-3 flex items-center justify-between">
            <div class="min-w-0 flex-1">
                <p class="text-sm truncate">${escapeHtml(entry.filename)}</p>
                <p class="text-[11px] text-gray-500 mt-0.5">
                    ${formatSize(entry.file_size || 0)} &middot;
                    ${formatSpeed(entry.avg_speed || 0)} avg &middot;
                    ${new Date((entry.completed_at || 0) * 1000).toLocaleDateString()}
                </p>
            </div>
            <button data-link-action="redownload" data-link="${escapeHtml(entry.url)}" class="p-1.5 rounded-lg hover:bg-white/5 text-gray-500 hover:text-omni-400 transition-colors" title="Download again">
                <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15"/></svg>
            </button>
        </div>
    `).join("");
}

// ── Statistics ──
function openStats() {
    document.getElementById("statsModal").classList.remove("hidden");
    eel.get_download_stats();
}
function closeStats() {
    document.getElementById("statsModal").classList.add("hidden");
}

eel.expose(show_download_stats);
function show_download_stats(stats) {
    document.getElementById("statTotalDownloads").textContent = stats.total_downloads || 0;
    document.getElementById("statTotalBytes").textContent = stats.total_bytes_formatted || "0 B";
    document.getElementById("statAvgSpeed").textContent = stats.avg_speed_formatted || "0 B/s";
    document.getElementById("statPeakSpeed").textContent = stats.peak_speed_formatted || "0 B/s";

    // Total time
    const totalSecs = stats.total_duration || 0;
    const hours = Math.floor(totalSecs / 3600);
    const mins = Math.floor((totalSecs % 3600) / 60);
    document.getElementById("statTotalTime").textContent = `Total download time: ${hours}h ${mins}m`;

    // Top domains
    const domainEl = document.getElementById("statTopDomains");
    const domains = stats.top_domains || [];
    if (domains.length > 0) {
        const maxCount = domains[0].count;
        domainEl.innerHTML = domains.map(d => {
            const pct = Math.round((d.count / maxCount) * 100);
            return `<div>
                <div class="flex items-center justify-between text-xs mb-0.5">
                    <span class="text-gray-300 truncate">${escapeHtml(d.domain)}</span>
                    <span class="text-gray-500 ml-2">${d.count}</span>
                </div>
                <div class="h-1.5 rounded-full bg-white/5 overflow-hidden">
                    <div class="h-full rounded-full bg-omni-500" style="width: ${pct}%"></div>
                </div>
            </div>`;
        }).join("");
    } else {
        domainEl.innerHTML = '<p class="text-xs text-gray-600">No data yet</p>';
    }

    // Activity chart (simple bar chart)
    const chartEl = document.getElementById("statActivityChart");
    const byDate = stats.by_date || [];
    if (byDate.length > 0) {
        const maxCount = Math.max(...byDate.map(d => d.count));
        chartEl.innerHTML = byDate.map(d => {
            const heightPct = maxCount > 0 ? Math.max(4, Math.round((d.count / maxCount) * 100)) : 4;
            return `<div class="flex-1 flex flex-col items-center gap-1">
                <div class="w-full rounded-t bg-omni-500/60 hover:bg-omni-400 transition-colors" style="height: ${heightPct}%" title="${d.date}: ${d.count} downloads"></div>
            </div>`;
        }).join("");
    } else {
        chartEl.innerHTML = '<p class="text-xs text-gray-600 flex items-center justify-center w-full">No data yet</p>';
    }
}

// ── UI Actions ──

// Python owns the state. These ask for a change and show that it was asked for.
// The final look comes back as download_paused, download_cancelled and so on.

function markStopping(id, label) {
    const dl = downloads.get(id);
    if (dl) dl.stopping = true;
    const status = document.getElementById(`status-${id}`);
    if (status) status.textContent = label;
}

function pauseDownload(id) {
    markStopping(id, "Pausing...");
    eel.pause_download(id);
}

function cancelDownload(id) {
    const dl = downloads.get(id);
    if (!dl || dl.status === "completed" || dl.status === "cancelled") return;  // nothing left to cancel
    markStopping(id, "Cancelling...");
    eel.cancel_download(id);
}

function resumeDownload(id) { eel.resume_download(id); }

// Same job, same id: Python still has its link, headers, format and folder
function retryDownload(id, allowWebPage = false) { eel.resume_download(id, allowWebPage); }

function redownload(url) {
    document.getElementById("urlInput").value = url;
    startDownload();
}

function selectDownloadCard(downloadId) {
    // Deselect previous
    if (selectedDownloadId) {
        const prev = document.getElementById(`dl-${selectedDownloadId}`);
        if (prev) prev.style.outline = "";
    }
    selectedDownloadId = downloadId;
    const card = document.getElementById(`dl-${downloadId}`);
    if (card) {
        card.style.outline = "1px solid rgba(0, 201, 201, 0.3)";
        card.style.outlineOffset = "-1px";
    }
}

function switchTab(tab) {
    currentTab = tab;
    document.querySelectorAll(".tab-btn").forEach(btn => {
        btn.classList.toggle("active", btn.dataset.tab === tab);
        btn.classList.toggle("text-gray-500", btn.dataset.tab !== tab);
    });
    document.getElementById("tab-downloads").classList.toggle("hidden", tab !== "downloads");
    document.getElementById("tab-history").classList.toggle("hidden", tab !== "history");
    if (tab === "history") eel.get_history();
}

function openSettings() {
    document.getElementById("settingsModal").classList.remove("hidden");
    switchSettingsTab('general');
    eel.get_settings();
}

function closeSettings() {
    document.getElementById("settingsModal").classList.add("hidden");
}

function switchSettingsTab(tab) {
    document.querySelectorAll('.settings-tab').forEach(btn => {
        btn.classList.toggle('active', btn.dataset.settingsTab === tab);
    });
    document.querySelectorAll('.settings-panel').forEach(panel => {
        panel.classList.toggle('hidden', panel.id !== `settingsTab-${tab}`);
    });
}

function saveSettings() {
    const settings = {
        download_dir: document.getElementById("settDownloadDir").value,
        max_connections_per_download: parseInt(document.getElementById("settMaxConns").value) || 32,
        max_concurrent_downloads: parseInt(document.getElementById("settConcurrent").value) || 5,
        bandwidth_limit: (parseInt(document.getElementById("settBandwidth").value) || 0) * 1024,
        auto_categorize: document.getElementById("settCategorize").checked,
        checksum_verify: document.getElementById("settChecksum").checked,
        auto_retry: document.getElementById("settAutoRetry").checked,
        auto_compress: document.getElementById("settAutoCompress").checked,
        compress_quality: (document.getElementById("settCompressQuality") || {}).value || "medium",
        cookie_file: (document.getElementById("settCookieFile") || {}).value || "",
        read_browser_cookies: document.getElementById("settBrowserCookies").checked,
        webhook_url: (document.getElementById("settWebhookUrl") || {}).value || "",
        subtitle_lang: (document.getElementById("settSubtitleLang") || {}).value || "none",
        ffmpeg_path: (document.getElementById("settFfmpegPath") || {}).value || "",
    };
    const soundSel = document.getElementById("settSoundType");
    if (soundSel) localStorage.setItem('frostflow-sound-type', soundSel.value);
    eel.save_settings(settings)((refused) => {
        if (refused.length > 0) {
            showToast(`Not saved. Check: ${refused.map(k => k.replace(/_/g, " ")).join(", ")}`, "error");
            return;
        }
        closeSettings();
        showToast("Settings saved", "success");
    });
}

// ── FFmpeg path ──

function browseFfmpegFolder() {
    eel.browse_ffmpeg_folder();
}

eel.expose(set_ffmpeg_path);
function set_ffmpeg_path(folder) {
    const el = document.getElementById("settFfmpegPath");
    if (el) el.value = folder;
}

// ── Cookie Extraction ──

function extractBrowserCookies() {
    const browser = document.getElementById("settCookieBrowser").value;
    const btn = document.getElementById("extractCookiesBtn");
    const status = document.getElementById("cookieStatus");

    btn.disabled = true;
    btn.textContent = "Extracting...";
    status.classList.remove("hidden");
    status.className = "text-[11px] mb-2 px-2 py-1.5 rounded-lg bg-omni-500/10 text-omni-400";
    status.textContent = "Extracting cookies from browser...";

    try {
        eel.extract_browser_cookies(browser === "auto" ? "" : browser);
    } catch (e) {
        btn.disabled = false;
        btn.textContent = "Extract Cookies";
        status.className = "text-[11px] mb-2 px-2 py-1.5 rounded-lg bg-red-500/10 text-red-400";
        status.textContent = "Cookie extraction not available";
    }
}

eel.expose(cookies_extracted);
function cookies_extracted(success, message, cookiePath, cookieCount) {
    const btn = document.getElementById("extractCookiesBtn");
    const status = document.getElementById("cookieStatus");
    btn.disabled = false;
    btn.textContent = "Extract Cookies";

    if (success) {
        status.className = "text-[11px] mb-2 px-2 py-1.5 rounded-lg bg-green-500/10 text-green-400";
        status.textContent = `Extracted ${cookieCount} cookies — saved to ${cookiePath}`;
        document.getElementById("settCookieFile").value = cookiePath;
        showToast(`Cookies extracted (${cookieCount} cookies)`, "success");
    } else {
        status.className = "text-[11px] mb-2 px-2 py-1.5 rounded-lg bg-red-500/10 text-red-400";
        status.textContent = message;
        showToast(message, "error");
    }
}

// ── Compression ──

function showCompressButton(downloadId) {
    const actionsEl = document.getElementById(`actions-${downloadId}`);
    if (actionsEl) {
        actionsEl.innerHTML = `<button onclick="event.stopPropagation();compressFile('${downloadId}')" class="compress-btn" title="Make a smaller copy. The original is kept.">
            <svg class="w-3 h-3" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M19 11H5m14 0a2 2 0 012 2v6a2 2 0 01-2 2H5a2 2 0 01-2-2v-6a2 2 0 012-2m14 0V9a2 2 0 00-2-2M5 11V9a2 2 0 012-2m0 0V5a2 2 0 012-2h6a2 2 0 012 2v2M7 7h10"/></svg>
            Compress
        </button>`;
    }
}

function compressFile(downloadId) {
    const dl = downloads.get(downloadId);
    if (!dl) return;

    const actionsEl = document.getElementById(`actions-${downloadId}`);
    if (actionsEl) {
        actionsEl.innerHTML = `<span class="text-[10px] text-purple-400 flex items-center gap-1">
            <svg class="w-3 h-3 animate-spin" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15"/></svg>
            Compressing...
        </span>`;
    }

    try {
        eel.compress_file(downloadId);
    } catch (e) {
        showToast("Compression not available", "warning");
        if (actionsEl) actionsEl.innerHTML = "";
    }
}

eel.expose(compression_complete);
function compression_complete(downloadId, originalSize, compressedSize, newName) {
    const actionsEl = document.getElementById(`actions-${downloadId}`);
    const saved = originalSize - compressedSize;
    const pct = ((saved / originalSize) * 100).toFixed(1);
    if (actionsEl) {
        actionsEl.innerHTML = `<span class="text-[10px] text-purple-400">Copy is ${pct}% smaller</span>`;
        actionsEl.firstChild.title = newName;
    }
    showToast(`Made ${newName} (${formatSize(compressedSize)} instead of ${formatSize(originalSize)}). The original was kept.`, "success");
}

eel.expose(compression_failed);
function compression_failed(downloadId, message, skipped) {
    showCompressButton(downloadId);
    showToast(message, skipped ? "info" : "error");
}

// ── Copy to Clipboard ──

function copyToClipboard(text) {
    navigator.clipboard.writeText(text).then(() => {
        showToast("Copied to clipboard", "info");
    }).catch(() => {});
}

// ── Chunk Visualization ──

function updateChunkViz(downloadId, chunkStates) {
    const viz = document.getElementById(`chunks-${downloadId}`);
    if (!viz) return;
    if (viz.children.length !== chunkStates.length) {
        viz.innerHTML = chunkStates.map((_, i) =>
            `<div class="chunk-segment" id="chunk-${downloadId}-${i}"></div>`
        ).join("");
    }
    chunkStates.forEach((state, i) => {
        const seg = document.getElementById(`chunk-${downloadId}-${i}`);
        if (seg) seg.className = `chunk-segment ${state}`;
    });
}

// ── Global Stats ──

function updateGlobalStats() {
    let totalSpeed = 0;
    let activeCount = 0;
    downloads.forEach(dl => {
        if (dl.status === "downloading") {
            totalSpeed += dl.speed || 0;
            activeCount++;
        }
    });

    // Update global speed history for bandwidth chart
    globalSpeedHistory.push(totalSpeed);
    if (globalSpeedHistory.length > 60) globalSpeedHistory.shift();

    animateValue("globalSpeed", formatSpeed(totalSpeed));
    document.getElementById("activeCount").textContent = activeCount;

    const peakEl = document.getElementById("peakSpeed");
    if (peakEl) animateValue("peakSpeed", formatSpeed(peakSpeed));

    // Session bytes
    animateValue("sessionBytes", formatSize(sessionTotalBytes));

    // Completed count
    document.getElementById("completedCount").textContent = sessionCompletedCount;

    // Draw global bandwidth chart
    drawMiniChart("globalBandwidthChart", globalSpeedHistory, 80, 24);
    drawMiniChart("queueBandwidthChart", globalSpeedHistory, 260, 60);

    // Update queue panel counts
    updateQueuePanel();

    // Update window title with progress
    if (activeCount > 0) {
        let totalPercent = 0;
        let count = 0;
        downloads.forEach(dl => {
            if (dl.status === "downloading") {
                totalPercent += dl.percent || 0;
                count++;
            }
        });
        const avgPercent = count > 0 ? Math.round(totalPercent / count) : 0;
        document.title = `Frostflow (${avgPercent}%) — ${activeCount} active`;
    } else {
        document.title = "Frostflow — Universal Download Engine";
    }
}

function animateValue(elementId, newText) {
    const el = document.getElementById(elementId);
    if (!el) return;
    if (el.textContent !== newText) {
        el.textContent = newText;
    }
}

// ── Session Timer ──

function updateSessionTimer() {
    const elapsed = Math.floor((Date.now() - sessionStart) / 1000);
    const h = Math.floor(elapsed / 3600);
    const m = Math.floor((elapsed % 3600) / 60);
    const s = elapsed % 60;
    const timeStr = h > 0
        ? `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`
        : `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
    const timerEl = document.getElementById("sessionTimer");
    if (timerEl) timerEl.textContent = timeStr;
    const footerEl = document.getElementById("footerSessionTime");
    if (footerEl) footerEl.textContent = `Session: ${timeStr}`;
}

// ── Download Search & Filter ──

function filterDownloads() {
    downloadSearchQuery = document.getElementById("downloadSearch").value.trim().toLowerCase();
    applyDownloadFilters();
}

function setDownloadFilter(status) {
    downloadFilterStatus = status;
    document.querySelectorAll(".filter-pill").forEach(pill => {
        pill.classList.toggle("active", pill.dataset.filter === status);
    });
    applyDownloadFilters();
}

function applyDownloadFilters() {
    const container = document.getElementById("downloadsContainer");
    const cards = container.querySelectorAll(".glass-card[id^='dl-']");
    let visibleCount = 0;

    cards.forEach(card => {
        const cardStatus = card.getAttribute("data-status") || "downloading";
        const cardFilename = card.getAttribute("data-filename") || "";

        let statusMatch = true;
        if (downloadFilterStatus === "active") {
            statusMatch = ["downloading", "queued", "paused"].includes(cardStatus);
        } else if (downloadFilterStatus === "completed") {
            statusMatch = cardStatus === "completed";
        } else if (downloadFilterStatus === "failed") {
            statusMatch = cardStatus === "failed" || cardStatus === "error";
        }

        let searchMatch = true;
        if (downloadSearchQuery) {
            searchMatch = cardFilename.includes(downloadSearchQuery);
        }

        const visible = statusMatch && searchMatch;
        card.style.display = visible ? "" : "none";
        if (visible) visibleCount++;
    });

    const emptyState = document.getElementById("emptyState");
    if (cards.length === 0) {
        emptyState.classList.remove("hidden");
    } else {
        emptyState.classList.add("hidden");
    }
}

// ── Downloads Tab Badge ──

function updateDownloadsTabBadge() {
    let active = 0;
    downloads.forEach(dl => {
        if (dl.status === "downloading") active++;
    });
    const badge = document.getElementById("downloadsTabBadge");
    if (badge) {
        badge.textContent = active;
        badge.classList.toggle("visible", active > 0);
    }
}

function updateHistoryBadge() {
    const badge = document.getElementById("historyTabBadge");
    if (badge) {
        badge.textContent = sessionCompletedCount;
        badge.classList.toggle("visible", sessionCompletedCount > 0);
    }
}

// ── Queue Panel ──

function toggleQueuePanel() {
    queuePanelOpen = !queuePanelOpen;
    document.getElementById("queuePanel").classList.toggle("open", queuePanelOpen);
    document.getElementById("queueToggle").classList.toggle("active", queuePanelOpen);
}

function updateQueuePanel() {
    updateDownloadsTabBadge();
    let queued = 0, active = 0, completed = 0;
    downloads.forEach(dl => {
        if (dl.status === "downloading") active++;
        else if (dl.status === "completed") completed++;
        else if (dl.status === "queued") queued++;
    });

    document.getElementById("queueQueued").textContent = queued;
    document.getElementById("queueActive").textContent = active;
    document.getElementById("queueCompleted").textContent = completed;

    // Update queue badge
    const badge = document.getElementById("queueBadge");
    const total = queued + active;
    if (badge) {
        badge.textContent = total;
        badge.classList.toggle("visible", total > 0);
    }

    // Render queue list
    const queueList = document.getElementById("queueList");
    if (downloads.size === 0) {
        queueList.innerHTML = `<p class="text-center text-gray-600 text-xs py-6">No items in queue</p>`;
        return;
    }

    let html = "";
    downloads.forEach((dl, id) => {
        const dotClass = dl.status === "downloading" ? "active" : dl.status === "completed" ? "completed" : dl.status === "error" ? "error" : dl.status === "paused" ? "paused" : "queued";
        const pctText = dl.status === "completed" ? "100%" : `${Math.round(dl.percent || 0)}%`;
        html += `
            <div class="flex items-center gap-2 py-1.5 px-1 rounded-lg hover:bg-white/[0.02] transition-colors">
                <div class="status-dot ${dotClass} flex-shrink-0"></div>
                <div class="min-w-0 flex-1">
                    <p class="text-[11px] truncate text-gray-300">${escapeHtml(dl.filename)}</p>
                </div>
                <span class="text-[10px] stat-value text-gray-500 flex-shrink-0">${pctText}</span>
            </div>`;
    });
    queueList.innerHTML = html;
}

// ── Formatters ──

function formatSize(bytes) {
    if (bytes <= 0) return "0 B";
    const units = ["B", "KB", "MB", "GB", "TB"];
    const i = Math.floor(Math.log(bytes) / Math.log(1024));
    const val = bytes / Math.pow(1024, i);
    return `${val < 10 ? val.toFixed(2) : val < 100 ? val.toFixed(1) : Math.round(val)} ${units[i]}`;
}

function formatSpeed(bps) {
    if (bps <= 0) return "0 B/s";
    const units = ["B/s", "KB/s", "MB/s", "GB/s"];
    const i = Math.floor(Math.log(bps) / Math.log(1024));
    const val = bps / Math.pow(1024, i);
    return `${val.toFixed(1)} ${units[Math.min(i, units.length - 1)]}`;
}

// Safe between tags and inside a quoted attribute. NOT safe inside onclick="...":
// the browser turns &#39; back into ' before it reads the code. For values that
// come from a web page use data-link-action and data-link instead.
function escapeHtml(str) {
    const div = document.createElement("div");
    div.textContent = str;
    return div.innerHTML.replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}

function isWebLink(url) {
    return /^https?:\/\//i.test(url || "");
}

const LINK_ACTIONS = {
    redownload: (url) => redownload(url),
    download: (url) => analyzerDownloadResource(url),
    preview: (url) => { if (isWebLink(url)) window.open(url, "_blank", "noopener"); },
};

document.addEventListener("click", (e) => {
    const el = e.target.closest("[data-link-action]");
    if (el) LINK_ACTIONS[el.dataset.linkAction]?.(el.dataset.link);
});

// ── Speed Sparkline ──

function drawSparkline(downloadId, history) {
    const canvas = document.getElementById(`graph-${downloadId}`);
    if (!canvas || history.length < 2) return;

    const ctx = canvas.getContext("2d");
    const w = canvas.width;
    const h = canvas.height;
    const padding = 2;

    ctx.clearRect(0, 0, w, h);

    const max = Math.max(...history, 1);
    const step = (w - padding * 2) / (29);

    // Draw fill
    ctx.beginPath();
    ctx.moveTo(padding, h - padding);
    history.forEach((val, i) => {
        const x = padding + i * step;
        const y = h - padding - ((val / max) * (h - padding * 2));
        ctx.lineTo(x, y);
    });
    ctx.lineTo(padding + (history.length - 1) * step, h - padding);
    ctx.closePath();
    ctx.fillStyle = "rgba(0, 201, 201, 0.1)";
    ctx.fill();

    // Draw line
    ctx.beginPath();
    history.forEach((val, i) => {
        const x = padding + i * step;
        const y = h - padding - ((val / max) * (h - padding * 2));
        if (i === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
    });
    ctx.strokeStyle = "rgba(0, 201, 201, 0.7)";
    ctx.lineWidth = 1.5;
    ctx.lineJoin = "round";
    ctx.stroke();
}

// ── Mini Bandwidth Chart ──

function drawMiniChart(canvasId, history, w, h) {
    const canvas = document.getElementById(canvasId);
    if (!canvas || history.length < 2) return;

    const ctx = canvas.getContext("2d");
    ctx.clearRect(0, 0, w, h);

    const max = Math.max(...history, 1);
    const padding = 1;
    const points = history.length;
    const step = (w - padding * 2) / Math.max(points - 1, 1);

    // Fill
    ctx.beginPath();
    ctx.moveTo(padding, h - padding);
    history.forEach((val, i) => {
        const x = padding + i * step;
        const y = h - padding - ((val / max) * (h - padding * 2));
        ctx.lineTo(x, y);
    });
    ctx.lineTo(padding + (points - 1) * step, h - padding);
    ctx.closePath();

    const grad = ctx.createLinearGradient(0, 0, 0, h);
    grad.addColorStop(0, "rgba(0, 201, 201, 0.15)");
    grad.addColorStop(1, "rgba(0, 201, 201, 0.02)");
    ctx.fillStyle = grad;
    ctx.fill();

    // Line
    ctx.beginPath();
    history.forEach((val, i) => {
        const x = padding + i * step;
        const y = h - padding - ((val / max) * (h - padding * 2));
        if (i === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
    });
    ctx.strokeStyle = "rgba(0, 201, 201, 0.6)";
    ctx.lineWidth = 1;
    ctx.lineJoin = "round";
    ctx.stroke();
}

// ── Clipboard Monitor ──

function toggleClipboardMonitor() {
    clipboardMonitorActive = !clipboardMonitorActive;
    const btn = document.getElementById("clipboardToggle");
    if (btn) {
        btn.classList.toggle("active", clipboardMonitorActive);
        btn.title = clipboardMonitorActive ? "Clipboard Monitor: ON" : "Clipboard Monitor: OFF";
    }

    if (clipboardMonitorActive) {
        showToast("Clipboard monitor enabled", "info");
        clipboardInterval = setInterval(checkClipboard, 2000);
    } else {
        showToast("Clipboard monitor disabled", "info");
        if (clipboardInterval) {
            clearInterval(clipboardInterval);
            clipboardInterval = null;
        }
    }
}

async function checkClipboard() {
    try {
        const text = await navigator.clipboard.readText();
        const trimmed = text.trim();
        if (trimmed !== lastClipboardUrl && /^https?:\/\/.+/i.test(trimmed)) {
            lastClipboardUrl = trimmed;
            document.getElementById("urlInput").value = trimmed;
            startDownload();
            showToast("Auto-downloading from clipboard", "info");
        }
    } catch (e) {
        // Clipboard access denied or unavailable
    }
}

// ── Right-Click Context Menu ──

let _ctxDownloadId = null;
let _ctxDownloadUrl = null;
let _ctxDownloadStatus = null;

document.addEventListener("contextmenu", (e) => {
    // Find if right-click is on a download card
    const card = e.target.closest("[id^='dl-']");
    if (!card) return;

    e.preventDefault();

    const id = card.id.replace("dl-", "");
    const dl = downloads.get(id);
    if (!dl) return;

    _ctxDownloadId = id;
    _ctxDownloadUrl = dl.url;
    _ctxDownloadStatus = dl.status;

    const menu = document.getElementById("contextMenu");

    // Show/hide items based on status
    document.getElementById("ctxPause").style.display = ["downloading", "queued"].includes(dl.status) && dl.canPause ? "" : "none";
    document.getElementById("ctxCancel").style.display = ["completed", "cancelled"].includes(dl.status) ? "none" : "";
    document.getElementById("ctxRetry").style.display = dl.status === "error" ? "" : "none";
    document.getElementById("ctxOpenFile").style.display = dl.status === "completed" ? "" : "none";
    document.getElementById("ctxOpenFolder").style.display = dl.status === "completed" ? "" : "none";
    document.getElementById("ctxCopyHash").style.display = dl.status === "completed" ? "" : "none";
    document.getElementById("ctxExtractAudio").style.display = dl.status === "completed" ? "" : "none";
    document.getElementById("ctxConvertTo").style.display = dl.status === "completed" ? "" : "none";
    document.getElementById("ctxConvertSubmenu").classList.add("hidden");

    // Position menu at cursor
    menu.style.left = `${Math.min(e.clientX, window.innerWidth - 200)}px`;
    menu.style.top = `${Math.min(e.clientY, window.innerHeight - 300)}px`;
    menu.classList.remove("hidden");
});

// Close context menu on click anywhere
document.addEventListener("click", () => {
    document.getElementById("contextMenu").classList.add("hidden");
});

function ctxCopyUrl() {
    if (_ctxDownloadUrl) {
        navigator.clipboard.writeText(_ctxDownloadUrl);
        showToast("URL copied to clipboard", "success");
    }
}
function ctxCopyHash() {
    const card = document.getElementById(`dl-${_ctxDownloadId}`);
    const hashEl = card?.querySelector(".dl-hash");
    if (hashEl) {
        const hash = hashEl.textContent.replace("SHA-256: ", "");
        navigator.clipboard.writeText(hash);
        showToast("Hash copied to clipboard", "success");
    }
}
function ctxOpenFile() {
    if (_ctxDownloadId) eel.open_file(_ctxDownloadId);
}
function ctxOpenFolder() {
    if (_ctxDownloadId) eel.open_folder(_ctxDownloadId);
}
function ctxPause() {
    if (_ctxDownloadId) pauseDownload(_ctxDownloadId);
}
function ctxRetry() {
    if (_ctxDownloadId) retryDownload(_ctxDownloadId);
}
function ctxCancel() {
    if (_ctxDownloadId) cancelDownload(_ctxDownloadId);
}
function ctxExtractAudio() {
    if (_ctxDownloadUrl) {
        eel.extract_audio(_ctxDownloadUrl, "mp3");
        showToast("Extracting audio...", "info");
    }
}
function ctxShowConvertMenu() {
    document.getElementById("ctxConvertSubmenu").classList.toggle("hidden");
    // The menu just grew. Move it up if the formats would be below the window.
    const menu = document.getElementById("contextMenu");
    menu.style.top = `${Math.max(0, Math.min(menu.offsetTop, window.innerHeight - menu.offsetHeight - 8))}px`;
}
function ctxConvert(targetFormat) {
    if (_ctxDownloadId) {
        document.getElementById("contextMenu").classList.add("hidden");
        eel.convert_file(_ctxDownloadId, targetFormat);
        showToast(`Converting to ${targetFormat.toUpperCase()}...`, "info");
    }
}

// Legacy showContextMenu kept for backward compatibility
function showContextMenu(e, downloadId) {
    const dl = downloads.get(downloadId);
    if (!dl) return;
    _ctxDownloadId = downloadId;
    _ctxDownloadUrl = dl.url;
    _ctxDownloadStatus = dl.status;

    const menu = document.getElementById("contextMenu");

    document.getElementById("ctxPause").style.display = ["downloading", "queued"].includes(dl.status) && dl.canPause ? "" : "none";
    document.getElementById("ctxCancel").style.display = ["completed", "cancelled"].includes(dl.status) ? "none" : "";
    document.getElementById("ctxRetry").style.display = dl.status === "error" ? "" : "none";
    document.getElementById("ctxOpenFile").style.display = dl.status === "completed" ? "" : "none";
    document.getElementById("ctxOpenFolder").style.display = dl.status === "completed" ? "" : "none";
    document.getElementById("ctxCopyHash").style.display = dl.status === "completed" ? "" : "none";

    menu.style.left = `${Math.min(e.clientX, window.innerWidth - 200)}px`;
    menu.style.top = `${Math.min(e.clientY, window.innerHeight - 300)}px`;
    menu.classList.remove("hidden");
}

// ── Scheduler ──

// Python owns the schedule and starts the downloads. The page only shows it.

function openScheduler() {
    document.getElementById("schedulerModal").classList.remove("hidden");
    // Set default date/time to now + 1 hour, both in local time
    const t = new Date(Date.now() + 3600000);
    const two = n => String(n).padStart(2, "0");
    document.getElementById("schedDate").value = `${t.getFullYear()}-${two(t.getMonth() + 1)}-${two(t.getDate())}`;
    document.getElementById("schedTime").value = `${two(t.getHours())}:${two(t.getMinutes())}`;
    refreshScheduledList();
    eel.get_scheduled_downloads();
}

function closeScheduler() {
    document.getElementById("schedulerModal").classList.add("hidden");
}

async function addScheduledDownload() {
    const url = document.getElementById("schedUrl").value.trim();
    const date = document.getElementById("schedDate").value;
    const time = document.getElementById("schedTime").value;

    if (!url) { showToast("Enter a URL to schedule", "warning"); return; }
    if (!date || !time) { showToast("Set a date and time", "warning"); return; }

    const scheduledTime = new Date(`${date}T${time}`);
    if (scheduledTime <= new Date()) { showToast("Scheduled time must be in the future", "warning"); return; }

    const problem = await eel.schedule_download(url, scheduledTime.toISOString(), "")();
    if (problem) { showToast(problem, "warning"); return; }
    document.getElementById("schedUrl").value = "";
    showToast("Download scheduled. Keep FrostFlow open until then.", "success");
}

function removeScheduledDownload(id) { eel.cancel_scheduled_download(id); }
function runScheduledNow(id) { eel.run_scheduled_now(id); }

function refreshScheduledList() {
    const list = document.getElementById("scheduledList");

    if (scheduledDownloads.length === 0) {
        list.innerHTML = `<p class="text-center text-gray-600 text-xs py-6">No scheduled downloads</p>`;
        return;
    }

    list.innerHTML = scheduledDownloads.map(item => {
        const dt = new Date(item.time);
        const timeStr = dt.toLocaleString(undefined, { dateStyle: "short", timeStyle: "short" });
        const remaining = Math.max(0, item.time - Date.now());
        const countdownStr = item.missed ? "Missed" : formatCountdown(remaining);
        const runNow = item.missed
            ? `<button onclick="runScheduledNow('${item.id}')" class="text-[10px] text-omni-400 px-2 py-1 rounded-lg hover:bg-white/5">Run now</button>` : "";
        const filename = item.url.split("/").pop() || item.url;

        return `
            <div class="scheduler-item">
                <div class="min-w-0 flex-1">
                    <p class="text-xs font-medium truncate text-gray-300" title="${escapeHtml(item.url)}">${escapeHtml(filename)}</p>
                    <p class="text-[10px] text-gray-500 mt-0.5">${timeStr}</p>
                </div>
                <span class="countdown-badge" data-sched-id="${item.id}">${countdownStr}</span>
                ${runNow}
                <button onclick="removeScheduledDownload('${item.id}')" class="p-1 rounded-lg hover:bg-white/5 text-gray-500 hover:text-red-400 transition-colors">
                    <svg class="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M6 18L18 6M6 6l12 12"/></svg>
                </button>
            </div>`;
    }).join("");
}

function formatCountdown(ms) {
    if (ms <= 0) return "Now";
    const totalSec = Math.floor(ms / 1000);
    const h = Math.floor(totalSec / 3600);
    const m = Math.floor((totalSec % 3600) / 60);
    const s = totalSec % 60;
    if (h > 0) return `${h}h ${m}m`;
    if (m > 0) return `${m}m ${s}s`;
    return `${s}s`;
}

function updateSchedulerBadge() {
    const badge = document.getElementById("schedulerBadge");
    if (badge) {
        badge.textContent = scheduledDownloads.length;
        badge.classList.toggle("visible", scheduledDownloads.length > 0);
    }
}

function updateScheduleCountdowns() {
    scheduledDownloads.forEach(item => {
        const el = document.querySelector(`[data-sched-id="${item.id}"]`);
        if (el && !item.missed) el.textContent = formatCountdown(item.time - Date.now());
    });
}

eel.expose(load_scheduled_downloads);
function load_scheduled_downloads(items) {
    scheduledDownloads = items.map(i => ({
        id: i.id,
        url: i.url,
        time: new Date(i.scheduled_time).getTime(),
        missed: i.status === "missed",
    }));
    refreshScheduledList();
    updateSchedulerBadge();
    if (scheduledDownloads.some(i => i.missed) && !_missedToastShown) {
        _missedToastShown = true;
        showToast("A scheduled download was missed while FrostFlow was closed. Open the scheduler to run it.", "warning");
    }
}
let _missedToastShown = false;

// ── Drag & Drop ──

let dragCounter = 0;

function setupDragAndDrop() {
    const overlay = document.getElementById("dropOverlay");

    document.addEventListener("dragenter", (e) => {
        e.preventDefault();
        dragCounter++;
        overlay.classList.add("active");
    });

    document.addEventListener("dragleave", (e) => {
        e.preventDefault();
        dragCounter--;
        if (dragCounter <= 0) {
            dragCounter = 0;
            overlay.classList.remove("active");
        }
    });

    document.addEventListener("dragover", (e) => {
        e.preventDefault();
        e.dataTransfer.dropEffect = "copy";
    });

    document.addEventListener("drop", (e) => {
        e.preventDefault();
        dragCounter = 0;
        overlay.classList.remove("active");

        // Check for URL text
        const text = e.dataTransfer.getData("text/plain") || e.dataTransfer.getData("text/uri-list");
        if (text && /^https?:\/\/.+/i.test(text.trim())) {
            document.getElementById("urlInput").value = text.trim();
            startDownload();
            showToast("Starting download from drop", "info");
            return;
        }

        // Check for files
        if (e.dataTransfer.files && e.dataTransfer.files.length > 0) {
            const file = e.dataTransfer.files[0];
            // If it's a text file, read it for URLs
            if (file.type === "text/plain" || file.name.endsWith(".txt")) {
                const reader = new FileReader();
                reader.onload = (ev) => {
                    const urls = ev.target.result.split("\n").map(l => l.trim()).filter(l => /^https?:\/\/.+/i.test(l));
                    urls.forEach(url => {
                        document.getElementById("urlInput").value = url;
                        startDownload();
                    });
                    if (urls.length > 0) showToast(`Starting ${urls.length} downloads from file`, "info");
                };
                reader.readAsText(file);
            }
        }
    });
}

// ── Website Scanner ──

function scanWebsite() {
    const url = document.getElementById("urlInput").value.trim();
    if (!url) return;
    showScannerModal();
    setScannerLoading(true);
    document.getElementById("scannerUrl").textContent = url;
    eel.scan_website(url);
}

function showScannerModal() {
    document.getElementById("scannerModal").classList.remove("hidden");
    document.body.style.overflow = "hidden";
}

function closeScannerModal() {
    document.getElementById("scannerModal").classList.add("hidden");
    document.body.style.overflow = "";
    scannedResources = [];
    currentFilter = "all";
    currentSearch = "";
    currentSort = "name";
    document.getElementById("scannerGrid").innerHTML = "";
    document.getElementById("scannerSearch").value = "";
    document.getElementById("scannerSort").value = "name";
    document.getElementById("scannerSelectAll").checked = false;
    document.querySelectorAll(".scanner-cat-btn").forEach(btn => {
        btn.classList.toggle("active", btn.dataset.category === "all");
    });
}

function setScannerLoading(loading) {
    document.getElementById("scannerLoading").classList.toggle("hidden", !loading);
    document.getElementById("scannerGrid").classList.toggle("hidden", loading);
    document.getElementById("scannerEmpty").classList.add("hidden");
}

eel.expose(scan_error);
function scan_error(msg) {
    setScannerLoading(false);
    document.getElementById("scannerEmpty").classList.remove("hidden");
    showToast(`Scan failed: ${msg}`, "error");
}

eel.expose(scan_results);
function scan_results(url, resources) {
    setScannerLoading(false);
    scannedResources = resources.map(r => ({ ...r, selected: false }));

    if (scannedResources.length === 0) {
        document.getElementById("scannerEmpty").classList.remove("hidden");
        document.getElementById("scannerGrid").classList.add("hidden");
    } else {
        document.getElementById("scannerEmpty").classList.add("hidden");
        document.getElementById("scannerGrid").classList.remove("hidden");
    }

    updateCategoryCounts();
    renderResources();
    updateSelectionCount();
}

function updateCategoryCounts() {
    const counts = { all: scannedResources.length, images: 0, videos: 0, audio: 0, documents: 0, archives: 0, other: 0 };
    scannedResources.forEach(r => {
        const cat = r.category || "other";
        if (counts[cat] !== undefined) counts[cat]++;
    });
    document.querySelectorAll(".scanner-cat-count").forEach(el => {
        const key = el.dataset.count;
        el.textContent = counts[key] || 0;
    });
}

function filterByCategory(category) {
    currentFilter = category;
    document.querySelectorAll(".scanner-cat-btn").forEach(btn => {
        btn.classList.toggle("active", btn.dataset.category === category);
    });
    renderResources();
}

function onScannerSearchInput() {
    currentSearch = document.getElementById("scannerSearch").value.trim().toLowerCase();
    renderResources();
}

function onScannerSortChange() {
    currentSort = document.getElementById("scannerSort").value;
    renderResources();
}

function getFilteredResources() {
    let filtered = scannedResources;

    // Filter by category
    if (currentFilter !== "all") {
        filtered = filtered.filter(r => r.category === currentFilter);
    }

    // Filter by search
    if (currentSearch) {
        filtered = filtered.filter(r => (r.filename || "").toLowerCase().includes(currentSearch));
    }

    // Sort
    filtered = [...filtered];
    if (currentSort === "name") {
        filtered.sort((a, b) => (a.filename || "").localeCompare(b.filename || ""));
    } else if (currentSort === "size") {
        filtered.sort((a, b) => (b.size || 0) - (a.size || 0));
    } else if (currentSort === "type") {
        filtered.sort((a, b) => (a.type || "").localeCompare(b.type || ""));
    } else if (currentSort === "source") {
        filtered.sort((a, b) => (a.source_page || "").localeCompare(b.source_page || ""));
    }

    return filtered;
}

function renderResourceCard(r) {
    const idx = scannedResources.indexOf(r);
    const selectedClass = r.selected ? " selected" : "";
    const checkSvg = r.selected
        ? `<svg class="w-3 h-3 text-surface-900" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="3" d="M5 13l4 4L19 7"/></svg>`
        : "";

    let thumbHtml = "";
    let previewTooltip = "";

    if (r.category === "images") {
        thumbHtml = `<img src="${escapeHtml(r.thumbnail || r.url)}" loading="lazy" alt="${escapeHtml(r.filename)}" onerror="this.parentElement.innerHTML='<span class=\\'scanner-thumb-icon\\'>&#128444;</span>'">`;
        // Image preview tooltip
        previewTooltip = `<div class="preview-tooltip"><img src="${escapeHtml(r.url)}" loading="lazy" alt="Preview"></div>`;
    } else if (r.category === "videos") {
        if (r.thumbnail) {
            thumbHtml = `<img src="${escapeHtml(r.thumbnail)}" loading="lazy" alt="${escapeHtml(r.filename)}" onerror="this.parentElement.innerHTML='<span class=\\'scanner-thumb-icon\\'>&#127909;</span>'">
                <div class="scanner-play-overlay">
                    <svg fill="currentColor" viewBox="0 0 24 24"><path d="M8 5v14l11-7z"/></svg>
                </div>`;
        } else {
            thumbHtml = `<span class="scanner-thumb-icon">&#127909;</span>
                <div class="scanner-play-overlay">
                    <svg fill="currentColor" viewBox="0 0 24 24"><path d="M8 5v14l11-7z"/></svg>
                </div>`;
        }
    } else if (r.category === "audio") {
        thumbHtml = `<svg class="w-10 h-10 text-pink-400/40" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5" d="M9 19V6l12-3v13M9 19c0 1.105-1.343 2-3 2s-3-.895-3-2 1.343-2 3-2 3 .895 3 2zm12-3c0 1.105-1.343 2-3 2s-3-.895-3-2 1.343-2 3-2 3 .895 3 2zM9 10l12-3"/></svg>`;
    } else if (r.category === "documents") {
        const ext = (r.filename || "").split(".").pop().toUpperCase() || "DOC";
        thumbHtml = `<div class="flex flex-col items-center gap-1">
            <svg class="w-10 h-10 text-yellow-400/40" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5" d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z"/></svg>
            <span class="text-[10px] text-gray-500 font-mono">.${escapeHtml(ext)}</span>
        </div>`;
    } else if (r.category === "archives") {
        thumbHtml = `<svg class="w-10 h-10 text-orange-400/40" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5" d="M5 8h14M5 8a2 2 0 110-4h14a2 2 0 110 4M5 8v10a2 2 0 002 2h10a2 2 0 002-2V8m-9 4h4"/></svg>`;
    } else {
        thumbHtml = `<svg class="w-10 h-10 text-gray-500/40" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5" d="M7 21h10a2 2 0 002-2V9.414a1 1 0 00-.293-.707l-5.414-5.414A1 1 0 0012.586 3H7a2 2 0 00-2 2v14a2 2 0 002 2z"/></svg>`;
    }

    const badgeClass = `badge-${r.category || "other"}`;
    const sizeText = r.size_formatted || (r.size > 0 ? formatSize(r.size) : "");

    return `
        <div class="scanner-card${selectedClass}" data-index="${idx}">
            <div class="scanner-card-checkbox" onclick="event.stopPropagation();toggleResourceSelect(${idx})">${checkSvg}</div>
            <div class="scanner-thumb" data-link-action="preview" data-link="${escapeHtml(r.url)}" title="Preview in new tab">
                ${thumbHtml}
                ${previewTooltip}
            </div>
            <div class="p-3" onclick="toggleResourceSelect(${idx})">
                <p class="text-xs font-medium truncate text-gray-200 mb-1.5" title="${escapeHtml(r.filename)}">${escapeHtml(r.filename)}</p>
                <div class="flex items-center gap-1.5">
                    ${sizeText ? `<span class="text-[10px] text-gray-500 font-medium">${sizeText}</span>` : ""}
                    <span class="scanner-type-badge ${badgeClass}">${escapeHtml(r.type || r.category || "file")}</span>
                </div>
            </div>
        </div>
    `;
}

function renderResources() {
    const grid = document.getElementById("scannerGrid");
    const filtered = getFilteredResources();

    if (filtered.length === 0 && scannedResources.length > 0) {
        grid.innerHTML = `<div class="col-span-full text-center py-12">
            <p class="text-gray-500 text-sm">No resources match your filters</p>
        </div>`;
        return;
    }

    // Check if resources have source_page info (multi-page scan)
    const hasSourcePages = filtered.some(r => r.source_page);

    if (hasSourcePages) {
        const groups = new Map();
        filtered.forEach(r => {
            const page = r.source_page || "Unknown";
            if (!groups.has(page)) groups.set(page, []);
            groups.get(page).push(r);
        });

        let html = "";
        groups.forEach((resources, pageUrl) => {
            const pageName = pageUrl.split("/").filter(Boolean).pop() || pageUrl;
            html += `
                <div class="col-span-full mt-3 mb-1 flex items-center gap-3">
                    <div class="flex items-center gap-2 min-w-0">
                        <svg class="w-3.5 h-3.5 text-purple-400 flex-shrink-0" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M13.828 10.172a4 4 0 00-5.656 0l-4 4a4 4 0 105.656 5.656l1.102-1.101m-.758-4.899a4 4 0 005.656 0l4-4a4 4 0 00-5.656-5.656l-1.1 1.1"/></svg>
                        <span class="text-xs font-semibold text-purple-300 truncate" title="${escapeHtml(pageUrl)}">${escapeHtml(pageName)}</span>
                        <span class="text-[10px] text-gray-600">${resources.length} files</span>
                    </div>
                    <div class="flex-1 h-px bg-white/5"></div>
                </div>
            `;
            html += resources.map(r => renderResourceCard(r)).join("");
        });
        grid.innerHTML = html;
    } else {
        grid.innerHTML = filtered.map(r => renderResourceCard(r)).join("");
    }
}

function toggleResourceSelect(index) {
    if (index < 0 || index >= scannedResources.length) return;
    scannedResources[index].selected = !scannedResources[index].selected;

    const card = document.querySelector(`.scanner-card[data-index="${index}"]`);
    if (card) {
        card.classList.toggle("selected", scannedResources[index].selected);
        const cb = card.querySelector(".scanner-card-checkbox");
        cb.innerHTML = scannedResources[index].selected
            ? `<svg class="w-3 h-3 text-surface-900" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="3" d="M5 13l4 4L19 7"/></svg>`
            : "";
    }

    updateSelectionCount();
}

function selectAll(checked) {
    const filtered = getFilteredResources();
    filtered.forEach(r => { r.selected = checked; });
    renderResources();
    updateSelectionCount();
}

function updateSelectionCount() {
    const selected = scannedResources.filter(r => r.selected);
    const count = selected.length;
    const totalSize = selected.reduce((sum, r) => sum + (r.size || 0), 0);
    document.getElementById("scannerSelectionInfo").textContent = `Selected: ${count} item${count !== 1 ? "s" : ""} (${formatSize(totalSize)})`;

    const btn = document.getElementById("scannerDownloadBtn");
    btn.disabled = count === 0;

    const filtered = getFilteredResources();
    const allBox = document.getElementById("scannerSelectAll");
    if (filtered.length > 0 && filtered.every(r => r.selected)) {
        allBox.checked = true;
        allBox.indeterminate = false;
    } else if (filtered.some(r => r.selected)) {
        allBox.checked = false;
        allBox.indeterminate = true;
    } else {
        allBox.checked = false;
        allBox.indeterminate = false;
    }
}

// ── Site Crawler ──

function crawlWebsite() {
    const url = document.getElementById("urlInput").value.trim();
    if (!url) return;
    showCrawlerModal();
    setCrawlerLoading(true);
    document.getElementById("crawlerUrl").textContent = url;
    const depth = document.getElementById("crawlDepth")?.value || 3;
    eel.crawl_website(url, parseInt(depth), 500);
}

function showCrawlerModal() {
    document.getElementById("crawlerModal").classList.remove("hidden");
    document.body.style.overflow = "hidden";
}

function closeCrawlerModal() {
    document.getElementById("crawlerModal").classList.add("hidden");
    document.body.style.overflow = "";
    crawledPages = [];
    crawlerSearch = "";
    document.getElementById("crawlerList").innerHTML = "";
    document.getElementById("crawlerSearch").value = "";
    document.getElementById("crawlerSelectAll").checked = false;
}

function setCrawlerLoading(loading) {
    document.getElementById("crawlerLoading").classList.toggle("hidden", !loading);
    document.getElementById("crawlerList").classList.toggle("hidden", loading);
    document.getElementById("crawlerEmpty").classList.add("hidden");
}

eel.expose(crawl_progress);
function crawl_progress(data) {
    const status = document.getElementById("crawlerStatus");
    if (status) {
        const found = data.pages_found || 0;
        const queue = data.queue_size || 0;
        const depth = data.depth || 0;
        status.textContent = `${found} pages found, ${queue} in queue (depth ${depth})`;
    }
}

eel.expose(crawl_results);
function crawl_results(url, pages) {
    setCrawlerLoading(false);
    crawledPages = pages.map(p => ({ ...p, selected: false }));

    if (crawledPages.length === 0) {
        document.getElementById("crawlerEmpty").classList.remove("hidden");
        document.getElementById("crawlerList").classList.add("hidden");
    } else {
        document.getElementById("crawlerEmpty").classList.add("hidden");
        document.getElementById("crawlerList").classList.remove("hidden");
    }

    renderCrawlerPages();
    updateCrawlerSelection();
}

eel.expose(crawl_error);
function crawl_error(msg) {
    setCrawlerLoading(false);
    document.getElementById("crawlerEmpty").classList.remove("hidden");
    showToast(`Crawl failed: ${msg}`, "error");
}

function renderCrawlerPages() {
    const list = document.getElementById("crawlerList");
    const search = crawlerSearch.toLowerCase();

    let filtered = crawledPages;
    if (search) {
        filtered = filtered.filter(p =>
            (p.title || "").toLowerCase().includes(search) ||
            (p.path || "").toLowerCase().includes(search) ||
            (p.url || "").toLowerCase().includes(search)
        );
    }

    filtered = [...filtered].sort((a, b) => (b.resource_hints || 0) - (a.resource_hints || 0));

    list.innerHTML = filtered.map(p => {
        const idx = crawledPages.indexOf(p);
        const selectedClass = p.selected ? " selected" : "";
        const checkSvg = p.selected
            ? `<svg class="w-3 h-3 text-white" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="3" d="M5 13l4 4L19 7"/></svg>`
            : "";

        return `
            <div class="crawler-page-card${selectedClass}" onclick="toggleCrawlerPage(${idx})">
                <div class="page-checkbox">${checkSvg}</div>
                <div class="flex-1 min-w-0">
                    <p class="text-sm font-medium truncate text-gray-200" title="${escapeHtml(p.title)}">${escapeHtml(p.title || p.path)}</p>
                    <p class="text-[11px] text-gray-500 truncate mt-0.5" title="${escapeHtml(p.url)}">${escapeHtml(p.path || p.url)}</p>
                    ${p.description ? `<p class="text-[10px] text-gray-600 truncate mt-1">${escapeHtml(p.description.substring(0, 120))}</p>` : ""}
                </div>
                <div class="flex items-center gap-2 flex-shrink-0">
                    ${p.resource_hints > 0 ? `<span class="resource-hint-badge">${p.resource_hints} resources</span>` : ""}
                    <span class="depth-badge">depth ${p.depth}</span>
                </div>
            </div>
        `;
    }).join("");
}

function toggleCrawlerPage(index) {
    if (index < 0 || index >= crawledPages.length) return;
    crawledPages[index].selected = !crawledPages[index].selected;
    renderCrawlerPages();
    updateCrawlerSelection();
}

function crawlerSelectAll(checked) {
    const search = crawlerSearch.toLowerCase();
    crawledPages.forEach(p => {
        if (!search || (p.title || "").toLowerCase().includes(search) || (p.path || "").toLowerCase().includes(search)) {
            p.selected = checked;
        }
    });
    renderCrawlerPages();
    updateCrawlerSelection();
}

function filterCrawlerPages() {
    crawlerSearch = document.getElementById("crawlerSearch").value.trim();
    renderCrawlerPages();
}

function updateCrawlerSelection() {
    const selected = crawledPages.filter(p => p.selected);
    document.getElementById("crawlerSelectionInfo").textContent = `Selected: ${selected.length} page${selected.length !== 1 ? "s" : ""}`;
    document.getElementById("crawlerScanBtn").disabled = selected.length === 0;
}

function scanSelectedPages() {
    const selectedUrls = crawledPages.filter(p => p.selected).map(p => p.url);
    if (selectedUrls.length === 0) return;

    closeCrawlerModal();
    showScannerModal();
    setScannerLoading(true);
    document.getElementById("scannerUrl").textContent = `${selectedUrls.length} pages`;

    eel.scan_selected_pages(selectedUrls);
}

// ── Folder Organization ──

function downloadSelected() {
    const selected = scannedResources.filter(r => r.selected);
    if (selected.length === 0) return;

    _pendingDownloadResources = selected;
    document.getElementById("folderOrgCount").textContent = selected.length;
    document.getElementById("folderOrgModal").classList.remove("hidden");
}

function closeFolderOrgModal() {
    document.getElementById("folderOrgModal").classList.add("hidden");
    _pendingDownloadResources = [];
}

function confirmOrganizedDownload() {
    const selected = _pendingDownloadResources;
    if (selected.length === 0) return;

    const mode = document.querySelector('input[name="orgMode"]:checked')?.value || "auto";
    let namingRule = "";
    let organize = true;

    if (mode === "auto") {
        namingRule = "";
        organize = true;
    } else if (mode === "category") {
        namingRule = "{domain}/{category}";
        organize = true;
    } else if (mode === "custom") {
        namingRule = document.getElementById("customNamingRule").value.trim() || "{domain}/{path_slug}";
        organize = true;
    } else if (mode === "flat") {
        organize = false;
    }

    const resources = selected.map(r => ({
        url: r.url,
        filename: r.filename,
        category: r.category,
        size: r.size || 0,
        source_page: r.source_page || "",
    }));

    closeFolderOrgModal();
    closeScannerModal();

    eel.download_selected_resources(resources, namingRule, organize);
}

eel.expose(scan_progress);
function scan_progress(data) {
    if (data.stage === "scanning_pages") {
        const el = document.querySelector("#scannerLoading p");
        if (el) {
            el.textContent = `Scanning page ${data.current_page} of ${data.total_pages}...`;
        }
    }
}

// ── Playlist ──

eel.expose(show_playlist);
function show_playlist(playlistTitle, videos) {
    // videos: [{url, title, thumbnail, duration, index}]
    playlistVideos = videos.map(v => ({ ...v, selected: true }));

    document.getElementById("playlistLoading").classList.add("hidden");
    document.getElementById("playlistTitle").textContent = playlistTitle || "Playlist";
    document.getElementById("playlistModal").classList.remove("hidden");
    document.body.style.overflow = "hidden";

    renderPlaylistVideos();
    updatePlaylistSelection();
}

function closePlaylistModal() {
    document.getElementById("playlistModal").classList.add("hidden");
    document.body.style.overflow = "";
    playlistVideos = [];
}

function renderPlaylistVideos() {
    const list = document.getElementById("playlistList");

    list.innerHTML = playlistVideos.map((v, idx) => {
        const selectedClass = v.selected ? " selected" : "";
        const checkSvg = v.selected
            ? `<svg class="w-3 h-3 text-white" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="3" d="M5 13l4 4L19 7"/></svg>`
            : "";

        const durStr = v.duration > 0
            ? `${Math.floor(v.duration / 60)}:${String(v.duration % 60).padStart(2, '0')}`
            : "";

        return `
            <div class="crawler-page-card${selectedClass}" onclick="togglePlaylistVideo(${idx})">
                <div class="page-checkbox">${checkSvg}</div>
                <div class="flex items-center gap-3 flex-1 min-w-0">
                    ${v.thumbnail
                        ? `<img src="${escapeHtml(v.thumbnail)}" class="w-24 h-14 rounded-md object-cover flex-shrink-0 bg-surface-900" loading="lazy" onerror="this.style.display='none'">`
                        : `<div class="w-24 h-14 rounded-md bg-surface-900 flex items-center justify-center flex-shrink-0"><svg class="w-6 h-6 text-gray-600" fill="currentColor" viewBox="0 0 24 24"><path d="M8 5v14l11-7z"/></svg></div>`
                    }
                    <div class="min-w-0 flex-1">
                        <p class="text-sm font-medium truncate text-gray-200" title="${escapeHtml(v.title)}">${escapeHtml(v.title || 'Untitled')}</p>
                        <p class="text-[11px] text-gray-500 mt-0.5">${v.index ? `#${v.index}` : ''} ${durStr ? `· ${durStr}` : ''}</p>
                    </div>
                </div>
            </div>
        `;
    }).join("");
}

function togglePlaylistVideo(index) {
    if (index < 0 || index >= playlistVideos.length) return;
    playlistVideos[index].selected = !playlistVideos[index].selected;
    renderPlaylistVideos();
    updatePlaylistSelection();
}

function playlistSelectAll(checked) {
    playlistVideos.forEach(v => { v.selected = checked; });
    renderPlaylistVideos();
    updatePlaylistSelection();
}

function updatePlaylistSelection() {
    const selected = playlistVideos.filter(v => v.selected);
    document.getElementById("playlistSelectionInfo").textContent =
        `${selected.length} of ${playlistVideos.length} videos selected`;
}

function togglePlaylistTranscriptOpts() {
    const quality = document.getElementById("playlistQuality").value;
    const transcriptOpts = document.getElementById("playlistTranscriptOpts");
    const mutedLabel = document.getElementById("playlistMuted")?.closest("label");
    if (quality === "transcript") {
        transcriptOpts.classList.remove("hidden");
        if (mutedLabel) mutedLabel.classList.add("hidden");
    } else {
        transcriptOpts.classList.add("hidden");
        if (mutedLabel) mutedLabel.classList.remove("hidden");
    }
}

function downloadPlaylistSelected() {
    const selected = playlistVideos.filter(v => v.selected);
    if (selected.length === 0) return;

    const quality = document.getElementById("playlistQuality").value;

    const videos = selected.map(v => ({
        url: v.url,
        title: v.title,
        thumbnail: v.thumbnail,
    }));

    closePlaylistModal();

    if (quality === "transcript") {
        const lang = document.getElementById("playlistTranscriptLang").value;
        const fmt = document.getElementById("playlistTranscriptFormat").value;
        eel.download_playlist_transcripts(videos, lang, fmt);
    } else {
        const muted = document.getElementById("playlistMuted").checked;
        eel.download_playlist(videos, quality, muted);
    }
}

eel.expose(playlist_loading);
function playlist_loading(message) {
    // Open the playlist modal in its loading state (spinner shown, list empty)
    // while the backend fetches the video list.
    const modal = document.getElementById("playlistModal");
    modal.classList.remove("hidden");
    document.body.style.overflow = "hidden";
    document.getElementById("playlistLoading").classList.remove("hidden");
    document.getElementById("playlistList").innerHTML = "";
    document.getElementById("playlistTitle").textContent = "";
    document.getElementById("playlistLoadStatus").textContent = message || "Loading...";
}

eel.expose(playlist_error);
function playlist_error(message) {
    document.getElementById("playlistLoading").classList.add("hidden");
    closePlaylistModal();
    showToast(message || "Playlist failed to load", "error");
}

// ── cURL Import ──
function openCurlModal() {
    document.getElementById("curlModal").classList.remove("hidden");
    document.getElementById("curlInput").value = "";
    setTimeout(() => document.getElementById("curlInput").focus(), 100);
}
function closeCurlModal() {
    document.getElementById("curlModal").classList.add("hidden");
}
function submitCurl() {
    const cmd = document.getElementById("curlInput").value.trim();
    if (!cmd) return;
    closeCurlModal();
    eel.import_curl(cmd);
}
eel.expose(curl_import_success);
function curl_import_success(url, headerCount) {
    showToast(`cURL imported: ${headerCount} headers applied`, "success");
}

// ── Request Inspector ──
let _inspectorUrl = "";

function openInspector() {
    document.getElementById("inspectorModal").classList.remove("hidden");
    document.getElementById("inspectorResults").classList.add("hidden");
    document.getElementById("inspectorLoading").classList.add("hidden");
    const urlInput = document.getElementById("urlInput").value.trim();
    if (urlInput) document.getElementById("inspectorUrl").value = urlInput;
    setTimeout(() => document.getElementById("inspectorUrl").focus(), 100);
}
function closeInspector() {
    document.getElementById("inspectorModal").classList.add("hidden");
}
function runInspect() {
    const url = document.getElementById("inspectorUrl").value.trim();
    if (!url) return;
    _inspectorUrl = url;
    document.getElementById("inspectorLoading").classList.remove("hidden");
    document.getElementById("inspectorResults").classList.add("hidden");
    eel.inspect_url(url);
}

eel.expose(inspection_results);
function inspection_results(data) {
    document.getElementById("inspectorLoading").classList.add("hidden");
    document.getElementById("inspectorResults").classList.remove("hidden");

    if (data.error) {
        document.getElementById("inspectorStatus").innerHTML = `<p class="text-red-400 text-sm font-medium">Error: ${escapeHtml(data.error)}</p>`;
        return;
    }

    // Status
    const statusColor = data.status < 300 ? "text-green-400" : data.status < 400 ? "text-yellow-400" : "text-red-400";
    document.getElementById("inspectorStatus").innerHTML = `
        <div class="flex items-center gap-3">
            <span class="text-2xl font-bold ${statusColor}">${data.status}</span>
            <span class="text-sm text-gray-400">${escapeHtml(data.status_text)}</span>
            <span class="text-xs text-gray-600 font-mono ml-auto truncate max-w-xs">${escapeHtml(data.url)}</span>
        </div>`;

    // Redirects
    const redirEl = document.getElementById("inspectorRedirects");
    if (data.redirects && data.redirects.length > 0) {
        redirEl.classList.remove("hidden");
        redirEl.innerHTML = `<p class="text-[10px] text-gray-500 uppercase tracking-wider mb-2">Redirect Chain (${data.redirects.length})</p>` +
            data.redirects.map(r => `<div class="flex items-center gap-2 text-xs mb-1">
                <span class="text-yellow-400 font-bold">${r.status}</span>
                <span class="text-gray-500">&rarr;</span>
                <span class="text-gray-400 font-mono truncate">${escapeHtml(r.url)}</span>
            </div>`).join("");
    } else {
        redirEl.classList.add("hidden");
    }

    // Info
    document.getElementById("inspContentType").textContent = data.content_type || "Unknown";
    document.getElementById("inspContentLength").textContent = data.content_length_formatted || "Unknown";
    const rangeEl = document.getElementById("inspRangeSupport");
    rangeEl.textContent = data.accepts_ranges ? "Yes (resumable)" : "No";
    rangeEl.className = "text-xs font-medium " + (data.accepts_ranges ? "text-green-400" : "text-red-400");
    document.getElementById("inspServer").textContent = data.server || "Unknown";

    // SSL
    const sslEl = document.getElementById("inspectorSSL");
    if (data.ssl_issuer) {
        sslEl.classList.remove("hidden");
        sslEl.innerHTML = `<p class="text-[10px] text-gray-500 uppercase tracking-wider mb-1">SSL Certificate</p>
            <p class="text-xs text-green-400 font-mono">${escapeHtml(data.ssl_issuer)}</p>`;
    } else {
        sslEl.classList.add("hidden");
    }

    // Headers
    const tbody = document.getElementById("inspHeadersBody");
    const headers = data.headers || {};
    tbody.innerHTML = Object.entries(headers).map(([k, v]) =>
        `<tr class="border-b border-white/5"><td class="px-3 py-1.5 text-omni-400 font-medium whitespace-nowrap">${escapeHtml(k)}</td><td class="px-3 py-1.5 text-gray-400 font-mono break-all">${escapeHtml(v)}</td></tr>`
    ).join("");
}

function inspectorDownload() {
    if (!_inspectorUrl) return;
    closeInspector();
    document.getElementById("urlInput").value = _inspectorUrl;
    startDownload();
}

// ── Advanced Options (Custom Headers) ──
function toggleAdvancedOptions() {
    const panel = document.getElementById("advancedOptions");
    const arrow = document.getElementById("advancedArrow");
    panel.classList.toggle("hidden");
    arrow.style.transform = panel.classList.contains("hidden") ? "" : "rotate(90deg)";
}

function addHeaderRow() {
    const container = document.getElementById("customHeaderRows");
    const row = document.createElement("div");
    row.className = "flex gap-2 items-center mt-1";
    row.innerHTML = `
        <input type="text" placeholder="Header name" class="flex-1 bg-surface-900/80 border border-white/5 rounded-lg px-2 py-1.5 text-xs focus:outline-none glow-input font-mono" data-header-key>
        <input type="text" placeholder="Value" class="flex-1 bg-surface-900/80 border border-white/5 rounded-lg px-2 py-1.5 text-xs focus:outline-none glow-input font-mono" data-header-value>
        <button onclick="removeHeaderRow(this)" class="p-1 text-gray-500 hover:text-red-400"><svg class="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M6 18L18 6M6 6l12 12"/></svg></button>`;
    container.appendChild(row);
}

function removeHeaderRow(btn) {
    const row = btn.parentElement;
    const container = document.getElementById("customHeaderRows");
    if (container.children.length > 1) {
        row.remove();
    } else {
        // Clear instead of remove last row
        row.querySelectorAll("input").forEach(i => i.value = "");
    }
}

function clearCustomHeaders() {
    document.querySelectorAll("#customHeaderRows > div").forEach((row, i) => {
        if (i > 0) row.remove();
        else row.querySelectorAll("input").forEach(input => { input.value = ""; });
    });
}

function getCustomHeaders() {
    const headers = {};
    document.querySelectorAll("#customHeaderRows > div").forEach(row => {
        const key = row.querySelector("[data-header-key]")?.value.trim();
        const val = row.querySelector("[data-header-value]")?.value.trim();
        if (key && val) headers[key] = val;
    });
    return headers;
}

// ── About Dialog ──
function openAbout() {
    document.getElementById("aboutModal").classList.remove("hidden");
    eel.get_about_info();
}
function closeAbout() {
    document.getElementById("aboutModal").classList.add("hidden");
}
eel.expose(show_about);
function show_about(info) {
    document.getElementById("aboutVersion").textContent = `v${info.version}`;
    document.getElementById("aboutPython").textContent = info.python || "—";
    document.getElementById("aboutYtdlp").textContent = info.ytdlp || "—";
    document.getElementById("aboutFfmpeg").textContent = info.ffmpeg || "—";
    document.getElementById("aboutAria2c").textContent = info.aria2c || "—";
    document.getElementById("aboutPlatform").textContent = info.platform || "—";
    document.getElementById("aboutArch").textContent = info.arch || "—";
}

// ── Shortcuts Modal ──
function openShortcuts() {
    document.getElementById("shortcutsModal").classList.remove("hidden");
}
function closeShortcuts() {
    document.getElementById("shortcutsModal").classList.add("hidden");
}

// ── Keyboard Shortcuts ──

document.addEventListener("keydown", (e) => {
    const isInput = e.target.tagName === 'INPUT' || e.target.tagName === 'TEXTAREA' || e.target.tagName === 'SELECT';

    // Escape closes modals
    if (e.key === "Escape") {
        closeSettings();
        closeFormatPicker();
        closeScannerModal();
        closeCrawlerModal();
        closeFolderOrgModal();
        closeScheduler();
        closePlaylistModal();
        closeAnalyzerModal();
        closeCurlModal();
        closeInspector();
        closeAbout();
        closeShortcuts();
        closeStats();
        closeBatchModal();
        document.getElementById("contextMenu").classList.add("hidden");
        if (queuePanelOpen) toggleQueuePanel();
    }

    // ?: show keyboard shortcuts (when not in input)
    if (!isInput && e.key === '?') { openShortcuts(); e.preventDefault(); }

    // /: focus URL input (when not in input)
    if (!isInput && e.key === '/') { document.getElementById("urlInput").focus(); e.preventDefault(); }

    // Ctrl+T: toggle theme
    if ((e.ctrlKey || e.metaKey) && e.key === 't') { toggleTheme(); e.preventDefault(); }

    // Ctrl+V: focus URL input for paste
    if ((e.ctrlKey || e.metaKey) && e.key === "v") {
        if (!isInput) {
            e.preventDefault();
            const input = document.getElementById("urlInput");
            input.focus();
            navigator.clipboard.readText().then(text => {
                if (text && text.trim()) {
                    input.value = text.trim();
                    startDownload();
                }
            }).catch(() => {});
        }
    }

    // Ctrl+S: open scanner
    if ((e.ctrlKey || e.metaKey) && e.key === "s") {
        e.preventDefault();
        scanWebsite();
    }

    // Ctrl+D: toggle queue panel
    if ((e.ctrlKey || e.metaKey) && e.key === "d") {
        e.preventDefault();
        toggleQueuePanel();
    }

    // Delete: cancel selected download
    if (e.key === "Delete" && selectedDownloadId) {
        const dl = downloads.get(selectedDownloadId);
        if (dl && ["downloading", "queued"].includes(dl.status)) {
            cancelDownload(selectedDownloadId);
        }
    }
});

// Close context menu on click outside
document.addEventListener("click", (e) => {
    const menu = document.getElementById("contextMenu");
    if (!menu.contains(e.target)) {
        menu.classList.add("hidden");
    }
});

// ── Onboarding ──

let onboardingSlide = 0;

function showOnboarding() {
    if (localStorage.getItem("frostflow_onboarded")) return;
    const overlay = document.getElementById("onboardingOverlay");
    overlay.classList.remove("hidden");
}

function nextOnboardingSlide() {
    onboardingSlide++;
    updateOnboardingSlides();
}

function prevOnboardingSlide() {
    onboardingSlide--;
    updateOnboardingSlides();
}

function updateOnboardingSlides() {
    const slides = document.querySelectorAll(".onboarding-slide");
    slides.forEach((slide, i) => {
        slide.classList.toggle("active", i === onboardingSlide);
    });
}

function completeOnboarding() {
    localStorage.setItem("frostflow_onboarded", "true");
    const overlay = document.getElementById("onboardingOverlay");
    overlay.style.opacity = "0";
    overlay.style.transition = "opacity 0.3s ease";
    setTimeout(() => {
        overlay.classList.add("hidden");
        overlay.style.opacity = "";
        overlay.style.transition = "";
        document.getElementById("urlInput").focus();
    }, 300);
}

// ── URL Helper Text ──

function updateUrlHelper() {
    const input = document.getElementById("urlInput");
    const helper = document.getElementById("urlHelper");
    if (!helper) return;
    const url = input.value.trim().toLowerCase();

    if (!url) {
        helper.textContent = "Tip: Paste a YouTube playlist, Instagram reel, or any file URL";
        helper.className = "url-helper text-[10px] text-gray-600 mt-2 px-1";
    } else if (url.includes("youtube") && url.includes("playlist")) {
        helper.textContent = "Playlist detected -- you'll be able to select individual videos";
        helper.className = "url-helper text-[10px] text-purple-400/70 mt-2 px-1";
    } else if (url.includes("youtube")) {
        helper.textContent = "YouTube detected -- quality picker will appear";
        helper.className = "url-helper text-[10px] text-red-400/70 mt-2 px-1";
    } else if (url.includes("instagram") || url.includes("tiktok")) {
        helper.textContent = "Social media detected -- will download at best quality";
        helper.className = "url-helper text-[10px] text-pink-400/70 mt-2 px-1";
    } else if (url.includes("playlist")) {
        helper.textContent = "Playlist detected -- you'll be able to select individual videos";
        helper.className = "url-helper text-[10px] text-purple-400/70 mt-2 px-1";
    } else if (url.match(/^https?:\/\//)) {
        helper.textContent = "Try SCAN to find all downloadable files on this page";
        helper.className = "url-helper text-[10px] text-omni-400/50 mt-2 px-1";
    } else {
        helper.textContent = "Tip: Paste a YouTube playlist, Instagram reel, or any file URL";
        helper.className = "url-helper text-[10px] text-gray-600 mt-2 px-1";
    }
}

// ── HTML Analyzer ──

function openAnalyzer() {
    showAnalyzerModal();
}

function showAnalyzerModal() {
    document.getElementById("analyzerModal").classList.remove("hidden");
    document.body.style.overflow = "hidden";
    resetAnalyzer();
    // Focus the textarea after a short delay (modal animation)
    setTimeout(() => {
        document.getElementById("analyzerHtml").focus();
    }, 100);
}

function closeAnalyzerModal() {
    document.getElementById("analyzerModal").classList.add("hidden");
    document.body.style.overflow = "";
}

function resetAnalyzer() {
    document.getElementById("analyzerInput").classList.remove("hidden");
    document.getElementById("analyzerResults").classList.add("hidden");
    document.getElementById("analyzerStats").classList.add("hidden");
    document.getElementById("analyzerHtml").value = "";
    document.getElementById("analyzerSourceUrl").value = "";
}

function analyzeHTML() {
    const html = document.getElementById("analyzerHtml").value.trim();
    if (!html) {
        showToast("Paste some HTML source code first", "warning");
        return;
    }
    const sourceUrl = document.getElementById("analyzerSourceUrl").value.trim();
    showToast("Analyzing HTML...", "info");
    eel.analyze_html(html, sourceUrl);
}

eel.expose(analysis_results);
function analysis_results(data) {
    if (!data) {
        showToast("Analysis returned no results", "warning");
        return;
    }

    // Show results, hide input
    document.getElementById("analyzerInput").classList.add("hidden");
    document.getElementById("analyzerResults").classList.remove("hidden");
    document.getElementById("analyzerStats").classList.remove("hidden");

    const resources = data.resources || [];
    const players = data.players || [];
    const security = data.security || [];
    const meta = data.meta || {};

    // Stats bar
    document.getElementById("analyzerStatResources").textContent = resources.length;
    document.getElementById("analyzerStatPlayers").textContent = players.length;
    document.getElementById("analyzerStatSecurity").textContent = security.length;
    const metaCount = Object.keys(meta).filter(k => meta[k]).length;
    document.getElementById("analyzerStatMeta").textContent = metaCount;

    // ── Downloadable Resources ──
    const resSec = document.getElementById("analyzerResourcesSection");
    const resList = document.getElementById("analyzerResourcesList");
    if (resources.length > 0) {
        resSec.classList.remove("hidden");
        const typeIcons = {
            video: '<svg class="w-3.5 h-3.5 text-blue-400" fill="currentColor" viewBox="0 0 24 24"><path d="M8 5v14l11-7z"/></svg>',
            audio: '<svg class="w-3.5 h-3.5 text-green-400" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 19V6l12-3v13M9 19c0 1.105-1.343 2-3 2s-3-.895-3-2 1.343-2 3-2 3 .895 3 2zm12-3c0 1.105-1.343 2-3 2s-3-.895-3-2 1.343-2 3-2 3 .895 3 2zM9 10l12-3"/></svg>',
            image: '<svg class="w-3.5 h-3.5 text-purple-400" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 16l4.586-4.586a2 2 0 012.828 0L16 16m-2-2l1.586-1.586a2 2 0 012.828 0L20 14m-6-6h.01M6 20h12a2 2 0 002-2V6a2 2 0 00-2-2H6a2 2 0 00-2 2v12a2 2 0 002 2z"/></svg>',
            document: '<svg class="w-3.5 h-3.5 text-yellow-400" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z"/></svg>',
            other: '<svg class="w-3.5 h-3.5 text-gray-400" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M13.828 10.172a4 4 0 00-5.656 0l-4 4a4 4 0 105.656 5.656l1.102-1.101m-.758-4.899a4 4 0 005.656 0l4-4a4 4 0 00-5.656-5.656l-1.1 1.1"/></svg>',
        };
        resList.innerHTML = resources.map((r, i) => {
            const icon = typeIcons[r.type] || typeIcons.other;
            const urlDisplay = (r.url || "").length > 60 ? r.url.substring(0, 57) + "..." : (r.url || "");
            return `<tr class="border-b border-white/5 hover:bg-white/[0.02]">
                <td class="px-4 py-2.5">${icon}</td>
                <td class="px-4 py-2.5 font-mono text-gray-300 max-w-xs truncate" title="${escapeHtml(r.url || "")}">${escapeHtml(urlDisplay)}</td>
                <td class="px-4 py-2.5 text-gray-400">${escapeHtml(r.label || "")}</td>
                <td class="px-4 py-2.5 text-gray-500">${escapeHtml(r.source || "")}</td>
                <td class="px-4 py-2.5 text-right">
                    <button data-link-action="download" data-link="${escapeHtml(r.url || "")}" class="text-omni-400 hover:text-omni-300 transition-colors" title="Download">
                        <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 16v1a3 3 0 003 3h10a3 3 0 003-3v-1m-4-4l-4 4m0 0l-4-4m4 4V4"/></svg>
                    </button>
                </td>
            </tr>`;
        }).join("");
    } else {
        resSec.classList.add("hidden");
    }

    // ── Embedded Players ──
    const plSec = document.getElementById("analyzerPlayersSection");
    const plList = document.getElementById("analyzerPlayersList");
    if (players.length > 0) {
        plSec.classList.remove("hidden");
        plList.innerHTML = players.map(p => {
            const directLink = isWebLink(p.direct_url)
                ? `<a href="${escapeHtml(p.direct_url)}" target="_blank" rel="noopener noreferrer" class="text-omni-400 hover:text-omni-300 text-[10px] underline mt-1 inline-block">Direct link</a>`
                : "";
            return `<div class="glass-card rounded-xl p-4">
                <div class="flex items-center gap-2 mb-2">
                    <span class="text-xs font-semibold text-amber-400">${escapeHtml(p.platform || "Unknown")}</span>
                </div>
                <p class="text-[11px] text-gray-400 font-mono truncate" title="${escapeHtml(p.embed_url || "")}">${escapeHtml(p.embed_url || "")}</p>
                ${directLink}
                ${p.embed_url ? `<button data-link-action="download" data-link="${escapeHtml(p.direct_url || p.embed_url)}" class="mt-2 text-xs text-omni-400 hover:text-omni-300 flex items-center gap-1">
                    <svg class="w-3 h-3" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 16v1a3 3 0 003 3h10a3 3 0 003-3v-1m-4-4l-4 4m0 0l-4-4m4 4V4"/></svg>
                    Download
                </button>` : ""}
            </div>`;
        }).join("");
    } else {
        plSec.classList.add("hidden");
    }

    // ── Security & Safeguards ──
    const secSec = document.getElementById("analyzerSecuritySection");
    const secList = document.getElementById("analyzerSecurityList");
    if (security.length > 0) {
        secSec.classList.remove("hidden");
        const severityColors = { low: "text-green-400 bg-green-500/10 border-green-500/20", medium: "text-yellow-400 bg-yellow-500/10 border-yellow-500/20", high: "text-red-400 bg-red-500/10 border-red-500/20" };
        secList.innerHTML = security.map(s => {
            const colors = severityColors[s.severity] || severityColors.medium;
            const severityLabel = (s.severity || "medium").toUpperCase();
            return `<div class="glass-card rounded-xl p-4 border ${colors.split(" ").pop()}">
                <div class="flex items-center gap-2 mb-2">
                    <span class="text-[10px] font-bold px-1.5 py-0.5 rounded ${colors}">${severityLabel}</span>
                    <span class="text-xs font-semibold text-gray-300">${escapeHtml(s.type || "")}</span>
                </div>
                <p class="text-[11px] text-gray-400 mb-2">${escapeHtml(s.description || "")}</p>
                ${s.evidence ? `<pre class="text-[10px] text-gray-500 bg-surface-900/80 rounded-lg p-2 overflow-x-auto font-mono">${escapeHtml(s.evidence)}</pre>` : ""}
            </div>`;
        }).join("");
    } else {
        secSec.classList.add("hidden");
    }

    // ── Page Meta ──
    const metaSec = document.getElementById("analyzerMetaSection");
    const metaList = document.getElementById("analyzerMetaList");
    if (metaCount > 0) {
        metaSec.classList.remove("hidden");
        let metaHtml = "";
        if (meta.title) metaHtml += `<div><span class="text-gray-500 font-medium">Title:</span> <span class="text-gray-300">${escapeHtml(meta.title)}</span></div>`;
        if (meta.description) metaHtml += `<div><span class="text-gray-500 font-medium">Description:</span> <span class="text-gray-300">${escapeHtml(meta.description)}</span></div>`;
        if (meta.og_title) metaHtml += `<div><span class="text-gray-500 font-medium">OG Title:</span> <span class="text-gray-300">${escapeHtml(meta.og_title)}</span></div>`;
        if (meta.og_image) metaHtml += `<div><span class="text-gray-500 font-medium">OG Image:</span> <span class="text-gray-300 font-mono">${escapeHtml(meta.og_image)}</span></div>`;
        if (meta.og_video) metaHtml += `<div><span class="text-gray-500 font-medium">OG Video:</span> <span class="text-gray-300 font-mono">${escapeHtml(meta.og_video)}</span></div>`;
        if (meta.og_url) metaHtml += `<div><span class="text-gray-500 font-medium">OG URL:</span> <span class="text-gray-300 font-mono">${escapeHtml(meta.og_url)}</span></div>`;
        if (meta.canonical) metaHtml += `<div><span class="text-gray-500 font-medium">Canonical:</span> <span class="text-gray-300 font-mono">${escapeHtml(meta.canonical)}</span></div>`;
        metaList.innerHTML = metaHtml;
    } else {
        metaSec.classList.add("hidden");
    }

    showToast(`Analysis complete: ${resources.length} resources, ${players.length} players, ${security.length} security items`, "success");
}

function analyzerDownloadResource(url) {
    if (!url) return;
    closeAnalyzerModal();
    eel.trigger_download(url);
}

// ── Theme Toggle ──
function initTheme() {
    const saved = localStorage.getItem('frostflow-theme') || 'dark';
    applyTheme(saved);
}

function toggleTheme() {
    const html = document.documentElement;
    const isDark = html.classList.contains('dark');
    applyTheme(isDark ? 'light' : 'dark');
}

function applyTheme(theme) {
    const html = document.documentElement;
    if (theme === 'dark') {
        html.classList.add('dark');
    } else {
        html.classList.remove('dark');
    }
    localStorage.setItem('frostflow-theme', theme);

    // Update icon
    const icon = document.getElementById('themeIcon');
    if (icon) {
        if (theme === 'dark') {
            icon.innerHTML = '<path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M20.354 15.354A9 9 0 018.646 3.646 9.003 9.003 0 0012 21a9.003 9.003 0 008.354-5.646z"/>';
        } else {
            icon.innerHTML = '<path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 3v1m0 16v1m9-9h-1M4 12H3m15.364 6.364l-.707-.707M6.343 6.343l-.707-.707m12.728 0l-.707.707M6.343 17.657l-.707.707M16 12a4 4 0 11-8 0 4 4 0 018 0z"/>';
        }
    }
}

// ── Performance Mode ──
let perfModeActive = false;

function togglePerfMode() {
    perfModeActive = !perfModeActive;
    document.body.classList.toggle('perf-mode', perfModeActive);
    localStorage.setItem('frostflow-perf-mode', perfModeActive ? 'on' : 'off');

    const btn = document.getElementById('perfToggle');
    if (btn) {
        btn.classList.toggle('text-yellow-400', perfModeActive);
        btn.classList.toggle('bg-yellow-500/10', perfModeActive);
        btn.classList.toggle('text-gray-400', !perfModeActive);
        btn.title = perfModeActive ? 'Ludicrous Mode: ON' : 'Ludicrous Mode: OFF';
    }

    showToast(perfModeActive ? 'Ludicrous Mode ON — max performance' : 'Ludicrous Mode OFF', 'info');
}

function initPerfMode() {
    const saved = localStorage.getItem('frostflow-perf-mode');
    if (saved === 'on') {
        perfModeActive = true;
        document.body.classList.add('perf-mode');
        const btn = document.getElementById('perfToggle');
        if (btn) {
            btn.classList.add('text-yellow-400', 'bg-yellow-500/10');
            btn.classList.remove('text-gray-400');
        }
    }
}

// ── Restore Jobs After Start Or Reload ──

let _restoringJobs = false;

eel.expose(load_jobs);
function load_jobs(jobs) {
    let unfinished = 0;
    _restoringJobs = true;
    jobs.forEach(job => {
        const id = job.download_id;
        const p = job.progress || {};
        add_download_card(id, job.title, job.url, p.file_size || job.size || 0, job.can_pause);
        if (p.percent !== undefined && job.status !== "completed") {
            update_progress({ ...p, status: job.status === "running" ? "downloading" : job.status });
        }
        if (job.status === "queued") download_queued(id);
        else if (job.status === "completed") download_completed(id, job.filename, job.hash, job.size);
        else if (job.status === "failed") download_error(id, job.error || "Unknown error", job.error_kind);
        else if (job.status === "cancelled") download_cancelled(id);
        else if (job.status === "paused" || job.status === "interrupted") {
            download_paused(id);
            if (job.status === "interrupted") unfinished++;
        }
    });
    _restoringJobs = false;
    if (unfinished > 0) {
        showToast(`${unfinished} unfinished download${unfinished > 1 ? "s" : ""} from last time. Click resume to continue.`, "info");
    }
}

// Closing the window stops the app, so ask first while work is running
window.addEventListener("beforeunload", (e) => {
    const busy = [...downloads.values()].some(d => d.status === "downloading" || d.status === "queued");
    if (busy) { e.preventDefault(); e.returnValue = ""; }
});

// ── Speed Test ──

function runSpeedTest() {
    const btn = document.getElementById("speedTestBtn");
    if (btn) { btn.textContent = "Testing..."; btn.disabled = true; }
    showToast("Running speed test...", "info");
    eel.run_speed_test();
}

eel.expose(speed_test_result);
function speed_test_result(result) {
    const btn = document.getElementById("speedTestBtn");
    if (btn) { btn.textContent = "Test Speed"; btn.disabled = false; }

    if (result.error) {
        showToast(`Speed test failed: ${result.error}`, "error");
    } else {
        showToast(`Speed test: ${result.speed_formatted} (${result.server}, ${result.duration}s)`, "success");
    }
}

// ── Batch Download Modal ──

let _batchUrls = [];

function showBatchModal(urls) {
    _batchUrls = urls.map((url, i) => ({ url, selected: true, index: i }));
    document.getElementById("batchCount").textContent = `${urls.length} URLs detected`;

    const list = document.getElementById("batchUrlList");
    list.innerHTML = _batchUrls.map((item, i) => {
        const shortUrl = item.url.length > 80 ? item.url.substring(0, 77) + "..." : item.url;
        return `<div class="flex items-center gap-2 glass-card rounded-lg px-3 py-2">
            <input type="checkbox" checked data-batch-idx="${i}" onchange="batchToggleUrl(${i}, this.checked)" class="w-4 h-4 rounded flex-shrink-0">
            <span class="text-xs font-mono text-gray-300 truncate" title="${escapeHtml(item.url)}">${escapeHtml(shortUrl)}</span>
        </div>`;
    }).join("");

    document.getElementById("batchSelectAll").checked = true;
    document.getElementById("batchModal").classList.remove("hidden");
}

function closeBatchModal() {
    document.getElementById("batchModal").classList.add("hidden");
    _batchUrls = [];
}

function batchToggleUrl(index, checked) {
    if (_batchUrls[index]) _batchUrls[index].selected = checked;
}

function batchToggleAll(checked) {
    _batchUrls.forEach(item => item.selected = checked);
    document.querySelectorAll("[data-batch-idx]").forEach(cb => cb.checked = checked);
}

function startBatchDownload() {
    const selected = _batchUrls.filter(item => item.selected);
    if (selected.length === 0) return;

    closeBatchModal();
    document.getElementById("urlInput").value = "";
    updateUrlHelper();

    // Download each selected URL
    selected.forEach(item => {
        eel.trigger_download(item.url);
    });

    showToast(`Starting ${selected.length} downloads`, "success");
}

// ── Initialization ──

window.addEventListener("load", () => {
    initTheme();
    initPerfMode();
    showOnboarding();
    document.getElementById("urlInput").focus();
    setupDragAndDrop();

    // Session timer
    setInterval(updateSessionTimer, 1000);
    updateSessionTimer();

    // Scheduler check
    setInterval(updateScheduleCountdowns, 1000);
    eel.get_scheduled_downloads();

    eel.get_jobs();

    // Slow download warning
    setInterval(() => {
        downloads.forEach((dl, id) => {
            if (dl.status === "downloading" && dl.speedHistory.length > 10) {
                const recentAvg = dl.speedHistory.slice(-5).reduce((a, b) => a + b, 0) / 5;
                if (recentAvg > 0 && recentAvg < 10240 && dl.percent < 90) {
                    // Only warn once per download
                    if (!dl._slowWarned) {
                        showToast(`${dl.filename} is downloading slowly (${formatSpeed(recentAvg)})`, "warning");
                        dl._slowWarned = true;
                    }
                }
            }
        });
    }, 15000);
});
