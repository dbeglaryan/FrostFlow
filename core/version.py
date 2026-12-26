"""The version of FrostFlow, and of the programs it works with. The number is written only here."""

__version__ = "3.1.0"


def _ytdlp():
    from datetime import date
    try:
        import yt_dlp
    except ImportError:
        return "not installed"
    version = yt_dlp.version.__version__
    try:
        age = (date.today() - date(*map(int, version.split(".")[:3]))).days
    except ValueError:
        return version
    if age < 60:
        return version
    return f"{version}, {age} days old. Video sites may need a newer one"


def _javascript():
    """YouTube needs a JavaScript runtime. yt-dlp looks for Deno."""
    try:
        from yt_dlp.utils._jsruntime import DenoJsRuntime
        info = DenoJsRuntime().info
        if info and not info.supported:
            return f"Deno {info.version}, too old for YouTube"
        return f"Deno {info.version}" if info else "Deno not found. YouTube may not work fully"
    except Exception:  # private part of yt-dlp, it may move
        return "not known"


def _ffmpeg():
    import subprocess
    from .compressor import NO_WINDOW, _get_ffmpeg_exe
    try:
        done = subprocess.run([_get_ffmpeg_exe("ffmpeg"), "-version"], capture_output=True, text=True,
                              timeout=5, creationflags=NO_WINDOW)
        return done.stdout.split()[2] if done.returncode == 0 else "not found"
    except (OSError, IndexError, subprocess.TimeoutExpired):
        return "not found. Videos cannot be joined with their sound"


def system_facts():
    """[name, value] rows for the About page and `frostflow version`."""
    import platform
    return [
        ["yt-dlp", _ytdlp()],
        ["JavaScript", _javascript()],
        ["ffmpeg", _ffmpeg()],
        ["Python", platform.python_version()],
        ["System", f"{platform.system()} {platform.release()} ({platform.machine()})"],
    ]
