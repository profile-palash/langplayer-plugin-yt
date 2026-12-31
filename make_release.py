#!/usr/bin/env python3
"""Build the LangPlayer YouTube plugin release package.

Zips plugin.json + main.py + tools.json + README.md + LICENSE +
THIRD-PARTY-NOTICES.md into langplayer-ytdlp-plugin.zip
and writes latest.json with the version, the GitHub release download URL
and the zip's SHA-256, so LangPlayer can check for and verify updates.

Usage:
    python3 make_release.py              # version from plugin.json
    python3 make_release.py --version 1.0.0
                                         # fail if it disagrees with
                                         # plugin.json (used by CI on a tag)

The zip is written deterministically (fixed file order and timestamps,
stored uncompressed), so rebuilding the same sources always produces the
same bytes and the same SHA-256 — the hash committed in latest.json on
main matches the zip uploaded to the GitHub release.
"""

import argparse
import hashlib
import json
import os
import sys
import zipfile

ROOT = os.path.dirname(os.path.abspath(__file__))
ZIP_NAME = "langplayer-ytdlp-plugin.zip"
PACKAGE_FILES = ["plugin.json", "main.py", "tools.json", "README.md",
                 "LICENSE", "THIRD-PARTY-NOTICES.md"]
DOWNLOAD_URL = (
    "https://github.com/profile-palash/langplayer-plugin-yt"
    "/releases/download/v{version}/" + ZIP_NAME
)
# Fixed timestamp so the zip bytes (and therefore its SHA-256) do not
# depend on when or where it was built.
FIXED_DATE_TIME = (2020, 1, 1, 0, 0, 0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--version",
        help="expected version (without the leading 'v'); "
        "must match plugin.json",
    )
    parser.add_argument(
        "--output-dir",
        default=ROOT,
        help="where to write the zip and latest.json (default: repo root)",
    )
    args = parser.parse_args()

    with open(os.path.join(ROOT, "plugin.json"), encoding="utf-8") as fh:
        manifest = json.load(fh)
    version = manifest["version"]
    if args.version and args.version.lstrip("v") != version:
        sys.exit(
            "Version mismatch: plugin.json says %s but %s was requested. "
            "Bump plugin.json (and re-run this script) before tagging."
            % (version, args.version)
        )

    os.makedirs(args.output_dir, exist_ok=True)
    zip_path = os.path.join(args.output_dir, ZIP_NAME)
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_STORED) as zf:
        for name in PACKAGE_FILES:
            info = zipfile.ZipInfo(name, date_time=FIXED_DATE_TIME)
            info.external_attr = 0o644 << 16
            with open(os.path.join(ROOT, name), "rb") as fh:
                zf.writestr(info, fh.read())

    digest = hashlib.sha256()
    with open(zip_path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    sha256 = digest.hexdigest()

    latest = {
        "version": version,
        "downloadUrl": DOWNLOAD_URL.format(version=version),
        "sha256": sha256,
    }
    latest_path = os.path.join(args.output_dir, "latest.json")
    with open(latest_path, "w", encoding="utf-8") as fh:
        json.dump(latest, fh, indent=2)
        fh.write("\n")

    print("Wrote %s" % zip_path)
    print("Wrote %s" % latest_path)
    print("version: %s" % version)
    print("sha256:  %s" % sha256)
    return 0


if __name__ == "__main__":
    sys.exit(main())
