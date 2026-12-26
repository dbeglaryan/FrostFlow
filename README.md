<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="docs/images/logo-on-light.svg">
    <img src="docs/images/logo-on-dark.svg" width="320" alt="FrostFlow">
  </picture>
</h1>

<p align="center">Downloads files, videos and playlists fast, and calls a file finished only when every byte is there.</p>

<p align="center">
  <a href="https://github.com/dbeglaryan/FrostFlow/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/dbeglaryan/FrostFlow/ci.yml?branch=main&amp;label=build&amp;style=flat&amp;color=2A3CA6" alt="Build"></a>
  <a href="https://github.com/dbeglaryan/FrostFlow/releases/latest"><img src="https://img.shields.io/github/v/release/dbeglaryan/FrostFlow?label=release&amp;style=flat&amp;color=2A3CA6" alt="Latest release"></a>
  <a href="#install"><img src="https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-2A3CA6?style=flat" alt="Windows, macOS and Linux"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/licence-MIT-2A3CA6?style=flat" alt="MIT licence"></a>
</p>

<p align="center">
  <a href="https://github.com/dbeglaryan/FrostFlow/releases/latest">Download</a> &nbsp;·&nbsp;
  <a href="#what-it-does">What it does</a> &nbsp;·&nbsp;
  <a href="#install">Install</a> &nbsp;·&nbsp;
  <a href="docs/USAGE.md">Guide</a>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="docs/images/downloads-light.png">
    <img src="docs/images/downloads-dark.png" width="100%" alt="The FrostFlow window: three running downloads with speed and time left, a paused one and two finished ones">
  </picture>
</p>

FrostFlow is a window, a command line program and a small local server that share one download engine. It runs on your computer, has no account, and sends nothing about you anywhere.

## What it does

### Whole files only

An unfinished file ends in `.frostflow.part` and gets its real name when every byte is on disk. If a site sends a sign-in page in place of your file, FrostFlow says so. File downloads can be paused and continued, also after a restart or a crash.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="docs/images/whole-files-light.png">
    <img src="docs/images/whole-files-dark.png" width="100%" alt="A download with a problem: the site sent a web page, not a file, with the buttons Find files on this page and Save the page anyway. Below it a paused and a finished download">
  </picture>
</p>

### Videos, sound and playlists

