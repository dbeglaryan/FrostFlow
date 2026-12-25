"""FrostFlow Download Manager — CLI entry point.

Usage:
    frostflow download https://example.com/file.zip
    frostflow batch urls.txt --parallel 5
    frostflow scan https://example.com --filter images
    frostflow crawl https://example.com --depth 3
    frostflow playlist https://youtube.com/playlist?list=...
    frostflow inspect https://example.com/file.zip
    frostflow curl "curl -H 'Auth: token' https://example.com/file.zip"
    frostflow queue list
    frostflow history --last 20
    frostflow server --port 8420
    frostflow config get download_dir
    frostflow config set max_connections_per_download 64
    frostflow version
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
