"""How finished files reach the user's folder without replacing anything.

yt-dlp jobs download into a private folder, <download_dir>/.frostflow-tmp/<job id>/.
Nothing another job or the user owns is in there, so names cannot clash while the
download, the merge and the subtitles are being written. A finished file is then
moved to a free name. The private folder sits inside the download folder so the
move is a rename on the same drive.
"""

import gc
import logging
import os
import shutil
import time

from .utils import get_category_folder, move_no_replace

log = logging.getLogger("frostflow.media")

WORK_DIR = ".frostflow-tmp"
SIDECAR_EXTS = (".srt", ".vtt", ".ass", ".ssa", ".ttml", ".lrc", ".json3", ".srv3")


class MediaWorkdir:
    """Private folder for one yt-dlp job."""

    def __init__(self, dest_folder, job_id):
        self.dest = os.path.abspath(os.path.expanduser(dest_folder))
        self.path = os.path.join(self.dest, WORK_DIR, job_id)
        self.finals = []  # filled by yt-dlp after merge, conversion and moves
        self.keep = False

    def ydl_opts(self, suffix=""):
        # Title and id are cut by bytes so the name fits every file system.
        return {
            "paths": {"home": self.path},
            "outtmpl": f"%(title).100B [%(id).40B]{suffix}.%(ext)s",
            "post_hooks": [self._finished],
        }

    def _finished(self, path):
        """yt-dlp finished this file. Mark the folder so a crash cannot cost it."""
        self.finals.append(path)
        self._mark_keep()

    def _mark_keep(self):
        try:
            open(os.path.join(self.path, "KEEP"), "w").close()
        except OSError as e:
            log.warning(f"Could not mark {self.path}: {e}")

    def publish(self, categorize=True):
        """Move every finished file to the user's folder. Return the new paths."""
        saved = [self.publish_one(p, categorize)
                 for p in dict.fromkeys(self.finals) if os.path.exists(p)]
        if not saved:
            raise RuntimeError("The download finished but no file was saved")
        return saved

    def publish_one(self, path, categorize=True):
        folder = os.path.join(self.dest, get_category_folder(path)) if categorize else self.dest
        try:
            final = move_no_replace(path, folder, os.path.basename(path))
        except OSError as e:
            self.keep = True  # never delete a finished download
            raise RuntimeError(f"Downloaded, but it could not be moved to {folder} ({e}). It is at {path}") from e
        # Subtitles follow the video and take the same name.
        stem = os.path.splitext(os.path.basename(path))[0]
        new_stem = os.path.splitext(os.path.basename(final))[0]
        for name in os.listdir(os.path.dirname(path)):
            if name.startswith(stem + ".") and name.lower().endswith(SIDECAR_EXTS):
                try:
                    move_no_replace(os.path.join(os.path.dirname(path), name),
                                    os.path.dirname(final), new_stem + name[len(stem):])
                except OSError as e:
                    log.warning(f"Could not move subtitle {name}: {e}")
        return final

    def close(self):
        """Delete partial files. A finished file that could not be moved stays."""
        if self.keep:
            self._mark_keep()
            return
        for _ in range(3):
            shutil.rmtree(self.path, ignore_errors=True)
            if not os.path.exists(self.path):
                break
            # A cancelled stream can leave yt-dlp's part file open until its frames
            # are collected. Windows cannot delete an open file.
            gc.collect()
        try:
            os.rmdir(os.path.dirname(self.path))  # only works when no other job is running
        except OSError:
            pass


def clean_stale_workdirs(dest_folder, max_age=86400):
    """Remove job folders left by a crash. Called once at startup."""
    root = os.path.join(os.path.abspath(os.path.expanduser(dest_folder)), WORK_DIR)
    if not os.path.isdir(root):
        return
    try:
        names = os.listdir(root)
    except OSError as e:
        log.warning(f"Could not read {root}: {e}")
        return
    for name in names:
        folder = os.path.join(root, name)
        try:
            if os.path.exists(os.path.join(folder, "KEEP")):
                log.warning(f"Finished downloads are waiting in {folder}")
                continue
            newest = max([os.path.getmtime(folder)]
                         + [os.path.getmtime(os.path.join(folder, f)) for f in os.listdir(folder)])
            if time.time() - newest > max_age:
                shutil.rmtree(folder, ignore_errors=True)
        except OSError:
            continue
    try:
        os.rmdir(root)
    except OSError:
        pass