Paste a link and choose the quality, only the sound, or the transcript. From a playlist you pick the videos you want. The video part is [yt-dlp](https://github.com/yt-dlp/yt-dlp), which knows many video sites.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="docs/images/video-light.png">
    <img src="docs/images/video-dark.png" width="400" alt="A question before a video starts: video, sound or transcript, the quality, and subtitles">
  </picture>&nbsp;
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="docs/images/playlist-light.png">
    <img src="docs/images/playlist-dark.png" width="400" alt="A playlist with small pictures, where five of six videos are picked">
  </picture>
</p>

### Find files on a page

Give FrostFlow the address of a page. It lists the pictures, videos, sound and documents it finds there, and you tick what you want. It can also follow the links of a site, in the window up to 500 pages, and it obeys `robots.txt`.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="docs/images/find-files-light.png">
    <img src="docs/images/find-files-dark.png" width="100%" alt="Eleven files found on a page, sorted into pictures, videos, sound, documents and archives, with four pictures picked">
  </picture>
</p>

### Later, at a time you choose

Put a big download on the schedule for tonight. It starts at that time if FrostFlow is open. If it was closed, the download is listed as missed, and you can start it by hand.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="docs/images/schedule-light.png">
    <img src="docs/images/schedule-dark.png" width="100%" alt="The schedule with three downloads, each with its day, its time and the time until it starts">
  </picture>
</p>

### Dark, light, wide or narrow

The window follows the look of your computer and fits beside your other work. It works with the keyboard alone. The history keeps what you finished, one click away from a second download.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="docs/images/narrow-downloads-light.png">
    <img src="docs/images/narrow-downloads-dark.png" width="400" alt="The list of downloads in a narrow window">
  </picture>&nbsp;
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="docs/images/narrow-history-light.png">
    <img src="docs/images/narrow-history-dark.png" width="400" alt="The history in a narrow window, with sizes, speeds and times">
  </picture>
</p>

<details>
<summary><b>Everything it does</b></summary>

#### Downloads

- Splits a file into parts and loads them over up to 64 connections. 32 is the default
- Continues a file only when the server proves that it is still the same. Otherwise it starts over
- Never replaces an existing file
- Runs as many downloads at once as you choose. The others wait for their turn
- Works out the SHA-256 checksum of each file, sorts files into folders by kind, and can limit the speed of each file

#### Videos

- Saves `Title [id].ext`, so two videos with one title never overwrite each other
- Which video sites work changes from week to week

#### Finding files

- Lists the pictures, videos and files of a web page, so you can pick what to download
- Follows the links of a site and obeys its `robots.txt`
- Reads page source that you paste, and checks a single link

#### After a download

- Converts videos and sound, and makes smaller copies of videos and pictures. The original always stays
- Runs your own commands, or calls a webhook, for each finished file. This works for the window only

The window works without the internet for everything of its own: fonts, icons and styles are inside.

</details>

## Install

| System | What to do |
|---|---|
| **Windows** | Take `FrostFlow-<version>-windows.zip` from the [latest release](https://github.com/dbeglaryan/FrostFlow/releases/latest), unpack it, and start `FrostFlow.exe` in the folder `FrostFlow`. No Python needed |
| **Windows, macOS, Linux** with Python 3.11 or newer | Take `frostflow-<version>-py3-none-any.whl` from the [latest release](https://github.com/dbeglaryan/FrostFlow/releases/latest) and run `pipx install frostflow-<version>-py3-none-any.whl` beside it. `frostflow-gui` opens the window |

**The Windows program is not signed**, so Windows may warn you. Choose **More info**, then **Run anyway**. The window needs Chrome or Edge, which Windows already has. On other systems it opens in Chrome, Chromium or Edge, and otherwise in your standard browser.

**Install [ffmpeg](https://ffmpeg.org/download.html) as well.** FrostFlow needs it to join picture and sound of videos, to save MP3 files, to convert, and to make smaller copies of videos. Without it, plain files still download, and videos only in the qualities that hold picture and sound together.

<details>
<summary><b>With Python: the two commands, and installing from the source</b></summary>

`frostflow-gui` opens the window and `frostflow` is the command line. `frostflow version` shows what is installed.

To install the newest source:

```bash
git clone https://github.com/dbeglaryan/FrostFlow.git
pipx install ./FrostFlow
```

Without pipx, use `pip install` in a virtual environment.

</details>

## Command line and server

```bash
frostflow download https://example.com/file.zip --output ~/Downloads
frostflow playlist "https://www.youtube.com/playlist?list=..." --quality 720 --select 1-5
frostflow scan https://example.com/gallery --filter images --download
```

The [guide](docs/USAGE.md) has the rest: [keys of the window](docs/USAGE.md#the-window), [all commands](docs/USAGE.md#the-command-line), [the local server](docs/USAGE.md#the-local-server), [Docker](docs/USAGE.md#docker) and [the settings file](docs/USAGE.md#settings-file).

## Good to know

- Videos and sound cannot be paused, only cancelled.
- Which video sites work depends on yt-dlp and changes often.
- Scheduled downloads start only while FrostFlow is open. If it was closed, they are listed as missed.
- Logins, headers and proxies of a download are never saved. After a restart, add such a link again.
- FrostFlow does not read the cookies of your browser unless you turn that on in Settings.
- A few servers name neither a version nor a date for a file. FrostFlow then uses one connection, because parts of an old and a new version would look alike. Such a download starts over after a pause.
- SOCKS5 proxies work for video sites only.

Download only what you are allowed to. The rules of a site and the rights of authors still apply.

## Help, security and licence

- **Something does not work?** [Open an issue](https://github.com/dbeglaryan/FrostFlow/issues) with the output of `frostflow version`.
- **Contributing:** [CONTRIBUTING.md](CONTRIBUTING.md) says how to run the tests and build the program.
- **Security:** please report problems privately, as [SECURITY.md](SECURITY.md) says.
- **Licence:** [MIT](LICENSE). The fonts Figtree and Geist Mono have the SIL Open Font License, and the icons are from [Lucide](https://lucide.dev), ISC licence. Their texts are beside them in `web`.
