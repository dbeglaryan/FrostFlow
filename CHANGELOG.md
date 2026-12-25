# Changelog

## Unreleased

- An unfinished download ends in `.frostflow.part`. It gets its real name only when it is complete
- Progress is saved only for bytes that are on disk, so a crash or a killed app cannot leave a damaged file that looks complete
- Resume never joins two versions of a file. A server that sends no ETag and no Last-Modified date starts over
- Downloads with the same name never overwrite each other, also when they run at the same time
- Cancel deletes the unfinished file and is no longer reported as completed
- A sign-in or error page is no longer saved as the file. Use "Save anyway" or `--allow-web-page` to keep it
- A link works again after its retries ran out
- Large files on a slow disk no longer fill the memory
- Video and audio files are saved as `Title [id].ext`. Two videos with one title no longer overwrite each other
- Open, Convert and Compress find a file after it was sorted into its folder
- Video, audio and transcript downloads appear in history and statistics, and hooks run for them
- Cancel stops a video at once, also when auto-retry is on
- Pause is hidden for video and audio, because it threw the download away
- A `cookies.txt` file chosen in Settings now works for videos and wins over browser cookies
- Unfinished videos stay in a `.frostflow-tmp` folder and not among your files. A stopped command line video download starts again from zero
- Command line and REST results give the full path of a video
- Compress makes a new `_compressed` file and never replaces the original
- Compress leaves multi-page, animated and 16-bit images alone and says why
- Compressed videos keep every audio and subtitle track. AVI, WMV, FLV and WebM become MKV
- Compress no longer hangs, and the window stays usable while it runs
- Convert never overwrites an existing file, and its menu opens
- Compression quality set in Settings now works. Old values are carried over

Unfinished files from 3.0.0 cannot be continued safely. They stay where they are, and the download starts over under a new name.

## 3.0.0 (2026-03-23)

Initial public release.

### Core Engine
- Multi-connection parallel downloads (up to 32 connections per file)
- AIMD adaptive buffer scaling with 50ms target latency
- Write-ahead buffering (128MB pool) for async disk I/O
- IDM-style work-stealing for slower chunks
- Pause/resume with chunk-level persistence in SQLite
- Resume interrupted downloads on app restart
- Auto-retry failed downloads
- Bandwidth limiting (global and per-download)
- SHA-256 hash verification on completion
- Duplicate detection before download

### Video and Media
- YouTube, Instagram, TikTok, Twitter, and 1000+ sites via yt-dlp
- YouTube playlist support with video selection and quality picker
- Subtitle download with language selection
- Audio extraction (MP3) from any video
- Muted video download option
- Social media auto-download (skip quality picker)
- aria2c acceleration (16 connections per fragment)
- Browser cookie extraction via Chrome DevTools Protocol

### Website Intelligence
- Website Scanner: deep media detection (lazy-load, srcset, JSON-LD, CSS backgrounds, iframe embeds)
- Site Crawler: BFS with configurable depth, robots.txt compliance
- HTML Analyzer: paste raw source to find hidden media, detect DRM/CAPTCHA/obfuscation/fingerprinting

### Developer Tools
- REST API with endpoints for download, scan, crawl, status, cancel
- CLI with 12 commands, rich progress bars, JSON output mode, exit codes
- cURL import (parse headers, cookies, auth tokens)
- Request inspector (probe URL for headers, redirects, SSL, range support)
- Custom HTTP headers per download
- Post-download shell hooks with pattern matching and variable substitution
- Webhook notifications (POST JSON on completion)
- Download history export (CSV/JSON)

### UI/UX
- Light and dark mode with localStorage persistence
- Ludicrous Mode (disable animations for max performance)
- Onboarding flow for first-time users
- Right-click context menu on download cards
- Download type icons (video/audio/image/document/archive)
- Tabbed settings (General, Video, Compression, Developer)
- About dialog with system info
- Keyboard shortcuts modal
- Window title shows download progress
- Batch URL paste with preview modal
- Download speed test
- Statistics dashboard (lifetime stats, top domains, activity chart)
- Notification sound options (chime, bell, success, none)
- Drag-and-drop URL support
- URL input contextual helper text

### File Management
- Auto-categorize downloads by file type
- Smart folder organization with custom naming rules
- Video compression (H.265/H.264 via ffmpeg)
- Image compression (WebP/JPEG via Pillow)
- Download scheduling

### Security Fixes
- Command injection prevention in post-download hooks (shlex.quote)
- Webhook URL scheme validation (SSRF prevention)
- Cross-platform path handling (no hardcoded Windows paths)
