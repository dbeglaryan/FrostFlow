<p align="center">
  <img src="web/favicon.svg" alt="Frostflow" width="80" height="80">
</p>

<h1 align="center">Frostflow</h1>
<p align="center"><strong>The Universal Download Engine</strong></p>

<p align="center">
  <a href="#"><img src="https://img.shields.io/badge/python-3.10+-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.10+"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-00c9c9?style=flat-square" alt="License MIT"></a>
  <a href="#"><img src="https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-333?style=flat-square" alt="Platform"></a>
  <a href="#"><img src="https://img.shields.io/badge/version-3.0.0-00c9c9?style=flat-square" alt="Version 3.0.0"></a>
</p>

<p align="center">
  A high-performance, multi-connection download manager with a modern glass-morphism UI,<br>
  built-in video extraction, website scanning, REST API, and a professional CLI.
</p>

<p align="center">
  <img src="docs/screenshot.png" alt="Frostflow Screenshot" width="900">
</p>

---

## Table of Contents

- [Features](#features)
- [Quick Start](#quick-start)
- [CLI Usage](#cli-usage)
- [REST API](#rest-api)
- [Keyboard Shortcuts](#keyboard-shortcuts)
- [Configuration](#configuration)
- [Tech Stack](#tech-stack)
- [Contributing](#contributing)
- [License](#license)
- [Credits](#credits)

---

## Features

### Core Download Engine

- **Swarm Engine** -- splits files into chunks downloaded across up to 32 parallel connections
- **AIMD buffer sizing** -- adaptive buffer that ramps aggressively on fast links (up to 16 MB)
- **Write-ahead buffer** -- 128 MB memory pool with 500 ms flush intervals for smooth disk I/O
- **Pause, resume, and auto-retry** -- survives network interruptions with exponential backoff (up to 5 retries). Unfinished downloads are listed again after a restart
- **Honest files** -- an unfinished file ends in `.frostflow.part` and gets its real name only when every byte is on disk. An existing file is never replaced
- **Download queue** -- set how many downloads run at once. Waiting ones can be paused and cancelled
- **Bandwidth limiting** -- global rate limiter
- **Connection scaling** -- automatically adjusts active connections based on server behavior
- **SHA-256 hash verification** -- verify file integrity against expected checksums
- **Proxy support** -- HTTP proxies. SOCKS5 works for video sites only
- **Custom headers and cookies** -- headers for one download, Netscape cookie files, or the logins of your browser if you turn that on
- **SSL certificate control** -- toggle verification for self-signed certificates

Pause keeps the `.frostflow.part` file and Cancel deletes it. Resume continues only when the server proves that the file is still the same one, with an ETag or a Last-Modified date. Otherwise the download starts over. If a site sends a web page in place of a file, for example a sign-in page, the download stops with a message. Use "Save anyway" in the window or `--allow-web-page` on the command line to keep the page.

Headers, proxies and logins that you enter for a download stay with its site. They are never sent to another site after a redirect, and never saved to disk, so after a restart FrostFlow asks for them again.

Video and audio downloads cannot be paused, only cancelled. Until they are finished they stay in a `.frostflow-tmp` folder inside the download folder. FrostFlow does not read the cookies of your browsers unless you turn on "Use my browser's logins" in Settings. A `cookies.txt` file chosen there is used first, and yt-dlp may write updated cookies back to it.

### Video and Media

- **1000+ supported sites** via yt-dlp -- YouTube, Instagram, TikTok, Twitter/X, Reddit, Vimeo, Twitch, SoundCloud, Bandcamp, Bilibili, and more
- **Safe names** -- videos are saved as `Title [id].ext`, so two videos with one title never overwrite each other
- **Playlist downloads** -- fetch entire YouTube playlists with format and quality selection
- **Format picker** -- choose video quality, resolution, and codec before downloading
- **Subtitle downloads** -- embedded or external subtitles with language and auto-generated options
- **Audio extraction** -- extract audio tracks from video URLs
- **Concurrent DASH fragments** -- 16 parallel fragment threads for maximum YouTube throughput
- **Browser cookie extraction** -- Chrome DevTools Protocol extraction bypasses App-Bound Encryption (Chrome v127+)
- **Social media direct download** -- Instagram, TikTok, Twitter/X, Reddit posts download at best quality without prompts

### Website Intelligence

- **Page scanner** -- extracts every downloadable resource from a webpage (images, videos, audio, documents, archives, fonts, streams)
- **Site crawler** -- follows links across an entire site up to configurable depth, and obeys the `robots.txt` rules for all robots or for `frostflow`
- **HTML analyzer** -- paste raw HTML source to extract resources and detect anti-download safeguards (DRM, CAPTCHA, obfuscation, iframe embeds)
- **Resource categorization** -- automatic detection and grouping by file type
- **Thumbnail previews** -- visual resource selection with size and type metadata

### Developer Tools

- **REST API** -- JSON-based HTTP API with endpoints for download, batch, scan, crawl, status, pause, resume, and cancel. Private to your computer and protected by a token
- **Professional CLI** -- rich progress bars, colored output, JSON mode (`--json`), quiet mode (`--quiet`)
- **cURL import** -- paste a cURL command and Frostflow parses headers, method, and URL automatically
- **Request inspector** -- probe any URL to see headers, size, range support, content type, and redirect chain
- **Batch downloads** -- download from a text file of URLs with configurable parallelism
- **Post-download hooks** -- run shell commands on completed files with pattern matching (`*.mp4`, `*.zip`, etc.)
- **Webhook notifications** -- POST JSON payloads to any endpoint on download completion
- **Environment variables** -- hooks receive `OMNI_FILE`, `OMNI_URL`, `OMNI_HASH`, `OMNI_SIZE`, `OMNI_SPEED`
- **History export** -- export download history to JSON or CSV

### User Interface

- **Glass-morphism design** -- frosted-glass panels with blur and glow effects
- **Light and dark mode** -- full theme toggle with persistent preference
- **Ludicrous Mode** -- animated neon effects for the speed display
- **Drag-and-drop** -- drop URLs or files directly into the window
- **Right-click context menu** -- pause and resume (direct downloads only), cancel, copy URL, open file, open folder, remove
- **Keyboard shortcuts** -- full keyboard navigation (see table below)
- **Clipboard monitor** -- automatically detects copied URLs and prompts to download
- **Download queue panel** -- collapsible sidebar showing queued, active, and completed downloads
- **Onboarding flow** -- guided first-run walkthrough
- **Sound notifications** -- Web Audio API chime on download completion

### File Management

- **Auto-categorize** -- sorts completed files into subfolders by type (video, audio, image, document, archive, software)
- **Smart folder organization** -- configurable rules for subfolder routing
- **Post-download compression** -- video compression via ffmpeg (H.265/H.264) and image compression via Pillow (WebP, JPEG). Always makes a new file beside the original and never changes or overwrites a file
- **Resolution capping** -- limit video output to 480p, 720p, 1080p, 1440p, or 4K
- **Quality presets** -- low, medium, and high compression profiles

### Scheduling

- **Time-based downloads** -- start a download at a time you choose. FrostFlow must be open at that time
- **Missed downloads** -- if FrostFlow was closed, the download is listed as missed and starts when you say so

---

## Quick Start

### From Source

```bash
git clone https://github.com/dbeglaryan/frostflow.git
cd frostflow
pip install -r requirements.txt
python main.py
```

### Install as Package

```bash
pip install .
frostflow-gui        # launch the GUI
frostflow version    # verify CLI
```

The GUI opens in a browser window. Paste a URL and press Enter to start downloading.

### Docker (CLI Only)

```bash
docker build -t frostflow .
docker run --rm -v ~/Downloads:/downloads frostflow download https://example.com/file.zip -o /downloads
```

### Launch the CLI

```bash
python omni_dl.py download https://example.com/file.zip
```

---

## CLI Usage

Frostflow ships with a full-featured CLI powered by rich progress bars and structured output.

```bash
# Download a file with 16 connections
frostflow download https://example.com/file.zip --connections 16

# Download a video in 1080p
frostflow download https://youtube.com/watch?v=... --format 1080

# Scan a webpage for all downloadable resources
frostflow scan https://example.com --filter images

# Crawl a website and list all pages
frostflow crawl https://example.com --depth 3

# Download an entire YouTube playlist
frostflow playlist https://youtube.com/playlist?list=... --quality 1080

# Inspect a URL (headers, size, range support)
frostflow inspect https://example.com/file.zip

# Import a cURL command
frostflow curl "curl -H 'Authorization: Bearer xxx' https://api.example.com/file.bin"

# Batch download from a file of URLs
frostflow batch urls.txt --parallel 5

# Start the REST API server
frostflow server --port 8420

# View download history
frostflow history --last 20

# Export history to CSV
frostflow history --export csv --output history.csv

# Manage configuration
frostflow config get download_dir
frostflow config set max_connections_per_download 64

# Show version and system info
frostflow version
```

### CLI Flags

| Flag | Description |
|---|---|
| `-o`, `--output` | Output directory |
| `-c`, `--connections` | Number of parallel connections |
| `--format` | Video sites only: `best` (default), `1080`, `720`, `480`, `audio`, or a yt-dlp format selector |
| `-H`, `--header` | Custom HTTP header (`"Key: Value"`) |
| `-f`, `--filename` | Force output filename. Not for video sites |
| `--allow-web-page` | Save the reply even if the site sends a web page in place of the file |
| `--json` | Machine-readable JSON output, one event per line. Unknown values are `null` |
| `--quiet` | Suppress all non-error output |

**Exit codes:** `0` everything worked, `1` something failed, `2` an option or value cannot be used, `3` the batch file cannot be read, `4` the server refused the file, or a page could not be read.

If you stop a file download with Ctrl+C, the same command continues it. Video sites accept only the headers `Cookie`, `User-Agent`, `Referer` and `Accept-Language`, because others would be sent to every server the video comes from.

A batch file has one URL per line. Add `--filename NAME` after a URL to choose its name.

---

## REST API

Start the API server:

```bash
frostflow server --port 8420
```

The server listens on `127.0.0.1`, so only this computer can reach it. Every request needs the token from `~/.frostflow/api_token`, which is created on the first start. Delete the file and restart to get a new token, or set `FROSTFLOW_API_TOKEN` to choose your own (20 characters or more).

To let other devices in, pass an address, for example `--host 0.0.0.0`. The token is still required. Traffic is not encrypted, so do this only on a network you trust. In Docker you need `--host 0.0.0.0` and `-p 8420:8420`, and a container makes a new token each time unless you pass `-e FROSTFLOW_API_TOKEN=...`.

`dest` and `subfolder` must stay inside your `download_dir`. Requests from web pages are refused, and bodies must be sent as `application/json`.

### Endpoints

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/api/health` | Health check |
| `POST` | `/api/download` | Start a download (`{"url": "...", "connections": 16}`) |
| `POST` | `/api/batch` | Batch download (`{"urls": [...]}`) |
| `POST` | `/api/scan` | Scan a page for resources (`{"url": "..."}`) |
| `POST` | `/api/crawl` | Crawl a website (`{"url": "...", "depth": 3}`) |
| `GET` | `/api/status` | Status of all downloads, also unfinished ones from before |
| `GET` | `/api/status/{id}` | Status of a specific download |
| `POST` | `/api/download/{id}/pause` | Pause a file download |
| `POST` | `/api/download/{id}/resume` | Continue or retry a download |
| `DELETE` | `/api/download/{id}` | Cancel a download and delete its partial file |

Pause and cancel answer `200` when it is done, `202` when the download is still stopping, and `409` when it is not possible, for example because the download has ended.

### Example

```bash
# Start a download via the API
TOKEN=$(cat ~/.frostflow/api_token)
curl -X POST http://localhost:8420/api/download \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"url": "https://example.com/file.zip", "connections": 16}'

# Check status
curl -H "Authorization: Bearer $TOKEN" http://localhost:8420/api/status
```

---

## Keyboard Shortcuts

| Key | Action |
|---|---|
| `/` | Focus the URL input |
| `?` | Open keyboard shortcuts reference |
| `Ctrl+V` | Paste URL and start download |
| `Ctrl+T` | Toggle light/dark theme |
| `Ctrl+S` | Open page scanner |
| `Ctrl+D` | Toggle download queue panel |
| `Delete` | Cancel selected download |
| `Escape` | Close any open modal or panel |

---

## Configuration

Configuration is stored at `~/.frostflow/config.json`. Download history and state are stored in an SQLite database at `~/.frostflow/frostflow_state.db`.

### Key Options

| Option | Default | Description |
|---|---|---|
| `download_dir` | `~/Downloads` | Default download directory |
| `max_connections_per_download` | `32` | Parallel connections per file |
| `max_concurrent_downloads` | `5` | Simultaneous download slots |
| `bandwidth_limit` | `0` (unlimited) | Global rate limit in bytes/sec |
| `max_retries` | `5` | Retry attempts per chunk |
| `auto_categorize` | `true` | Sort files into type subfolders |
| `auto_compress` | `false` | Compress media after download |
| `compress_format` | `webp` | Image compression format |
| `clipboard_monitor` | `false` | Watch clipboard for URLs |
| `read_browser_cookies` | `false` | Let the window use the logins of an installed browser for video sites. The command line and the REST server never do |
| `proxy` | `null` | HTTP proxy URL. SOCKS5 works for video sites only |
| `post_download_hooks` | `[]` | Shell commands to run on completion |
| `webhook_url` | `""` | POST notifications on completion |
| `sound_on_complete` | `true` | Play chime on completion |

Edit via CLI:

```bash
frostflow config set bandwidth_limit 10485760   # 10 MB/s limit
frostflow config set max_connections_per_download 64
frostflow config set auto_compress true
```

---

## Tech Stack

| Component | Technology |
|---|---|
| Language | Python 3.10+ |
| GUI Framework | Eel (Chrome/Edge webview) |
| HTTP Engine | aiohttp (async, connection pooling) |
| Database | SQLite (WAL mode) |
| Video Extraction | yt-dlp |
| HTML Parsing | BeautifulSoup4 |
| CLI Output | Rich (progress bars, tables, panels) |
| Image Processing | Pillow |
| Video Compression | ffmpeg (external) |
| Frontend | Tailwind CSS, vanilla JavaScript |
| Packaging | PyInstaller |

---

## Contributing

Contributions are welcome. Please follow these guidelines:

1. Fork the repository and create a feature branch.
2. Write clear, descriptive commit messages.
3. Follow the existing code style -- async/await patterns, type hints where present, logging via the `logging` module.
4. Test your changes. The codebase uses `asyncio` extensively; ensure async paths are properly awaited.
5. Submit a pull request with a description of what changed and why.

### Development Setup

```bash
git clone https://github.com/dbeglaryan/frostflow.git
cd frostflow
pip install -e .
python main.py
```

### Reporting Issues

Open an issue with:
- Steps to reproduce
- Expected vs. actual behavior
- Python version and OS
- Relevant log output

---

## License

MIT License. See [LICENSE](LICENSE) for the full text.

---

## Credits

Built by [CipherForces](https://cipherforces.com).
