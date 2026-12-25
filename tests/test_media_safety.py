"""Compress and Convert must never change, replace or overwrite a user's file.

These tests go through main.py, the way the page does. Every test also checks
that the source file still has the same bytes.
"""

import json
import os
import shutil
import subprocess
import sys
import threading

import pytest
from PIL import Image

from core import compressor
from core.config import Config, clean_quality
from core.utils import move_no_replace
from tests.conftest import import_main

main = import_main()

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
LIMIT = 60  # seconds before a media job counts as hung


class FakeEel:
    """Records every call to the page. Runs spawned jobs at once."""

    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        def call(*args):
            self.calls.append((name, args))
            return lambda *a: None
        return call

    def spawn(self, fn, *args):
        fn(*args)

    def named(self, name):
        return [args for n, args in self.calls if n == name]


@pytest.fixture
def page(monkeypatch):
    """Fake page. Kills any ffmpeg a failed test leaves behind."""
    fake, started, real_popen = FakeEel(), [], subprocess.Popen

    class SpyPopen(real_popen):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            started.append(self)

    monkeypatch.setattr(main, "eel", fake)
    monkeypatch.setattr(subprocess, "Popen", SpyPopen)
    yield fake
    for proc in started:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def run(fn, *args):
    """Run fn, but fail instead of waiting for ever."""
    box = {}

    def work():
        try:
            fn(*args)
        except BaseException as exc:
            box["error"] = exc

    t = threading.Thread(target=work, daemon=True)
    t.start()
    t.join(LIMIT)
    assert not t.is_alive(), f"still running after {LIMIT} s"
    if "error" in box:
        raise box["error"]


def compress(path, quality="medium"):
    run(main._run_compress, "d1", str(path), quality)


def remember(path, dl_id="d1"):
    """What a finished download leaves in the database."""
    main._run_state(lambda s: s.record_completed(dl_id, "http://127.0.0.1/x", str(path), 1))


def convert(path, target):
    remember(path)
    run(main.convert_file, "d1", target)


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *map(str, args)], check=True)


def streams(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", str(path)],
                         capture_output=True, encoding="utf-8", check=True).stdout
    return [(s["codec_type"], s.get("codec_name", "unknown")) for s in json.loads(out)["streams"]]


def decode_errors(path):
    done = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-f", "null", "-"], capture_output=True, check=True)
    return len(done.stderr.splitlines())


def noise(size=(320, 320), mode="RGB"):
    w, h = size
    return Image.frombytes(mode, size, os.urandom(w * h * len(Image.new(mode, (1, 1)).getbands())))


def names(folder):
    return sorted(p.name for p in folder.iterdir())


# ── Images ──

@pytest.mark.parametrize("name, magic, result", [
    ("a.png", b"RIFF", "a_compressed.webp"),
    ("a.bmp", b"\xff\xd8", "a_compressed.jpg"),
    ("a.jpg", b"\xff\xd8", "a_compressed.jpg"),
])
def test_image_original_is_kept_and_extension_matches(page, tmp_path, name, magic, result):
    src = tmp_path / name
    noise().save(src, **({"quality": 100} if name.endswith("jpg") else {}))
    before = src.read_bytes()
    compress(src, "low")
    assert src.read_bytes() == before
    assert names(tmp_path) == sorted([name, result])
    assert (tmp_path / result).read_bytes().startswith(magic)


def _multipage(p):
    noise().save(p, save_all=True, append_images=[noise() for _ in range(4)])


def _deep_rgb_png(p):
    """48-bit PNG. Pillow opens it as plain RGB. It cannot write one, so build it."""
    import struct
    import zlib
    w = h = 64
    raw = b"".join(b"\0" + os.urandom(w * 6) for _ in range(h))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    p.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 16, 2, 0, 0, 0))
                  + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


