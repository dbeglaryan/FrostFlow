<p align="center"><img src="docs/logo.svg" width="96" height="96" alt=""></p>

<h1 align="center">FrostFlow</h1>

<p align="center">Downloads files, videos and playlists, fast and without damaged files.</p>

<p align="center">
  <a href="https://github.com/dbeglaryan/frostflow/actions/workflows/ci.yml"><img src="https://github.com/dbeglaryan/frostflow/actions/workflows/ci.yml/badge.svg" alt="Build"></a>
  <img src="https://img.shields.io/badge/python-3.11%2B-2657C4?style=flat" alt="Python 3.11 or newer">
  <a href="LICENSE"><img src="https://img.shields.io/badge/licence-MIT-2657C4?style=flat" alt="MIT licence"></a>
  <img src="https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-2657C4?style=flat" alt="Windows, macOS and Linux">
</p>

<picture>
  <source media="(prefers-color-scheme: light)" srcset="docs/downloads-light.png">
  <img src="docs/downloads-dark.png" width="1280" alt="FrostFlow with three running downloads, their speed and the time left, and paused and finished ones below">
</picture>

FrostFlow is a window, a command line program and a small local server that share one download engine. It runs on your computer, has no account, and sends nothing about you anywhere.

## Install

### Windows, without Python

