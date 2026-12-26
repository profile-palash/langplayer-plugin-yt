#!/usr/bin/env python3
"""Weekly managed-tool pin check + automatic plugin release (used by CI).

What it does, in order:

1. Ask GitHub for the latest stable yt-dlp and Deno releases.
2. Compare them with the versions pinned in ``tools.json``.
3. If either is newer, refresh official per-asset checksums, bump the
   plugin patch version, and rebuild ``latest.json`` + the zip.

The workflow then commits those three files, tags ``v<version>`` and
creates the GitHub release itself. (A tag pushed with the workflow's
GITHUB_TOKEN does not trigger the tag-based release workflow, so the
auto-release workflow must publish the release directly.)

CI tests the plugin's managed-download path. No executable is bundled.

Usage:
    python3 auto_release.py --check
        Print latest/tested versions and whether a release is due.
        Writes ``key=value`` lines to $GITHUB_OUTPUT when set.
    python3 auto_release.py --apply --yt-dlp-version 2026.12.12 --deno-version 2.9.10
        Refresh tool pins, bump plugin patch version, rebuild package.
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
TOOLS_FILE = os.path.join(ROOT, "tools.json")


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


def fetch_latest_stable(repository):
    request = urllib.request.Request(
        "https://api.github.com/repos/%s/releases/latest" % repository,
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
        raise SystemExit("Latest %s release is not stable; refusing." % repository)
    return data["tag_name"].strip().lstrip("v")


def fetch_asset_hash(url, deno=False):
    request = urllib.request.Request(url, headers={"User-Agent": "langplayer-plugin-yt-auto-release"})
    with urllib.request.urlopen(request, timeout=30) as response:
        text = response.read().decode("utf-8", "replace")
    if deno:
        for line in text.splitlines():
            if line.strip().lower().startswith("hash"):
                return line.split(":", 1)[1].strip().lower()
        raise ValueError("Deno checksum file has no Hash field: %s" % url)
    for line in text.splitlines():
        fields = line.strip().split()
        if len(fields) >= 2 and fields[-1].lstrip("*") == url.rsplit("/", 1)[-1]:
            return fields[0].lower()
    raise ValueError("yt-dlp checksum file has no entry for %s" % url)


def update_pins(yt_dlp_version, deno_version):
    with open(TOOLS_FILE, encoding="utf-8") as fh:
        tools = json.load(fh)
    ytdlp = tools["yt-dlp"]
    ytdlp_tag = yt_dlp_version
    ytdlp_sums_url = (
        "https://github.com/yt-dlp/yt-dlp/releases/download/%s/SHA2-256SUMS"
        % ytdlp_tag
    )
    request = urllib.request.Request(ytdlp_sums_url, headers={"User-Agent": "langplayer-plugin-yt-auto-release"})
    with urllib.request.urlopen(request, timeout=30) as response:
        sums = response.read().decode("utf-8", "replace")
    ytdlp_hashes = {}
    for line in sums.splitlines():
        fields = line.strip().split()
        if len(fields) >= 2:
            ytdlp_hashes[fields[-1].lstrip("*")] = fields[0].lower()
    for asset in ytdlp["assets"]:
        if asset not in ytdlp_hashes:
            raise ValueError("yt-dlp checksum missing for %s" % asset)
        ytdlp["assets"][asset] = ytdlp_hashes[asset]
    ytdlp["version"] = yt_dlp_version
    ytdlp["tag"] = ytdlp_tag

    deno = tools["deno"]
    deno_tag = "v" + deno_version.lstrip("v")
    for asset in deno["assets"]:
        url = "https://github.com/denoland/deno/releases/download/%s/%s.sha256sum" % (
            deno_tag,
            asset,
        )
        deno["assets"][asset] = fetch_asset_hash(url, deno=True)
    deno["version"] = deno_version.lstrip("v")
    deno["tag"] = deno_tag
    with open(TOOLS_FILE, "w", encoding="utf-8") as fh:
        json.dump(tools, fh, indent=2)
        fh.write("\n")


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


def check(latest, latest_deno, force):
    tested = read_tested_version()
    with open(TOOLS_FILE, encoding="utf-8") as fh:
        pins = json.load(fh)
    pinned_deno = pins["deno"]["version"]
    due = (
        force
        or not tested
        or parse_version(latest) > parse_version(tested)
        or parse_version(latest_deno) > parse_version(pinned_deno)
    )
    print("latest stable yt-dlp : %s" % latest)
    print("recorded tested      : %s" % (tested or "(none)"))
    print("latest stable Deno   : %s" % latest_deno)
    print("pinned Deno          : %s" % pinned_deno)
    print("release due          : %s" % ("yes" if due else "no"))
    if due:
        update_pins(latest, latest_deno)
    write_outputs(
        {
            "yt_dlp_version": latest,
            "tested_version": tested,
            "deno_version": latest_deno,
            "release_due": "true" if due else "false",
        }
    )
    return 0


def apply(latest, latest_deno):
    update_pins(latest, latest_deno)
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
    print("pinned Deno   : %s" % latest_deno)
    write_outputs(
        {
            "plugin_version": new_version,
            "yt_dlp_version": latest,
            "deno_version": latest_deno,
        }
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
    parser.add_argument("--deno-version",
                        help="override the latest-stable Deno lookup (testing)")
    args = parser.parse_args()
    if args.check == args.apply:
        parser.error("pass exactly one of --check or --apply")
    latest = (
        args.yt_dlp_version or fetch_latest_stable("yt-dlp/yt-dlp")
    ).strip().lstrip("v")
    latest_deno = (
        args.deno_version or fetch_latest_stable("denoland/deno")
    ).strip().lstrip("v")
    if args.check:
        return check(latest, latest_deno, args.force)
    return apply(latest, latest_deno)


if __name__ == "__main__":
    sys.exit(main())
