# Changelog

## 3.1.0 (not released yet)

Files are never silently damaged, buttons say only what is true, and the window has a new look.

### Before you update
- FrostFlow needs Python 3.11 or newer, because yt-dlp does. The new Windows program needs no Python
- The local REST server needs a token, so existing scripts have to send it. See below
- Settings that never did anything are gone: `clipboard_monitor`, `schedule`, `max_redirects`, `use_aria2c`, `aria2c_connections`, `auto_compress`, `compress_images`, `compress_videos`, `compress_max_resolution`, `compress_format`, `scheduler_enabled`, `scheduler_check_interval`, `sound_on_complete`, `notification_on_complete` and `subtitle_lang`. They are ignored in an old file, and `config set` refuses a name it does not know

### New look
- The window is rebuilt: downloads first, and the tools for pages and links on a page of their own
- It works without the internet. Before, its styles and font came from two web servers
- Everything works with the keyboard and has a name for screen readers. Text has enough contrast in the dark and the light look, and nothing is cut off in a narrow window or at 400% zoom
- Dark, light, or the same as the computer. The choice and the sound are remembered. Before, they were forgotten at each start
- A setting counts at once, and a wrong value says why it was not saved. Saving no longer overwrites changes made in the file by hand
- Paste several links into the link field, or anywhere in the window, to pick from a list
- The kinds of files and the small pictures in "Find files on a page" work
- A page or site that cannot be read says why, with the reason from the server. An answer that comes late no longer replaces the results of a newer search
- "Show in folder" opens the folder of that file
- "Remove from the list" takes away finished and failed downloads
- Gone, because they did nothing or only decorated: Ludicrous Mode, the queue panel, the session clock, automatic compression, the subtitle language in Settings and the welcome tour

### Installing
- `pip install .` works, and the window opens from any folder
- A program folder for Windows, with everything but ffmpeg inside
- yt-dlp comes with the JavaScript parts that YouTube needs. `frostflow version` and Settings show them, and say when yt-dlp is old
- The licence is MIT everywhere. Before, one file said something else

### Downloads

- An unfinished download ends in `.frostflow.part`. It gets its real name only when it is complete
- Progress is saved only for bytes that are on disk, so a crash or a killed app cannot leave a damaged file that looks complete
- Resume never joins two versions of a file. A server that sends no ETag and no Last-Modified date starts over
- Such a file is loaded over one connection, so a change on the server in the middle cannot damage it either
- A file that the server packs on the way, although it was asked not to, is unpacked before it is saved
- A reply without a length that is shorter than the size the server named before is tried again
- A video with a piece that cannot be loaded is a failure. Before, the piece was left out and the video counted as finished
- Very long names in any alphabet are shortened, and a file called `nul.txt` or `con` is saved as a normal file on every Windows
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
- ffmpeg no longer opens black windows on Windows

### Downloads in the window
- "Simultaneous downloads" works. Waiting downloads can be paused and cancelled
- The window keeps answering during lookups, scans, downloads and conversions
- Pause and Cancel take effect within a second for files. The card says so only once it is true
- Resume and Retry continue the same download with its own link, headers, format and folder
- Unfinished downloads are listed after a restart. Reloading the window stops nothing, and closing it asks first
- Scheduled downloads run, also after a restart. Missed ones are listed and start only when you say so
- Several video links wait for their quality choice one after the other
- Reading the cookies of your browsers is off until you turn it on in Settings
- Headers typed in the form go with that one download only
- Webhooks and hooks run once per finished file, with its final path
- Other web pages cannot use the window's local server, and text from web pages can no longer run as code

### REST server: this breaks existing scripts
- It listens on `127.0.0.1` only. Pass `--host` to let other devices in
- Every request needs the token from `~/.frostflow/api_token` or `FROSTFLOW_API_TOKEN`
- It writes only inside `download_dir`
- Cancel stops the transfer and deletes the partial file. New: pause and resume
- Video links go to yt-dlp in place of saving the web page

### Command line and scanner
- Headers and the cURL proxy are really sent. They are dropped when a redirect leaves the site
- New `--format`. Video quality is the best available by default, where it often was 360p before. Merging needs ffmpeg
- `--audio-only` gives an MP3 when ffmpeg is found
- `--json` is valid JSON on every line, arrives while the work runs, and uses `null` for unknown values
- Exit codes tell the truth: failed downloads in `scan --download`, bad batch lines and playlist entries without a link give 1, an option or value that cannot work gives 2, a page that cannot be read gives 4
- `history --export` works and holds every record unless you pass `--last`
- Output to a file or pipe works on Windows
- A batch file may hold apostrophes and be saved as UTF-8 with BOM or UTF-16. `--organize` and `--quiet` work
- `~` means your home folder in every option and setting. Older versions may have put files in a folder named `~` inside the folder you ran the command from. Move them with your file manager
- `robots.txt` rules for other bots no longer stop the crawler, and `Allow`, `*`, `$` and `Crawl-delay` work
- A page that cannot be read is an error and no longer an empty result

Logins inside links are removed from the database, the log and error texts. Headers, proxies and logins are never saved, so after a restart you have to add such a link again.

`--filename sub/x.zip` now gives `sub_x.zip`. Use `--output sub`.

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
