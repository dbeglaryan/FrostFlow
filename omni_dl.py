"""OMNI Download Manager — CLI entry point.

Usage:
    python omni_dl.py download https://example.com/file.zip
    python omni_dl.py batch urls.txt --parallel 5
    python omni_dl.py scan https://example.com --filter images
    python omni_dl.py crawl https://example.com --depth 3
    python omni_dl.py playlist https://youtube.com/playlist?list=...
    python omni_dl.py inspect https://example.com/file.zip
    python omni_dl.py curl "curl -H 'Auth: token' https://example.com/file.zip"
    python omni_dl.py queue list
    python omni_dl.py history --last 20
    python omni_dl.py server --port 8420
    python omni_dl.py config get download_dir
    python omni_dl.py config set max_connections_per_download 64
    python omni_dl.py version
"""

import sys
import os

# Ensure the parent directory is in the path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core.api import cli_main


def main():
    from core.api import cli_main
    import sys
    sys.exit(cli_main())


if __name__ == "__main__":
    sys.exit(cli_main())
