#!/usr/bin/env python3
"""Daily yt-dlp check + automatic plugin release (used by CI).

What it does, in order:

1. Ask GitHub for the latest *stable* yt-dlp release
   (``GET /repos/yt-dlp/yt-dlp/releases/latest`` — GitHub's "latest"
   endpoint already excludes prereleases/nightlies).
2. Compare it with the version recorded in ``tested-yt-dlp-version.txt``.
   Same (or older) and no ``--force``: print that and stop, exit 0.
3. Newer: the caller (CI) has already installed that exact yt-dlp and run
   the contract test; this script then bumps the plugin patch version in
   ``plugin.json``, records the new tested yt-dlp version, and rebuilds
   ``latest.json`` + the zip via ``make_release.py``.

The workflow then commits those three files, tags ``v<version>`` and
creates the GitHub release itself. (A tag pushed with the workflow's
GITHUB_TOKEN does not trigger the tag-based release workflow, so the
auto-release workflow must publish the release directly.)

Nothing here downloads or bundles yt-dlp into the plugin. CI installs it
only to test against; users keep using their own copy.

Usage:
    python3 auto_release.py --check
        Print latest/tested versions and whether a release is due.
        Writes ``key=value`` lines to $GITHUB_OUTPUT when set.
    python3 auto_release.py --apply --yt-dlp-version 2026.12.12
        Bump plugin patch version, record tested version, rebuild package.
    python3 auto_release.py --check --yt-dlp-version 2026.99.99
        Pretend this is the latest stable (local testing / manual runs).
"""

import argparse
import json
import os
import subprocess
import sys
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
TESTED_FILE = os.path.join(ROOT, "tested-yt-dlp-version.txt")
MANIFEST = os.path.join(ROOT, "plugin.json")
LATEST_RELEASE_API = "https://api.github.com/repos/yt-dlp/yt-dlp/releases/latest"


def parse_version(text):
    """'2026.12.12' -> (2026, 12, 12); tolerant of a leading 'v'."""
    parts = []
    for piece in text.strip().lstrip("v").split("."):
        digits = "".join(ch for ch in piece if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts)


def read_tested_version():
    try:
        with open(TESTED_FILE, encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def fetch_latest_stable():
    request = urllib.request.Request(
        LATEST_RELEASE_API,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "langplayer-plugin-yt-auto-release",
        },
    )
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if token:
        request.add_header("Authorization", "Bearer " + token)
    with urllib.request.urlopen(request, timeout=30) as response:
        data = json.load(response)
    if data.get("prerelease") or data.get("draft"):
        raise SystemExit("Latest yt-dlp release is not stable; refusing.")
    return data["tag_name"].strip().lstrip("v")


def write_outputs(values):
    path = os.environ.get("GITHUB_OUTPUT")
    if not path:
        return
    with open(path, "a", encoding="utf-8") as fh:
        for key, value in values.items():
            fh.write("%s=%s\n" % (key, value))


def bump_patch(version):
    major, minor, patch = (parse_version(version) + (0, 0, 0))[:3]
    return "%d.%d.%d" % (major, minor, patch + 1)


def check(latest, force):
    tested = read_tested_version()
    due = force or not tested or parse_version(latest) > parse_version(tested)
    print("latest stable yt-dlp : %s" % latest)
    print("recorded tested      : %s" % (tested or "(none)"))
    print("release due          : %s" % ("yes" if due else "no"))
    write_outputs(
        {
            "yt_dlp_version": latest,
            "tested_version": tested,
            "release_due": "true" if due else "false",
        }
    )
    return 0


def apply(latest):
    with open(MANIFEST, encoding="utf-8") as fh:
        manifest = json.load(fh)
    old_version = manifest["version"]
    new_version = bump_patch(old_version)
    manifest["version"] = new_version
    with open(MANIFEST, "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, indent=2)
        fh.write("\n")
    with open(TESTED_FILE, "w", encoding="utf-8") as fh:
        fh.write(latest + "\n")
    subprocess.run(
        [sys.executable, os.path.join(ROOT, "make_release.py"),
         "--version", new_version],
        check=True,
    )
    print("plugin version: %s -> %s" % (old_version, new_version))
    print("tested yt-dlp : %s" % latest)
    write_outputs(
        {"plugin_version": new_version, "yt_dlp_version": latest}
    )
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--force", action="store_true",
                        help="release even if the tested version is current")
    parser.add_argument("--yt-dlp-version",
                        help="override the latest-stable lookup (testing)")
    args = parser.parse_args()
    if args.check == args.apply:
        parser.error("pass exactly one of --check or --apply")
    latest = (args.yt_dlp_version or fetch_latest_stable()).strip().lstrip("v")
    if args.check:
        return check(latest, args.force)
    return apply(latest)


if __name__ == "__main__":
    sys.exit(main())
