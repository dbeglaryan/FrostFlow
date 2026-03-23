#!/usr/bin/env python3
"""Build script for Frostflow — packages the app into a standalone executable."""
import os
import sys
import subprocess
import shutil


def build():
    """Build Frostflow into a standalone executable using PyInstaller."""
    print("=" * 60)
    print("  Frostflow — Universal Download Engine")
    print("  Build Script v3.0")
    print("=" * 60)

    # Check PyInstaller
    try:
        import PyInstaller
        print(f"  PyInstaller: {PyInstaller.__version__}")
    except ImportError:
        print("  PyInstaller not found. Installing...")
        subprocess.check_call([sys.executable, "-m", "pip", "install", "pyinstaller"])

    root = os.path.dirname(os.path.abspath(__file__))
    dist_dir = os.path.join(root, "dist")
    build_dir = os.path.join(root, "build")

    # Clean previous builds
    for d in [dist_dir, build_dir]:
        if os.path.exists(d):
            shutil.rmtree(d)
            print(f"  Cleaned: {d}")

    # Build command
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--name=Frostflow",
        "--onedir",
        "--windowed",
        "--noconfirm",
        "--clean",
        # Include web assets
        f"--add-data={os.path.join(root, 'web')}{os.pathsep}web",
        # Hidden imports
        "--hidden-import=eel",
        "--hidden-import=bottle",
        "--hidden-import=aiohttp",
        "--hidden-import=aiosqlite",
        "--hidden-import=yt_dlp",
        "--hidden-import=PIL",
        "--hidden-import=bs4",
        "--hidden-import=lxml",
        "--hidden-import=engineio",
        "--hidden-import=socketio",
        # Collect all eel files
        "--collect-all=eel",
        # Entry point
        os.path.join(root, "main.py"),
    ]

    # Add icon if available
    icon_path = os.path.join(root, "web", "icon.ico")
    if os.path.exists(icon_path):
        cmd.insert(-1, f"--icon={icon_path}")

    print("\n  Building executable...\n")
    subprocess.check_call(cmd)

    print("\n" + "=" * 60)
    print(f"  Build complete!")
    print(f"  Output: {os.path.join(dist_dir, 'Frostflow')}")
    print("=" * 60)


if __name__ == "__main__":
    build()