1. Take `FrostFlow-...-windows.zip` from the [releases](https://github.com/dbeglaryan/frostflow/releases) and unpack it.
2. Start `FrostFlow.exe` in the folder `FrostFlow`.

The program is not signed, so Windows may warn you. Choose **More info**, then **Run anyway**. The window needs Chrome or Edge, which Windows already has.

### Windows, macOS and Linux, with Python 3.11 or newer

```bash
git clone https://github.com/dbeglaryan/frostflow.git
pipx install ./frostflow
```

This gives you two commands: `frostflow-gui` opens the window and `frostflow` is the command line. Without pipx, use `pip install ./frostflow` in a virtual environment. The window opens in Chrome, Chromium or Edge, and otherwise in your standard browser.

### ffmpeg

Install [ffmpeg](https://ffmpeg.org/download.html) as well. FrostFlow needs it to join picture and sound of videos, to save MP3 files, to convert, and to make smaller copies of videos. Without it, plain files still download, and videos only in the qualities that hold picture and sound together.

`frostflow version` shows what is installed.

## What it does

**Downloads**

- Splits a file into parts and loads them over up to 64 connections. 32 is the default
- Pauses and continues file downloads, also after a restart or a crash. It continues only when the server proves that the file is still the same. Otherwise it starts over
- An unfinished file ends in `.frostflow.part`. It gets its real name when every byte is on disk. An existing file is never replaced
- Runs as many downloads at once as you choose. The others wait for their turn
- Says so when a site sends a web page, such as a sign-in page, in place of the file
- Works out the SHA-256 checksum of each file, sorts files into folders by kind, and can limit the speed of each file

**Videos**

- Uses [yt-dlp](https://github.com/yt-dlp/yt-dlp), which knows many video sites. Which ones work changes from week to week
- Asks which quality you want, or takes only the sound, or the transcript. Playlists let you pick the videos
- Saves `Title [id].ext`, so two videos with one title never overwrite each other

**Finding files**

- Lists the pictures, videos and files of a web page, so you can pick what to download
- Follows the links of a site and obeys its `robots.txt`
- Reads page source that you paste, and checks a single link

**After a download**

- Converts videos and sound, and makes smaller copies of videos and pictures. The original always stays
- Runs your own commands, or calls a webhook, for each finished file. This works for the window only

The window works without the internet for everything of its own: fonts, icons and styles are inside. It works with the keyboard and in a narrow window, and has a dark and a light look.

### Good to know

- Videos and sound cannot be paused, only cancelled.
- Scheduled downloads start only while FrostFlow is open. If it was closed, they are listed as missed.
- Logins, headers and proxies of a download are never saved. After a restart, add such a link again.
- FrostFlow does not read the cookies of your browser unless you turn that on in Settings.
- A few servers name neither a version nor a date for a file. FrostFlow then uses one connection, because parts of an old and a new version would look alike. Such a download starts over after a pause.
- SOCKS5 proxies work for video sites only.

Download only what you are allowed to. The rules of a site and the rights of authors still apply.

## The window

| Key | What it does |
|---|---|
| `/` | Go to the link field |
| `Ctrl+V` | Download the link you copied. Several links are shown first |
| `Ctrl+K` | Find a download |
| `Delete` | Cancel the download that has the focus |
| `Shift+F10` or right click | Open the menu of a download |
| `Esc` | Close what is on top |
| `?` | Help |

You can also drop a link, or a `.txt` file with one link on each line, on the window.

## The command line

```bash
frostflow download https://example.com/file.zip --output ~/Downloads
frostflow download "https://www.youtube.com/watch?v=..." --format 1080
frostflow playlist "https://www.youtube.com/playlist?list=..." --quality 720 --select 1-5
frostflow batch links.txt --parallel 5
frostflow scan https://example.com/gallery --filter images --download
frostflow crawl https://example.com --depth 2
frostflow inspect https://example.com/file.zip
frostflow curl "curl -H 'Authorization: Bearer ...' https://example.com/file.zip"
frostflow history --last 20
frostflow history --export csv --output history.csv
frostflow config set max_connections_per_download 16
frostflow version
```

`frostflow download --help` lists every option of a command. The most useful ones:

| Option | What it does |
|---|---|
| `-o`, `--output` | Folder for the file |
| `-f`, `--filename` | Name of the file. Not for video sites |
| `-c`, `--connections` | Number of connections |
| `-H`, `--header` | A header, `"Name: value"`. It is never sent to another site |
| `--format` | Video sites only: `best`, `1080`, `720`, `480`, `audio`, or a yt-dlp format |
| `--allow-web-page` | Save the reply even if it is a web page |
| `--json` | One JSON object on each line |
| `--quiet` | Only errors |

**Exit codes:** `0` everything worked, `1` something failed, `2` an option or value cannot be used, `3` the batch file cannot be read, `4` the server refused the file, or a page could not be read.

After Ctrl+C, the same command continues a file. A batch file has one link on each line. Add `--filename NAME` after a link to choose its name. Video sites accept only the headers `Cookie`, `User-Agent`, `Referer` and `Accept-Language`.

## The local server

```bash
frostflow server --port 8420
```

It listens on `127.0.0.1`, so only this computer can reach it. Every request needs the token from the file `~/.frostflow/api_token`, which is made at the first start. Delete the file and restart to get a new one, or set `FROSTFLOW_API_TOKEN` to your own (20 characters or more).

```bash
TOKEN=$(cat ~/.frostflow/api_token)
curl -X POST http://localhost:8420/api/download \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"url": "https://example.com/file.zip"}'
```

| Request | What it does |
|---|---|
| `GET /api/health` | Says that the server is there |
| `POST /api/download` | Starts a download: `{"url": "...", "connections": 16}` |
| `POST /api/batch` | Starts several: `{"urls": ["...", "..."]}` |
| `POST /api/scan` | Lists the files of a page: `{"url": "..."}` |
| `POST /api/crawl` | Lists the pages of a site: `{"url": "...", "depth": 3}` |
| `GET /api/status`, `GET /api/status/{id}` | State of all downloads, or of one |
| `POST /api/download/{id}/pause` | Pauses a file |
| `POST /api/download/{id}/resume` | Continues or repeats a download |
| `DELETE /api/download/{id}` | Cancels it and deletes the unfinished file |

Pause and cancel answer `200` when it is done, `202` while it is still stopping, and `409` when it is not possible. `dest` and `subfolder` must stay inside your download folder.

`--host 0.0.0.0` lets other devices in. The token is still needed, but the traffic is not encrypted, so do this only in a network you trust.

### Docker

The image holds the command line and the server, and ffmpeg.

```bash
docker build -t frostflow .
docker run --rm -v "$PWD:/downloads" frostflow download https://example.com/file.zip -o /downloads
docker run --rm -p 127.0.0.1:8420:8420 -e FROSTFLOW_API_TOKEN=... frostflow server --host 0.0.0.0
```

## Settings file

The window has the common settings. All of them are in `~/.frostflow/config.json`, beside the list of downloads and the history. These can only be changed in the file or with `frostflow config set`:

| Name | Default | What it is |
|---|---|---|
| `max_retries` | `5` | How often a part of a file is tried again |
| `proxy` | `null` | Address of a proxy, `http://host:port` |
| `ssl_verify` | `true` | Check certificates. Turn it off only for a server you know |
| `min_speed_limit` | `1024` | Connections slower than this many bytes per second are replaced. `0` means never |
| `post_download_hooks` | `[]` | Commands for finished files, see below |

A command runs for each file whose name fits its pattern:

```json
{ "post_download_hooks": [{ "pattern": "*.zip", "command": "my-program {file}" }] }
```

It can use `{file}`, `{filename}`, `{url}`, `{hash}`, `{size}`, `{speed}` and `{duration}`, and gets the same facts as `OMNI_FILE`, `OMNI_URL`, `OMNI_HASH`, `OMNI_SIZE` and `OMNI_SPEED`.

The packaged Windows program writes its messages to `~/.frostflow/frostflow.log`.

## Help and development

Something does not work? [Open an issue](https://github.com/dbeglaryan/frostflow/issues) with the output of `frostflow version`. For a security problem, read [SECURITY.md](SECURITY.md). [CONTRIBUTING.md](CONTRIBUTING.md) says how to run the tests and build the program.

## Licence

FrostFlow has the [MIT licence](LICENSE). The fonts Figtree and Geist Mono have the SIL Open Font License, and the icons are from [Lucide](https://lucide.dev), ISC licence. Their texts are beside them in `web`.