@pytest.mark.parametrize("name, make, word", [
    ("scan.tiff", _multipage, "5 pages"),
    ("anim.png", _multipage, "5 pages"),
    ("anim.webp", _multipage, "5 pages"),
    ("depth.png", lambda p: Image.frombytes("I;16", (64, 64), os.urandom(8192)).save(p), "8 bits"),
    ("deep.png", _deep_rgb_png, "8 bits"),
])
def test_lossy_images_are_refused_with_a_reason(page, tmp_path, name, make, word):
    src = tmp_path / name
    make(src)
    before = src.read_bytes()
    compress(src)
    assert src.read_bytes() == before
    assert names(tmp_path) == [name]
    (_id, message, skipped), = page.named("compression_failed")
    assert word in message and skipped is True


def test_transparent_tiff_keeps_alpha(page, tmp_path):
    src = tmp_path / "alpha.tiff"
    noise(mode="RGBA").save(src)
    compress(src)
    with Image.open(tmp_path / "alpha_compressed.webp") as img:
        assert img.mode == "RGBA" and img.getchannel("A").getextrema() != (255, 255)


def test_png_colour_key_keeps_transparency(page, tmp_path):
    """Pillow opens this PNG as plain RGB and would drop the transparent colour."""
    img = noise()
    img.paste((255, 0, 255), (0, 0, 320, 160))
    img.save(tmp_path / "key.png", transparency=(255, 0, 255))
    compress(tmp_path / "key.png")
    with Image.open(tmp_path / "key_compressed.webp") as out:
        assert out.mode == "RGBA" and out.getchannel("A").getextrema() == (0, 255)


def test_colour_profile_survives(page, tmp_path):
    from PIL import ImageCms
    icc = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    for name, out in (("p.jpg", "p_compressed.jpg"), ("q.png", "q_compressed.webp")):
        noise().save(tmp_path / name, icc_profile=icc)
        compress(tmp_path / name, "low")
        with Image.open(tmp_path / out) as img:
            assert img.info.get("icc_profile") == icc


def test_existing_compressed_file_is_not_touched(page, tmp_path):
    mine = tmp_path / "trip_compressed.jpg"
    mine.write_bytes(b"my own file")
    noise().save(tmp_path / "trip.jpg", quality=100)
    compress(tmp_path / "trip.jpg", "low")
    assert mine.read_bytes() == b"my own file"
    assert names(tmp_path) == ["trip.jpg", "trip_compressed (1).jpg", "trip_compressed.jpg"]
    assert page.named("compression_complete")[0][3] == "trip_compressed (1).jpg"


def test_no_copy_when_it_would_be_larger(page, tmp_path):
    src = tmp_path / "small.jpg"
    noise().save(src, quality=20)
    compress(src, "high")
    assert names(tmp_path) == ["small.jpg"]
    assert "already small" in page.named("compression_failed")[0][1]


def test_failed_save_leaves_nothing_behind(page, tmp_path, monkeypatch):
    src = tmp_path / "a.png"
    noise().save(src)

    def broken(self, fp, **kw):
        with open(fp, "wb") as f:
            f.write(b"half")
        raise OSError("disk full")
    monkeypatch.setattr(Image.Image, "save", broken)
    compress(src)
    assert names(tmp_path) == ["a.png"]
    assert "disk full" in page.named("compression_failed")[0][1]


# ── Compress looks files up by download id ──

def test_compress_uses_the_final_path_not_the_name(page, tmp_path, monkeypatch):
    """An older file with the same name in the download folder is never picked."""
    old, new = tmp_path / "photo.png", tmp_path / "Image" / "photo.png"
    new.parent.mkdir()
    noise((400, 400)).save(old)
    noise().save(new)
    monkeypatch.setitem(main.cfg._data, "download_dir", str(tmp_path))
    remember(new, "d9")
    run(main.compress_file, "d9")
    assert names(tmp_path) == ["Image", "photo.png"]
    assert names(new.parent) == ["photo.png", "photo_compressed.webp"]


