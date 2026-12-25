# FrostFlow guide

The keys of the window, the command line, the local server and the settings file. What FrostFlow does and how to install it is in the [README](../README.md).

- [The window](#the-window)
- [The command line](#the-command-line)
- [The local server](#the-local-server), also with [Docker](#docker)
- [Settings file](#settings-file)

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