def test_missing_file_and_wrong_type_are_reported(page, tmp_path):
    """Each failure must reach the card so the spinner stops."""
    run(main.compress_file, "gone")
    (tmp_path / "song.mp3").write_bytes(b"x")
    compress(tmp_path / "song.mp3")
    first, second = page.named("compression_failed")
    assert "could not be found" in first[1] and "not .mp3" in second[1]


def test_lookup_works_while_a_scan_loop_is_running(page, tmp_path):
    """A site scan calls the page from inside its asyncio loop, so a click can land there."""
    import asyncio
    noise().save(tmp_path / "a.png")
    remember(tmp_path / "a.png")

    async def scan():
        main.compress_file("d1")
    run(lambda: asyncio.new_event_loop().run_until_complete(scan()))
    assert page.named("compression_complete")


def test_a_failing_lookup_is_reported(page, monkeypatch):
    def broken(_id):
        raise OSError("database is locked")
    monkeypatch.setattr(main, "_find_download", broken)
    run(main.compress_file, "d1")
    run(main.convert_file, "d1", "mp3")
    assert "locked" in page.named("compression_failed")[0][1]
    assert "locked" in page.named("show_error")[0][0]


# ── Video ──

SRC = ("-f", "lavfi", "-i", "testsrc2=s=320x180:r=25:d=3")
TONE = ("-f", "lavfi", "-i", "sine=d=3")


@pytest.fixture
def srt(tmp_path_factory):
    p = tmp_path_factory.mktemp("subs") / "s.srt"
    p.write_text("1\n00:00:00,000 --> 00:00:02,000\nhello\n")
    return p


@needs_ffmpeg
@pytest.mark.parametrize("ext, codecs", [
    (".mp4", ["-c:v", "libx264", "-qp", "5"]),
    (".m4v", ["-c:v", "libx264", "-qp", "5"]),
    (".mov", ["-c:v", "libx264", "-qp", "5"]),
    (".mkv", ["-c:v", "libx264", "-qp", "5"]),
    (".avi", ["-c:v", "mpeg4", "-q:v", "1", "-c:a", "mp3"]),
    (".wmv", ["-q:v", "1"]),
    (".flv", ["-c:v", "flv", "-q:v", "1", "-ar", "44100"]),
    (".webm", ["-c:v", "libvpx", "-b:v", "8M", "-deadline", "realtime"]),
])
def test_every_video_type_finishes_and_plays(page, tmp_path, ext, codecs):
    """The title holds a byte that cp1252 cannot decode."""
    src = tmp_path / f"in{ext}"
    ffmpeg(*SRC, *TONE, *codecs, "-metadata", "title=\u0141\u00f3d\u017a", src)
    before = src.read_bytes()
    compress(src)
    assert src.read_bytes() == before
    assert page.named("compression_failed") == []
    out = tmp_path / page.named("compression_complete")[0][3]
    assert out.suffix == (ext if ext in (".mp4", ".m4v", ".mov") else ".mkv")
    assert names(tmp_path) == sorted([src.name, out.name])
    assert sorted(t for t, c in streams(out) if c != "unknown") == ["audio", "video"]
    # ffmpeg's own WebM test clip already gives one Opus warning, so compare with the source
    assert decode_errors(out) <= decode_errors(src)


@needs_ffmpeg
@pytest.mark.parametrize("ext, sub", [(".mkv", "srt"), (".mp4", "mov_text")])
def test_all_audio_and_subtitle_tracks_are_kept(page, tmp_path, srt, ext, sub):
    src = tmp_path / f"multi{ext}"
    ffmpeg(*SRC, *TONE, *TONE, "-i", srt, "-i", srt, "-map", "0", "-map", "1", "-map", "2", "-map", "3", "-map", "4",
           "-c:v", "libx264", "-qp", "5", "-c:a", "aac", "-c:s", sub, src)
    compress(src)
    out = streams(tmp_path / f"multi_compressed{ext}")
    assert out[1:] == streams(src)[1:]


@needs_ffmpeg
@pytest.mark.parametrize("ext", [".mp4", ".mkv"])
def test_cover_art_is_kept(page, tmp_path, ext):
    cover, src = tmp_path / "c.jpg", tmp_path / f"v{ext}"
    noise((64, 64)).save(cover)
    if ext == ".mkv":
        art = ["-attach", cover, "-metadata:s:t", "mimetype=image/jpeg", "-metadata:s:t", "filename=cover.jpg"]
    else:
        art = ["-i", cover, "-map", "0", "-map", "1", "-c:v:1", "copy", "-disposition:v:1", "attached_pic"]
    ffmpeg(*SRC, *art, "-c:v:0", "libx264", "-qp", "5", src)
    compress(src)
    assert [c for _t, c in streams(tmp_path / f"v_compressed{ext}")] == ["hevc", "mjpeg"]


@needs_ffmpeg
def test_damaged_video_is_reported_not_published(page, tmp_path):
    src = tmp_path / "dmg.mkv"
    ffmpeg(*SRC, *TONE, "-c:v", "libx264", "-qp", "5", src)
    data = bytearray(src.read_bytes())
    data[len(data) // 3:] = bytes(len(data) - len(data) // 3)
    src.write_bytes(data)
    compress(src)
    assert names(tmp_path) == ["dmg.mkv"]
    assert src.read_bytes() == data
    assert page.named("compression_complete") == []
    assert page.named("compression_failed")


@needs_ffmpeg
def test_timeout_stops_ffmpeg_and_removes_the_partial_file(tmp_path):
    tmp = tmp_path / ".frostflow-x.mkv"
    with pytest.raises(RuntimeError, match="stopped after"):
        compressor.run_ffmpeg(["-re", "-f", "lavfi", "-i", "testsrc2=d=60", str(tmp)], timeout=1.5)
    compressor.discard(str(tmp))
    assert names(tmp_path) == []


@needs_ffmpeg
def test_resolution_cap(tmp_path):
    src = tmp_path / "big.mp4"
    ffmpeg("-f", "lavfi", "-i", "testsrc2=s=1280x720:d=1", "-qp", "5", src)
    run(lambda: compressor.compress_video(str(src), max_resolution="480p"))
    out = compressor._probe_video(str(tmp_path / "big_compressed.mp4"))
    assert compressor._get_video_resolution(out) == (854, 480)


@needs_ffmpeg
def test_closing_the_app_stops_ffmpeg_and_removes_the_partial_file(tmp_path):
    code = (
        "import sys, threading, time\n"
        "from core import compressor as c\n"
        "tmp = c.temp_beside(sys.argv[1])\n"
        "args = ['-re', '-f', 'lavfi', '-i', 'testsrc2=d=60', '-flush_packets', '1', tmp]\n"
        "threading.Thread(target=c.run_ffmpeg, args=(args,), daemon=True).start()\n"
        "import os\n"
        "end = time.time() + 20\n"
        "while not os.path.exists(tmp) and time.time() < end: time.sleep(0.1)\n"
        "print(os.path.exists(tmp), next(iter(c._running)).pid)\n"
        "sys.exit()\n"
    )
    done = subprocess.run([sys.executable, "-c", code, str(tmp_path / "v.mkv")],
                          capture_output=True, text=True, timeout=LIMIT)
    assert done.stdout.startswith("True"), done.stderr
    assert names(tmp_path) == []


def test_no_ffmpeg_starts_while_the_app_closes(monkeypatch):
    """A queued Convert starts as soon as the job before it is killed."""
    monkeypatch.setattr(compressor, "_closing", True)
    with pytest.raises(RuntimeError, match="closing"):
        compressor.run_ffmpeg(["-version"])


# ── Convert ──

@needs_ffmpeg
def test_convert_does_not_overwrite(page, tmp_path):
    ffmpeg(*SRC, *TONE, tmp_path / "song.mp4")
    (tmp_path / "song.mp3").write_bytes(b"my own song")
    convert(tmp_path / "song.mp4", "mp3")
    assert (tmp_path / "song.mp3").read_bytes() == b"my own song"
    assert streams(tmp_path / "song (1).mp3") == [("audio", "mp3")]
    dl_id, name = page.named("download_completed")[0]
    assert name == "song (1).mp3"
    assert main._find_download(dl_id) == str(tmp_path / "song (1).mp3")  # Open works on the new card


@needs_ffmpeg
def test_failed_convert_leaves_existing_files_and_no_leftovers(page, tmp_path):
    ffmpeg(*SRC, tmp_path / "silent.mp4")  # no audio, so MP3 must fail
    (tmp_path / "silent.mp3").write_bytes(b"mine")
    convert(tmp_path / "silent.mp4", "mp3")
    assert (tmp_path / "silent.mp3").read_bytes() == b"mine"
    assert names(tmp_path) == ["silent.mp3", "silent.mp4"]
    assert page.named("download_error")


@pytest.mark.parametrize("target", ["mp4", "../evil", "exe"])
def test_convert_refuses_same_or_unknown_format(page, tmp_path, target):
    (tmp_path / "v.mp4").write_bytes(b"x")
    convert(tmp_path / "v.mp4", target)
    assert page.named("show_error") and not page.named("add_download_card")
    assert names(tmp_path) == ["v.mp4"]


# ── File names ──

def test_publish_is_safe_when_many_jobs_want_one_name(tmp_path):
    def job(i):
        tmp = tmp_path / f"t{i}"
        tmp.write_text(str(i))
        move_no_replace(str(tmp), str(tmp_path), "out.txt")
    threads = [threading.Thread(target=job, args=(i,)) for i in range(20)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(int(p.read_text()) for p in tmp_path.glob("out*.txt")) == list(range(20))
    assert len(names(tmp_path)) == 20


def test_publish_steps_past_a_folder_with_the_same_name(tmp_path):
    (tmp_path / "out.mkv").mkdir()
    (tmp_path / "tmp").write_text("x")
    assert move_no_replace(str(tmp_path / "tmp"), str(tmp_path), "out.mkv").endswith("out (1).mkv")


def test_folder_run_twice_makes_one_copy_each(tmp_path):
    noise().save(tmp_path / "a.png")
    _multipage(tmp_path / "b.tiff")
    first = compressor.compress_folder(str(tmp_path))
    second = compressor.compress_folder(str(tmp_path))
    assert (first["files_processed"], first["files_skipped"], first["errors"]) == (1, 1, 0)
    assert second["files_processed"] == 0
    assert names(tmp_path) == ["a.png", "a_compressed.webp", "b.tiff"]


# ── Settings ──

@pytest.mark.parametrize("stored, used", [
    ("fast", "high"), ("balanced", "medium"), ("max", "low"),
    ("low", "low"), ("medium", "medium"), ("high", "high"), ("nonsense", "medium"), (None, "medium"), ([], "medium"),
])
def test_old_quality_names_are_carried_over(tmp_path, monkeypatch, stored, used):
    assert clean_quality(stored) == used
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"compress_quality": stored}))
    monkeypatch.setattr("core.config.CONFIG_PATH", str(path))
    assert Config().load().get("compress_quality") == used


def test_settings_round_trip(page, tmp_path, monkeypatch):
    monkeypatch.setattr("core.config.CONFIG_PATH", str(tmp_path / "config.json"))
    monkeypatch.setattr(main, "cfg", Config().load())
    main.save_settings({"compress_quality": "low", "subtitle_lang": "fr", "auto_compress": True})
    main.get_settings()
    shown = page.named("load_settings")[0][0]
    assert (shown["compress_quality"], shown["subtitle_lang"], shown["auto_compress"]) == ("low", "fr", True)


def test_page_offers_only_known_quality_names():
    import re
    html = open("web/index.html", encoding="utf-8").read()
    select = re.search(r'id="settCompressQuality".*?</select>', html, re.S).group(0)
    assert set(re.findall(r'value="(\w+)"', select)) == set(compressor.VIDEO_QUALITY_PRESETS)
