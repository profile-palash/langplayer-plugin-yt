#!/usr/bin/env python3
"""LangPlayer source plugin: YouTube links via managed yt-dlp.

Protocol (apiVersion 1):
  stdin : {"action": "resolve", "url": "<url>", "qualityHeight": <int>}
          qualityHeight 0 (or missing) means "best available".
  stdout: {"title": str, "durationSeconds": int,
           "qualities": [{"label": "720p", "height": 720}, ...],
           "streams": [{"kind": "video"|"audio", "url": str,
                        "height": int, "headers": {str: str},
                        "language": str, "label": str,
                        "original": bool}, ...],
           Every audio language is returned, original first, so the player
           can offer all of them and defaults to the original track.
           "subtitles": [{"language": str, "label": str, "url": str,
                          "format": str, "auto": bool}, ...]}
       or {"error": "message", "message": "<user-facing text>"}

Tools are fetched only from their official HTTPS GitHub releases and
SHA-256 verified before execution. They are stored outside the replaceable
plugin directory, in per-user app data. yt-dlp is private to this plugin;
Deno is a pinned shared runtime other add-ons can reuse, so only one copy
is downloaded.
"""

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from urllib.parse import parse_qsl, urlsplit
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

MISSING_MESSAGE = (
    "Could not set up YouTube playback. Check your internet connection and try again."
)
JS_RUNTIME_NAMES = ("deno", "node", "quickjs", "bun")
PLUGIN_ID = "io.github.profile_palash.langplayer.ytdlp"
ROOT = os.path.dirname(os.path.abspath(__file__))
STATE_NAME = "tools-state.json"
LOCK_NAME = ".tools.lock"
WEEK = 7 * 24 * 60 * 60
RETRY = 24 * 60 * 60
LOCK_STALE = 10 * 60
UPDATE_BUDGET = 18
RESOLVE_SETUP_BUDGET = 45
SETUP_BUDGET = 270
USER_AGENT = "LangPlayer-YouTube-Plugin"
OFFICIAL_REPOSITORIES = {
    "yt-dlp": "yt-dlp/yt-dlp",
    "deno": "denoland/deno",
}
ATTEMPTS = (
    (None, 30),
    ("web_embedded,visionos,android_vr", 25),
    ("android_vr,web_safari,mweb", 25),
)


def plugin_data_dir():
    override = os.environ.get("LANGPLAYER_YT_PLUGIN_DATA", "").strip()
    if override:
        return os.path.abspath(override)
    return os.path.normpath(
        os.path.join(ROOT, "..", "..", "plugin-data", PLUGIN_ID)
    )


def shared_runtime_dir():
    """Directory holding runtimes shared between add-ons (desktop #263).

    The desktop sets LANGPLAYER_SHARED_RUNTIME_DIR. Without it (older
    desktop), fall back to ``shared-runtimes`` beside ``plugin-data``,
    i.e. ``../../shared-runtimes`` from the plugin folder. When the
    plugin-data directory is overridden (tests), the shared directory is
    derived as its sibling so tests stay isolated in their temp tree.
    """
    override = os.environ.get("LANGPLAYER_SHARED_RUNTIME_DIR", "").strip()
    if override:
        return os.path.abspath(override)
    data_override = os.environ.get("LANGPLAYER_YT_PLUGIN_DATA", "").strip()
    if data_override:
        return os.path.join(
            os.path.dirname(os.path.abspath(data_override)), "shared-runtimes"
        )
    return os.path.normpath(os.path.join(ROOT, "..", "..", "shared-runtimes"))


def _shared_deno_path(pins, deno_asset):
    version = pins["deno"]["version"]
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)+", version):
        raise ValueError("invalid pinned Deno version")
    name = "deno.exe" if deno_asset.endswith("windows-msvc.zip") else "deno"
    return os.path.join(shared_runtime_dir(), "deno", version, name)


def _remove_private_deno(data_dir, keep=None):
    """Delete this plugin's old private Deno copy once the shared one works."""
    keep = os.path.abspath(keep) if keep else None
    for name in ("deno", "deno.exe", "deno.old", "deno.exe.old"):
        path = os.path.join(data_dir, name)
        if keep and os.path.abspath(path) == keep:
            continue
        try:
            os.remove(path)
        except OSError:
            pass


def platform_assets(system=None, machine=None, libc=None, os_release=""):
    """Map a platform tuple to official release asset names."""
    system = (system or platform.system()).lower()
    machine = (machine or platform.machine()).lower()
    machine = {"amd64": "x86_64", "x64": "x86_64", "aarch64": "arm64"}.get(
        machine, machine
    )
    if system == "windows":
        ytdlp = {
            "x86_64": "yt-dlp.exe",
            "arm64": "yt-dlp_arm64.exe",
            "i386": "yt-dlp_x86.exe",
            "i686": "yt-dlp_x86.exe",
            "x86": "yt-dlp_x86.exe",
        }.get(machine)
        deno = {
            "x86_64": "deno-x86_64-pc-windows-msvc.zip",
            "arm64": "deno-aarch64-pc-windows-msvc.zip",
        }.get(machine)
        return ytdlp, deno
    if system == "darwin":
        deno = {
            "x86_64": "deno-x86_64-apple-darwin.zip",
            "arm64": "deno-aarch64-apple-darwin.zip",
        }.get(machine)
        return ("yt-dlp_macos" if machine in ("x86_64", "arm64") else None), deno
    if system == "linux":
        release_info = os_release.lower()
        musl = (
            "musl" in (libc or "").lower()
            or "musl" in release_info
            or "alpine" in release_info
        )
        if musl:
            ytdlp = {
                "x86_64": "yt-dlp_musllinux",
                "arm64": "yt-dlp_musllinux_aarch64",
            }.get(machine)
            return ytdlp, None
        ytdlp = {
            "x86_64": "yt-dlp_linux",
            "arm64": "yt-dlp_linux_aarch64",
            "armv7l": "yt-dlp_linux_armv7l",
            "armv7": "yt-dlp_linux_armv7l",
        }.get(machine)
        deno = {
            "x86_64": "deno-x86_64-unknown-linux-gnu.zip",
            "arm64": "deno-aarch64-unknown-linux-gnu.zip",
        }.get(machine)
        return ytdlp, deno
    return None, None


def detected_platform_assets():
    libc = platform.libc_ver()[0]
    release = ""
    try:
        with open("/etc/os-release", encoding="utf-8") as fh:
            release = fh.read()
    except OSError:
        pass
    for path in ("/lib", "/lib64", "/usr/lib"):
        try:
            if any(name.startswith("ld-musl-") for name in os.listdir(path)):
                libc = "musl"
                break
        except OSError:
            pass
    return platform_assets(platform.system(), platform.machine(), libc, release)


def _official_asset_name(asset):
    # Current yt-dlp releases publish the armv7l executable inside this zip.
    return asset + ".zip" if asset == "yt-dlp_linux_armv7l" else asset


def _read_pins():
    with open(os.path.join(ROOT, "tools.json"), encoding="utf-8") as fh:
        return json.load(fh)


def _state_path(data_dir):
    return os.path.join(data_dir, STATE_NAME)


def _read_state(data_dir):
    try:
        with open(_state_path(data_dir), encoding="utf-8") as fh:
            value = json.load(fh)
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _state_time(state, name):
    try:
        return float(state.get(name) or 0)
    except (TypeError, ValueError):
        return 0


def _write_state(data_dir, state):
    temporary = _state_path(data_dir) + ".tmp.%d" % os.getpid()
    with open(temporary, "w", encoding="utf-8") as fh:
        json.dump(state, fh, sort_keys=True)
    os.replace(temporary, _state_path(data_dir))


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _download(url, destination, deadline=None, max_duration=45):
    parsed = urlsplit(url)
    path_parts = parsed.path.split("/")
    repo_path = "/" + "/".join(path_parts[1:3]) + "/"
    if (
        parsed.scheme != "https"
        or parsed.netloc != "github.com"
        or repo_path not in ("/yt-dlp/yt-dlp/", "/denoland/deno/")
        or path_parts[3:5] != ["releases", "download"]
        or len(path_parts) != 7
        or not path_parts[5]
        or not path_parts[6]
        or path_parts[6] in (".", "..")
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("tool downloads must use official GitHub HTTPS URLs")
    os.makedirs(os.path.dirname(destination), exist_ok=True)
    partial = destination + ".part"
    offset = os.path.getsize(partial) if os.path.exists(partial) else 0
    headers = {"User-Agent": USER_AGENT}
    if offset:
        headers["Range"] = "bytes=%d-" % offset
    request = urllib.request.Request(url, headers=headers)
    started = time.monotonic()
    remaining = deadline - started if deadline is not None else max_duration
    if remaining <= 0:
        raise TimeoutError("tool download exceeded its time budget")
    connection_timeout = 15 if deadline is None else 2
    with urllib.request.urlopen(
        request, timeout=max(1, min(connection_timeout, remaining))
    ) as response:
        append = offset > 0 and getattr(response, "status", None) == 206
        with open(partial, "ab" if append else "wb") as fh:
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                if (
                    time.monotonic() - started > max_duration
                    or (deadline is not None and time.monotonic() > deadline)
                ):
                    raise TimeoutError("tool download exceeded setup budget")
                fh.write(chunk)
    if (
        time.monotonic() - started > max_duration
        or (deadline is not None and time.monotonic() > deadline)
    ):
        raise TimeoutError("tool download exceeded setup budget")
    return partial


def _verify_download(partial, expected_hash):
    if _sha256(partial).lower() != expected_hash.lower():
        try:
            os.remove(partial)
        except OSError:
            pass
        raise ValueError("download checksum mismatch")


@contextmanager
def _tool_lock(data_dir):
    os.makedirs(data_dir, exist_ok=True)
    lock_path = os.path.join(data_dir, LOCK_NAME)
    try:
        descriptor = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        try:
            if time.time() - os.path.getmtime(lock_path) > LOCK_STALE:
                os.remove(lock_path)
                descriptor = os.open(
                    lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600
                )
            else:
                raise
        except OSError:
            raise RuntimeError("another tool setup is in progress")
    try:
        os.write(descriptor, str(os.getpid()).encode("ascii"))
        os.close(descriptor)
        yield
    finally:
        try:
            os.remove(lock_path)
        except OSError:
            pass


def _replace_binary(partial, target):
    old = target + ".old"
    if os.path.exists(old):
        try:
            os.remove(old)
        except OSError:
            pass
    try:
        os.replace(partial, target)
    except PermissionError:
        if not os.path.exists(target):
            raise
        os.replace(target, old)
        try:
            os.replace(partial, target)
        except OSError:
            os.replace(old, target)
            raise


def _extract_deno(archive_path, destination, windows=False, deadline=None):
    expected = "deno.exe" if windows else "deno"
    partial = destination + ".part"
    try:
        with zipfile.ZipFile(archive_path) as archive:
            candidates = [
                item
                for item in archive.infolist()
                if item.filename == expected
                and not item.is_dir()
                and not item.filename.startswith(("/", "\\"))
                and ".." not in item.filename.replace("\\", "/").split("/")
            ]
            if len(candidates) != 1:
                raise ValueError("runtime archive has no safe executable member")
            with archive.open(candidates[0]) as source, open(partial, "wb") as target:
                shutil.copyfileobj(source, target, 1024 * 1024)
        if deadline is not None and time.monotonic() > deadline:
            raise TimeoutError("tool setup exceeded its time budget")
        if not windows:
            os.chmod(partial, 0o755)
        _replace_binary(partial, destination)
    except Exception:
        try:
            os.remove(partial)
        except OSError:
            pass
        raise


def _extract_ytdlp(archive_path, asset, destination, deadline=None):
    expected = asset[:-4]
    partial = destination + ".part"
    try:
        with zipfile.ZipFile(archive_path) as archive:
            candidates = [
                item
                for item in archive.infolist()
                if item.filename == expected
                and not item.is_dir()
                and not item.filename.startswith(("/", "\\"))
                and ".." not in item.filename.replace("\\", "/").split("/")
            ]
            if len(candidates) != 1:
                raise ValueError("yt-dlp archive has no safe executable member")
            with archive.open(candidates[0]) as source, open(partial, "wb") as target:
                shutil.copyfileobj(source, target, 1024 * 1024)
        if deadline is not None and time.monotonic() > deadline:
            raise TimeoutError("tool setup exceeded its time budget")
        if os.name != "nt":
            os.chmod(partial, 0o755)
        _replace_binary(partial, destination)
    except Exception:
        try:
            os.remove(partial)
        except OSError:
            pass
        raise


def _pinned_install(tool, asset, data_dir, pins, deadline=None, max_duration=45):
    record = pins[tool]
    if record.get("repository") != OFFICIAL_REPOSITORIES[tool]:
        raise ValueError("tool repository is not an official source")
    expected_hash = record["assets"].get(asset)
    if not expected_hash:
        raise ValueError("no pinned checksum for selected asset")
    filename = "yt-dlp" + (".exe" if asset.endswith(".exe") else "")
    if tool == "deno":
        filename = "deno.exe" if asset.endswith("windows-msvc.zip") else "deno"
    target = os.path.join(data_dir, filename)
    url = "https://github.com/%s/releases/download/%s/%s" % (
        record["repository"],
        record["tag"],
        asset,
    )
    zipped = asset.endswith(".zip")
    download_target = target + ".download" if tool == "deno" or zipped else target
    partial = _download(
        url, download_target, deadline=deadline, max_duration=max_duration
    )
    try:
        _verify_download(partial, expected_hash)
        if tool == "deno":
            _extract_deno(
                partial, target, filename.endswith(".exe"), deadline
            )
            os.remove(partial)
        elif zipped:
            _extract_ytdlp(partial, asset, target, deadline)
            os.remove(partial)
        else:
            if os.name != "nt":
                os.chmod(partial, 0o755)
            _replace_binary(partial, target)
    except Exception:
        try:
            os.remove(partial)
        except OSError:
            pass
        raise
    return target


def _migrate_private_deno(data_dir, target, pins):
    """Copy a private Deno of exactly the pinned version into the shared dir."""
    private = os.path.join(data_dir, os.path.basename(target))
    if not _is_executable(private):
        return False
    state = _read_state(data_dir)
    versions = state.get("versions") if isinstance(state, dict) else None
    if not isinstance(versions, dict) or versions.get("deno") != pins["deno"]["version"]:
        return False
    temporary = target + ".migrate.%d" % os.getpid()
    try:
        shutil.copyfile(private, temporary)
        if not target.endswith(".exe"):
            os.chmod(temporary, 0o755)
        os.replace(temporary, target)
    except OSError:
        try:
            os.remove(temporary)
        except OSError:
            pass
        return False
    return _is_executable(target)


def _ensure_shared_deno(data_dir, deno_asset, pins, deadline=None, max_duration=45):
    """Return the shared pinned Deno, installing it once if needed.

    An existing shared binary (installed by the desktop or another add-on)
    is used as-is with no download. Otherwise, under a cross-process lock
    in the shared version directory: recheck, migrate this plugin's old
    private copy when its recorded version matches the pin, or download
    the official pinned zip, verify its SHA-256 and extract it atomically
    into the version directory. The private duplicate is deleted only
    after the shared copy is ready. Deno never auto-updates; the pin only
    changes with a plugin release.
    """
    target = _shared_deno_path(pins, deno_asset)
    if _is_executable(target):
        _remove_private_deno(data_dir, keep=target)
        return target
    version_dir = os.path.dirname(target)
    with _tool_lock(version_dir):
        if _is_executable(target):
            _remove_private_deno(data_dir, keep=target)
            return target
        if not _migrate_private_deno(data_dir, target, pins):
            _pinned_install(
                "deno",
                deno_asset,
                version_dir,
                pins,
                deadline=deadline,
                max_duration=max_duration,
            )
        if not _is_executable(target):
            raise RuntimeError("shared Deno setup did not produce an executable")
        _remove_private_deno(data_dir, keep=target)
        return target


def _api_release(repository, timeout=15):
    request = urllib.request.Request(
        "https://api.github.com/repos/%s/releases/latest" % repository,
        headers={"Accept": "application/vnd.github+json", "User-Agent": USER_AGENT},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        release = json.load(response)
    if release.get("draft") or release.get("prerelease"):
        raise ValueError("latest release is not stable")
    return release


def _release_checksum(repository, tag, asset, deadline=None):
    # Only yt-dlp auto-updates; Deno is pinned (see _ensure_shared_deno).
    if (
        repository != OFFICIAL_REPOSITORIES["yt-dlp"]
        or not re.fullmatch(r"v?[0-9]+(?:\.[0-9]+)+", tag)
        or "/" in asset
    ):
        raise ValueError("invalid official release reference")
    checksum_asset = "SHA2-256SUMS"
    url = "https://github.com/%s/releases/download/%s/%s" % (
        repository,
        tag,
        checksum_asset,
    )
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    timeout = 15
    if deadline is not None:
        timeout = max(1, min(2, deadline - time.monotonic()))
    with urllib.request.urlopen(request, timeout=timeout) as response:
        text = response.read().decode("utf-8", "replace")
    for line in text.splitlines():
        fields = line.strip().split()
        if len(fields) >= 2 and fields[0].lower().startswith("sha256:"):
            digest = fields[0].split(":", 1)[1]
            name = fields[-1].lstrip("*")
        elif len(fields) >= 2 and len(fields[0]) == 64:
            digest, name = fields[0], fields[-1].lstrip("*")
        else:
            continue
        if name == asset and len(digest) == 64:
            return digest.lower()
    raise ValueError("release checksum does not contain selected asset")


def _update_asset(asset, target, release, deadline=None):
    """Update yt-dlp only; Deno never auto-updates."""
    repository = OFFICIAL_REPOSITORIES["yt-dlp"]
    tag = release["tag_name"]
    if not re.fullmatch(r"v?[0-9]+(?:\.[0-9]+)+", tag):
        raise ValueError("invalid official release tag")
    api_assets = {item["name"]: item for item in release.get("assets", [])}
    api_asset = api_assets.get(asset)
    if not api_asset:
        raise ValueError("release does not contain selected asset")
    api_digest = (api_asset.get("digest") or "").lower()
    if not api_digest.startswith("sha256:"):
        raise ValueError("release API has no SHA-256 digest")
    expected_api_hash = api_digest.split(":", 1)[1]
    if not re.fullmatch(r"[a-f0-9]{64}", expected_api_hash):
        raise ValueError("release API digest is malformed")
    expected_file_hash = _release_checksum(repository, tag, asset, deadline)
    if expected_api_hash != expected_file_hash:
        raise ValueError("release API and checksum file disagree")
    url = "https://github.com/%s/releases/download/%s/%s" % (
        repository,
        tag,
        asset,
    )
    partial = _download(
        url,
        target + ".download" if asset.endswith(".zip") else target,
        deadline=deadline,
        max_duration=UPDATE_BUDGET,
    )
    _verify_download(partial, expected_api_hash)
    if deadline is not None and time.monotonic() > deadline:
        raise TimeoutError("tool update exceeded its time budget")
    if asset.endswith(".zip"):
        _extract_ytdlp(partial, asset, target, deadline)
        os.remove(partial)
    else:
        if os.name != "nt":
            os.chmod(partial, 0o755)
        _replace_binary(partial, target)


def _version_key(version):
    if not re.fullmatch(r"v?[0-9]+(?:\.[0-9]+)+", version):
        raise ValueError("invalid tool version")
    return tuple(int(part) for part in version.lstrip("v").split("."))


def _check_updates(data_dir, ytdlp_asset, budget=UPDATE_BUDGET):
    """Weekly verified yt-dlp update check, inline within a fixed budget.

    Deno is deliberately not checked here: it is a pinned shared runtime
    and only changes when a plugin release bumps the pin, so every add-on
    keeps using the one shared copy.
    """
    if not ytdlp_asset:
        return True
    state = _read_state(data_dir)
    now = time.time()
    retry_after = _state_time(state, "retry_after")
    if retry_after > now or now - _state_time(state, "last_check") < WEEK:
        return True
    deadline = time.monotonic() + budget
    failed = False
    try:
        with _tool_lock(data_dir):
            state = _read_state(data_dir)
            now = time.time()
            retry_after = _state_time(state, "retry_after")
            if retry_after > now or now - _state_time(state, "last_check") < WEEK:
                return True
            target = os.path.join(
                data_dir,
                "yt-dlp.exe" if ytdlp_asset.endswith(".exe") else "yt-dlp",
            )
            try:
                if time.monotonic() >= deadline:
                    raise TimeoutError("tool update exceeded its time budget")
                timeout = max(1, min(2, deadline - time.monotonic()))
                release = _api_release(
                    OFFICIAL_REPOSITORIES["yt-dlp"], timeout=timeout
                )
                version = release["tag_name"].lstrip("v")
                current = state.get("versions", {}).get(
                    "yt-dlp", _read_pins()["yt-dlp"]["version"]
                )
                if _version_key(version) > _version_key(current):
                    _update_asset(ytdlp_asset, target, release, deadline)
                    state.setdefault("versions", {})["yt-dlp"] = version
            except Exception:
                failed = True
            state["last_check"] = time.time()
            if failed:
                state["retry_after"] = state["last_check"] + RETRY
            else:
                state.pop("retry_after", None)
            _write_state(data_dir, state)
    except (OSError, RuntimeError):
        return False
    return not failed


def _cleanup_old_binaries(data_dir):
    for name in ("yt-dlp.old", "yt-dlp.exe.old"):
        try:
            os.remove(os.path.join(data_dir, name))
        except OSError:
            pass


def _ensure_managed_tools(
    want_deno, manage_ytdlp=True, setup_budget=RESOLVE_SETUP_BUDGET
):
    ytdlp_asset, deno_asset = detected_platform_assets()
    if not ytdlp_asset:
        return None, None
    ytdlp_asset = _official_asset_name(ytdlp_asset)
    data_dir = plugin_data_dir()
    pins = _read_pins()
    install_deadline = time.monotonic() + setup_budget
    if not manage_ytdlp:
        if not want_deno or not deno_asset:
            return None, None
        deno_path = _shared_deno_path(pins, deno_asset)
        _cleanup_old_binaries(data_dir)
        if _is_executable(deno_path):
            _remove_private_deno(data_dir, keep=deno_path)
            return None, deno_path
        state = _read_state(data_dir)
        if _state_time(state, "deno_retry_after") > time.time():
            return None, None
        try:
            deno_path = _ensure_shared_deno(
                data_dir,
                deno_asset,
                pins,
                deadline=install_deadline,
                max_duration=setup_budget,
            )
            state.setdefault("versions", {})["deno"] = pins["deno"]["version"]
            state.pop("deno_retry_after", None)
            # No last_check here: that timestamp is the weekly yt-dlp
            # update check, and Deno setup must not delay it.
            os.makedirs(data_dir, exist_ok=True)
            _write_state(data_dir, state)
            return None, deno_path
        except Exception:
            state["deno_retry_after"] = time.time() + RETRY
            try:
                os.makedirs(data_dir, exist_ok=True)
                _write_state(data_dir, state)
            except OSError:
                pass
            return None, deno_path if _is_executable(deno_path) else None
    ytdlp_name = "yt-dlp.exe" if ytdlp_asset.endswith(".exe") else "yt-dlp"
    ytdlp_path = os.path.join(data_dir, ytdlp_name)
    deno_path = (
        _shared_deno_path(pins, deno_asset) if deno_asset and want_deno else None
    )
    _cleanup_old_binaries(data_dir)
    existing_ytdlp = _is_executable(ytdlp_path)
    existing_deno = _is_executable(deno_path) if deno_path else False
    if existing_deno:
        _remove_private_deno(data_dir, keep=deno_path)
    if existing_ytdlp:
        if want_deno and not existing_deno and deno_asset:
            state = _read_state(data_dir)
            if _state_time(state, "deno_retry_after") <= time.time():
                try:
                    deno_path = _ensure_shared_deno(
                        data_dir,
                        deno_asset,
                        pins,
                        deadline=install_deadline,
                        max_duration=setup_budget,
                    )
                    existing_deno = _is_executable(deno_path)
                    if existing_deno:
                        state.setdefault("versions", {})["deno"] = pins["deno"]["version"]
                        state.pop("deno_retry_after", None)
                    else:
                        state["deno_retry_after"] = time.time() + RETRY
                    _write_state(data_dir, state)
                except Exception:
                    state["deno_retry_after"] = time.time() + RETRY
                    try:
                        os.makedirs(data_dir, exist_ok=True)
                        _write_state(data_dir, state)
                    except OSError:
                        pass
        _check_updates(data_dir, ytdlp_asset)
        return ytdlp_path, deno_path if existing_deno else None
    try:
        with _tool_lock(data_dir):
            tasks = {}
            with ThreadPoolExecutor(max_workers=2) as executor:
                tasks[
                    executor.submit(
                        _pinned_install,
                        "yt-dlp",
                        ytdlp_asset,
                        data_dir,
                        pins,
                        install_deadline,
                        setup_budget,
                    )
                ] = "yt-dlp"
                if want_deno and deno_asset and not existing_deno:
                    tasks[
                        executor.submit(
                            _ensure_shared_deno,
                            data_dir,
                            deno_asset,
                            pins,
                            install_deadline,
                            setup_budget,
                        )
                    ] = "deno"
                results = {"deno": deno_path if existing_deno else None}
                for future, name in tasks.items():
                    try:
                        results[name] = future.result()
                    except Exception:
                        results[name] = None
            if results.get("yt-dlp"):
                state = _read_state(data_dir)
                state.setdefault("versions", {})["yt-dlp"] = pins["yt-dlp"]["version"]
                if results.get("deno"):
                    state["versions"]["deno"] = pins["deno"]["version"]
                    state.pop("deno_retry_after", None)
                elif want_deno and deno_asset:
                    state["deno_retry_after"] = time.time() + RETRY
                state["last_check"] = time.time()
                _write_state(data_dir, state)
                return results["yt-dlp"], results.get("deno")
    except (OSError, RuntimeError):
        pass
    return (ytdlp_path if _is_executable(ytdlp_path) else None,
            deno_path if deno_path and _is_executable(deno_path) else None)

def emit(payload):
    sys.stdout.write(json.dumps(payload) + "\n")
    sys.stdout.flush()


def fail(message):
    emit({"error": "message", "message": message})
    return 0


def _is_executable(path):
    return bool(path) and os.path.isfile(path) and os.access(path, os.X_OK)


def find_ytdlp():
    """Return the path to the user's yt-dlp, or None if not installed."""
    override = os.environ.get("LANGPLAYER_YTDLP_PATH", "").strip()
    if override:
        # An explicit override is authoritative: if it does not point at a
        # runnable yt-dlp, report it as missing instead of silently using
        # some other copy.
        return override if _is_executable(override) else None

    found = shutil.which("yt-dlp") or shutil.which("yt-dlp.exe")
    if found:
        return found

    home = os.path.expanduser("~")
    candidates = [
        os.path.join(home, ".local", "bin", "yt-dlp"),
        os.path.join(home, ".local", "bin", "yt-dlp.exe"),
        os.path.join(home, "bin", "yt-dlp"),
        os.path.join(home, "bin", "yt-dlp.exe"),
        # macOS (Homebrew, Apple Silicon and Intel)
        "/opt/homebrew/bin/yt-dlp",
        "/usr/local/bin/yt-dlp",
        # Linux system packages
        "/usr/bin/yt-dlp",
        "/snap/bin/yt-dlp",
        # Windows (Scoop, Chocolatey, per-user installs)
        os.path.join(home, "scoop", "shims", "yt-dlp.exe"),
        r"C:\ProgramData\chocolatey\bin\yt-dlp.exe",
    ]
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        candidates.append(
            os.path.join(local_app_data, "Programs", "yt-dlp", "yt-dlp.exe")
        )
        candidates.append(
            os.path.join(local_app_data, "Microsoft", "WinGet", "Links", "yt-dlp.exe")
        )

    for candidate in candidates:
        if _is_executable(candidate):
            return candidate
    return None


def _runtime_name(path):
    name = os.path.basename(path).lower()
    if name.endswith(".exe"):
        name = name[:-4]
    if name == "qjs":
        return "quickjs"
    return name if name in JS_RUNTIME_NAMES else None


def find_js_runtime():
    """Return the first user's installed JavaScript runtime, if available."""
    override = os.environ.get("LANGPLAYER_JS_RUNTIME_PATH", "").strip()
    if override:
        name, path = None, override
        prefix, separator, remainder = override.partition(":")
        if separator and prefix in JS_RUNTIME_NAMES:
            name, path = prefix, remainder
        name = name or _runtime_name(path)
        return (name, path) if name and _is_executable(path) else None

    home = os.path.expanduser("~")
    local_app_data = os.environ.get("LOCALAPPDATA", "")
    common_locations = {
        "deno": [
            os.path.join(home, ".deno", "bin", "deno"),
            os.path.join(home, ".deno", "bin", "deno.exe"),
            "/usr/local/bin/deno",
            "/opt/homebrew/bin/deno",
        ],
        "node": [
            os.path.join(home, ".local", "bin", "node"),
            "/usr/local/bin/node",
            "/opt/homebrew/bin/node",
            r"C:\Program Files\nodejs\node.exe",
        ],
        "quickjs": [
            os.path.join(home, ".local", "bin", "qjs"),
            "/usr/local/bin/qjs",
            "/opt/homebrew/bin/qjs",
        ],
        "bun": [
            os.path.join(home, ".bun", "bin", "bun"),
            os.path.join(home, ".bun", "bin", "bun.exe"),
            "/usr/local/bin/bun",
            "/opt/homebrew/bin/bun",
        ],
    }
    if local_app_data:
        common_locations["deno"].append(
            os.path.join(local_app_data, "Microsoft", "WinGet", "Links", "deno.exe")
        )
        common_locations["node"].append(
            os.path.join(local_app_data, "Programs", "nodejs", "node.exe")
        )
        common_locations["bun"].append(
            os.path.join(local_app_data, "Microsoft", "WinGet", "Links", "bun.exe")
        )

    for name in JS_RUNTIME_NAMES:
        found = shutil.which(name)
        if name == "quickjs":
            found = found or shutil.which("qjs")
        if not found:
            found = next(
                (path for path in common_locations[name] if _is_executable(path)),
                None,
            )
        if found:
            return name, found
    return None


def build_ytdlp_command(ytdlp, url, player_clients=None, js_runtime=None):
    """Build one yt-dlp invocation; separate arguments keep URLs opaque."""
    command = [
        ytdlp,
        "-J",
        "--no-playlist",
        "--socket-timeout",
        "10",
        "--extractor-retries",
        "1",
        "--extractor-args",
        "youtube:skip=dash,translated_subs",
    ]
    if js_runtime:
        command.extend(["--js-runtimes", "%s:%s" % js_runtime])
    if player_clients:
        command.extend(
            ["--extractor-args", "youtube:player_client=" + player_clients]
        )
    command.append(url)
    return command


def subtitle_languages(language, auto):
    """Language codes to ask yt-dlp for, best first.

    Auto-generated tracks are listed under different codes by
    different player clients: the original ASR track may be "en-orig"
    on one client and plain "en" on another, and asking only for
    "en-orig" downloads nothing from clients that call it "en"
    (verified live). Ask for both spellings; fetch_subtitle picks the
    exact-language file when several arrive.
    """
    if not auto:
        return [language]
    base = re.split(r"[-_]", language, maxsplit=1)[0]
    variants = [language]
    if base != language:
        variants.append(base)
    elif "-" not in language and "_" not in language:
        variants.append(language + "-orig")
    return variants


def build_subtitle_command(ytdlp, url, language, auto, output_template,
                           player_clients=None, js_runtime=None):
    """Download one subtitle track through yt-dlp itself.

    YouTube caption URLs (manual timedtext and the HLS segments of
    auto-generated tracks alike) can return an empty body to a plain
    app fetch even though the track is listed. yt-dlp knows how to
    download them.
    """
    command = [
        ytdlp,
        "--skip-download",
        "--no-playlist",
        "--socket-timeout",
        "10",
        "--extractor-retries",
        "1",
        "--extractor-args",
        "youtube:skip=dash",
        "--write-auto-subs" if auto else "--write-subs",
        "--sub-langs",
        ",".join(subtitle_languages(language, auto)),
        "--sub-format",
        "srt",
        "-o",
        output_template,
    ]
    if js_runtime:
        command.extend(["--js-runtimes", "%s:%s" % js_runtime])
    if player_clients:
        command.extend(
            ["--extractor-args", "youtube:player_client=" + player_clients]
        )
    command.append(url)
    return command


def _codec(value):
    return (value or "none").lower()


def _playable(fmt):
    if not fmt.get("url") or fmt.get("has_drm"):
        return False
    protocol = (fmt.get("protocol") or "").lower()
    # Direct http(s) files and HLS playlists play standalone. DASH segment
    # lists (http_dash_segments) and storyboard image sheets do not.
    if protocol and not (protocol.startswith("http") or protocol.startswith("m3u8")):
        return False
    if protocol == "http_dash_segments":
        return False
    return True


def _video_score(fmt):
    """Higher is better, among formats of the same height."""
    vcodec = _codec(fmt.get("vcodec"))
    acodec = _codec(fmt.get("acodec"))
    ext = (fmt.get("ext") or "").lower()
    protocol = (fmt.get("protocol") or "").lower()

    score = 0
    # A combined audio+video stream needs no separate audio stream.
    if acodec != "none":
        score += 1000
    # Codec compatibility with desktop players: H.264 first, then VP9, AV1.
    if vcodec.startswith(("avc", "h264")):
        score += 300
    elif vcodec.startswith(("vp9", "vp09")):
        score += 200
    elif vcodec.startswith("av01"):
        score += 100
    if ext == "mp4":
        score += 50
    elif ext == "webm":
        score += 20
    if protocol.startswith("https"):
        score += 10
    # HLS manifests stall in some players when a direct stream exists; last resort.
    if protocol.startswith("m3u8"):
        score -= 2000
    # Bitrate / frame rate break remaining ties.
    score += min(float(fmt.get("tbr") or 0), 20000) / 100.0
    score += min(float(fmt.get("fps") or 0), 120) / 10.0
    return score


def _audio_score(fmt):
    acodec = _codec(fmt.get("acodec"))
    ext = (fmt.get("ext") or "").lower()
    score = 0
    if acodec.startswith(("mp4a", "aac")):
        score += 300
    elif acodec.startswith("opus"):
        score += 200
    elif acodec.startswith("vorbis"):
        score += 100
    if ext in ("m4a", "mp4"):
        score += 50
    elif ext == "webm":
        score += 20
    score += min(float(fmt.get("abr") or fmt.get("tbr") or 0), 1000) / 10.0
    return score


def _headers(fmt):
    headers = fmt.get("http_headers") or {}
    return {str(k): str(v) for k, v in headers.items() if v is not None}


def _stream(kind, fmt, height):
    return {
        "kind": kind,
        "url": fmt["url"],
        "height": int(height or 0),
        "headers": _headers(fmt),
    }


def _is_original(fmt, original_language):
    note = (fmt.get("format_note") or "").lower()
    if "original" in note:
        return True
    # Some videos mark only the default track, in the video's own language.
    return bool(
        original_language
        and (fmt.get("language") or "").lower() == original_language.lower()
        and "default" in note
    )


def _audio_label(fmt, original):
    note = (fmt.get("format_note") or "").strip()
    # Notes look like "Bangla, medium" / "English original (default), medium"
    # / "bn - dubbed". Keep the language part, drop the quality word.
    label = note.split(",")[0].strip()
    label = label.replace(" (default)", "").strip()
    if label.lower().endswith(" - dubbed"):
        label = label[: -len(" - dubbed")].strip() + " (dubbed)"
    if not label:
        label = fmt.get("language") or "Audio"
    if original and "original" not in label.lower():
        label += " (original)"
    return label


def collect_audios(formats, original_language):
    """One best stream per audio language, original first.

    Picking purely by codec/bitrate chose a dubbed track whenever its
    bitrate was a hair higher than the original's, so language identity
    must group first and quality only break ties inside a language.
    """
    audios = [
        f
        for f in formats
        if _playable(f)
        and _codec(f.get("vcodec")) == "none"
        and _codec(f.get("acodec")) != "none"
    ]
    best = {}
    for fmt in audios:
        original = _is_original(fmt, original_language)
        key = ((fmt.get("language") or "").lower(), original)
        if key not in best or _audio_score(fmt) > _audio_score(best[key][0]):
            best[key] = (fmt, original)
    chosen = list(best.values())
    # Original first (older players take the first audio stream), then
    # the rest by label so the player's menu is stable and scannable.
    chosen.sort(key=lambda item: (not item[1], _audio_label(item[0], item[1]).lower()))
    streams = []
    for fmt, original in chosen:
        stream = _stream("audio", fmt, 0)
        stream["language"] = fmt.get("language") or ""
        stream["label"] = _audio_label(fmt, original)
        stream["original"] = original
        streams.append(stream)
    return streams


def choose_streams(formats, quality_height, original_language=""):
    """Return (qualities, streams) for the requested height cap."""
    videos = [
        f
        for f in formats
        if _playable(f) and _codec(f.get("vcodec")) != "none" and f.get("height")
    ]
    if not videos:
        return [], []

    heights = sorted({int(f["height"]) for f in videos}, reverse=True)
    qualities = [{"label": "%dp" % h, "height": h} for h in heights]

    if quality_height and quality_height > 0:
        at_or_below = [h for h in heights if h <= quality_height]
        # Best height within the cap; if everything is above the cap, take
        # the smallest available rather than failing.
        chosen_height = max(at_or_below) if at_or_below else min(heights)
    else:
        # Auto caps at 720p for a quicker start; higher formats remain
        # available in the quality menu.
        at_or_below = [h for h in heights if h <= 720]
        chosen_height = max(at_or_below) if at_or_below else min(heights)

    candidates = [f for f in videos if int(f["height"]) == chosen_height]
    video = max(candidates, key=_video_score)
    streams = [_stream("video", video, chosen_height)]

    if _codec(video.get("acodec")) == "none":
        streams.extend(collect_audios(formats, original_language))

    return qualities, streams


# Subtitle formats in order of preference.
_SUBTITLE_PREFERENCE = ("srt", "vtt", "ttml", "srv3", "srv2", "srv1", "json3")


def _subtitle_rank(entry):
    ext = (entry.get("ext") or "").lower()
    if ext in _SUBTITLE_PREFERENCE:
        return _SUBTITLE_PREFERENCE.index(ext)
    return len(_SUBTITLE_PREFERENCE)


def _has_hls_caption_playlist(url):
    """Direct-loadable HLS caption playlist marker in a caption URL."""
    url = url or ""
    return "hls_timedtext_playlist" in url or urlsplit(url).path.lower().endswith(
        ".m3u8"
    )


def _is_dead_translated(sub):
    """Auto-translated entry with no direct-loadable playlist.

    Direct metadata only: no entry is probed or downloaded to decide
    this. A translated track served through the HLS caption playlist
    loads directly from YouTube and is kept; a tlang-only entry is
    the on-demand translated download YouTube refuses outside its
    own player, so it is hidden instead of offered as a dead menu
    choice (issue #123). Hiding is reversible: if a direct
    on-demand translated subtitle stream becomes available later,
    return those entries again.
    """
    return (
        bool(sub.get("auto"))
        and bool(sub.get("translated"))
        and not _has_hls_caption_playlist(sub.get("url"))
    )


def _translated_source(entries, language):
    """Original language of an auto-translated caption track, or "".

    YouTube lists every auto-translated language (Bangla, Hindi, ...)
    as an automatic caption whose timedtext URL carries the original
    ASR language in "lang" and the translation target in "tlang"
    (kind=asr, lang=en, tlang=bn). Those on-demand translated
    downloads can be refused (HTTP 429) even though the original
    auto captions download fine. The marker is used with the HLS
    playlist marker only: translated languages YouTube serves
    directly through that playlist are kept, tlang-only languages
    are hidden (issue #123).
    """
    for entry in entries:
        query = dict(parse_qsl(urlsplit(entry.get("url") or "").query))
        source = (query.get("lang") or "").strip()
        target = (query.get("tlang") or "").strip()
        if not source or not target:
            continue
        if re.split(r"[-_]", source, maxsplit=1)[0].lower() == re.split(
            r"[-_]", target, maxsplit=1
        )[0].lower():
            continue
        return source
    return ""


def collect_subtitles(info):
    subtitles = []
    # Plain names from uploaded tracks, for auto entries whose only
    # direct entry is an unnamed HLS playlist (label would otherwise
    # be a raw code such as es-ES or pt-BR in the menu).
    manual_names = {}
    for language, entries in (info.get("subtitles") or {}).items():
        name = next((e.get("name") for e in entries or [] if e.get("name")), "")
        if name:
            manual_names[language] = name
            manual_names.setdefault(re.split(r"[-_]", language, maxsplit=1)[0].lower(), name)
    for key, auto in (("subtitles", False), ("automatic_captions", True)):
        tracks = info.get(key) or {}
        for language in sorted(tracks):
            entries = [e for e in (tracks[language] or []) if e.get("url")]
            if not entries:
                continue
            best = min(entries, key=_subtitle_rank)
            source = _translated_source(entries, language) if auto else ""
            if auto:
                # Some auto languages also ride the HLS caption
                # playlist (the languages with uploaded tracks, plus
                # the original). Its segments are served directly by
                # YouTube in that language, while the timedtext entry
                # for the same language is an on-demand translation
                # download YouTube can refuse (HTTP 429). Prefer the
                # playlist so those languages load directly. This is
                # a direct metadata marker only; entries are never
                # probed or downloaded to test whether they are dead.
                hls = [e for e in entries if _has_hls_caption_playlist(e.get("url"))]
                if source and not hls:
                    # YouTube lists about 159 on-demand translated
                    # languages, but its own site does not offer them
                    # in the top-level caption list and refuses most
                    # of those downloads outside its player. Hide
                    # tlang-only entries instead of offering dead
                    # menu choices; manual tracks, original auto
                    # captions, and HLS-served languages stay.
                    continue
                if hls:
                    named = next((e for e in entries if e.get("name")), best)
                    best = dict(hls[0], name=named.get("name"))
            entry = {
                "language": language,
                "label": best.get("name")
                or manual_names.get(language)
                or manual_names.get(re.split(r"[-_]", language, maxsplit=1)[0].lower())
                or language,
                "url": best["url"],
                "format": (best.get("ext") or "").lower(),
                "auto": auto,
                # Tracks the app must not fetch directly: manual
                # timedtext URLs are marked impersonate by yt-dlp,
                # and auto-generated HLS segment URLs are the same
                # timedtext endpoints -- a plain app fetch can get
                # an empty body on some networks while the track
                # is listed. Flagging both makes the app ask this
                # plugin to download the track itself (action
                # "subtitle"); shipped LangPlayer already honours
                # this flag, so no app update is needed.
                "impersonate": bool(best.get("impersonate")) or auto,
            }
            if source:
                entry["translated"] = True
                entry["sourceLanguage"] = source
            subtitles.append(entry)
    return subtitles


def _diagnostic_hint(stderr):
    detail = (stderr or "").lower()
    if any(
        marker in detail
        for marker in (
            "no supported javascript runtime",
            "javascript runtime",
            "n challenge",
            "signature solving",
        )
    ):
        return "YouTube could not provide a playable stream; try again later."
    if "po token" in detail or "po_token" in detail:
        return "YouTube requires an unavailable verification token for this video."
    if "sabr" in detail:
        return "This YouTube client returned no playable formats; try again later."
    if any(marker in detail for marker in ("sign in to confirm", "not a bot", "429")):
        return "YouTube is blocking or rate-limiting this request; try again later."
    return ""


def _probe_url(stream):
    request = urllib.request.Request(stream["url"])
    for name, value in (stream.get("headers") or {}).items():
        request.add_header(name, value)
    request.add_header("Range", "bytes=0-0")
    try:
        with urllib.request.urlopen(request, timeout=4) as response:
            response.read(1)
            return False
    except urllib.error.HTTPError as error:
        error.close()
        return error.code in (401, 403, 404)
    except Exception:
        return False


def _probe_streams(streams):
    """Return true only when a selected stream is known to be unavailable."""
    if os.environ.get("LANGPLAYER_PLUGIN_NO_PROBE") == "1":
        return False
    video = next((stream for stream in streams if stream["kind"] == "video"), None)
    if not video:
        return False
    selected = [video]
    audio = [stream for stream in streams if stream["kind"] == "audio"]
    if audio:
        selected.append(next((stream for stream in audio if stream.get("original")), audio[0]))
    with ThreadPoolExecutor(max_workers=len(selected)) as executor:
        return any(executor.map(_probe_url, selected))


def _parse_result(proc, quality_height):
    try:
        info = json.loads(proc.stdout)
    except (ValueError, TypeError):
        return None
    if not isinstance(info, dict):
        return None

    # --no-playlist should prevent this, but unwrap a playlist if one
    # slips through so the first video still opens.
    if info.get("_type") == "playlist" and info.get("entries"):
        info = info["entries"][0] or {}
    if not isinstance(info, dict):
        return None

    qualities, streams = choose_streams(
        info.get("formats") or [],
        quality_height,
        info.get("language") or "",
    )
    if not streams:
        return None
    video = next((stream for stream in streams if stream["kind"] == "video"), None)
    return {
        "title": info.get("title") or "",
        "durationSeconds": int(info.get("duration") or 0),
        "qualities": qualities,
        "streams": streams,
        "subtitles": collect_subtitles(info),
        "_height": int(video.get("height") or 0) if video else 0,
        "_available_height": max((q["height"] for q in qualities), default=0),
    }


def _merge_subtitles(merged, subtitles):
    """Union subtitle tracks across resolve attempts.

    Different player clients list different tracks (one may omit the
    auto-generated captions another lists). Picking the best streams
    must not silently drop subtitle choices the user was offered.
    """
    for sub in subtitles or []:
        if _is_dead_translated(sub):
            # Never let a tlang-only translated entry back into the
            # menu through another resolve attempt. Direct metadata
            # only; nothing is probed to decide this.
            continue
        key = (sub.get("language"), bool(sub.get("auto")))
        if key not in merged or _is_dead_translated(merged[key]):
            merged[key] = sub
        else:
            # Prefer the direct HLS playlist entry over a timedtext
            # entry for the same language, whichever attempt listed
            # it; the playlist segments load directly in that
            # language while the timedtext download can be refused.
            if _has_hls_caption_playlist(sub.get("url")) and not _has_hls_caption_playlist(
                merged[key].get("url")
            ):
                merged[key] = dict(sub)
                continue
            merged[key] = dict(merged[key])
            if sub.get("impersonate") and not merged[key].get("impersonate"):
                merged[key]["impersonate"] = True
            # One client may list the track without the translated
            # marker another client carries; keep the marker and the
            # original language so the one-try direct attempt still works.
            if sub.get("translated") and not merged[key].get("translated"):
                merged[key]["translated"] = True
                if sub.get("sourceLanguage"):
                    merged[key]["sourceLanguage"] = sub["sourceLanguage"]
    return merged


def _result_score(result):
    return (result["_height"], len(result["streams"]), result["_available_height"])


def _ensure_ytdlp_and_runtime():
    """(yt-dlp path, js_runtime tuple or None); yt-dlp None if unavailable."""
    override_set = bool(os.environ.get("LANGPLAYER_YTDLP_PATH", "").strip())
    js_override_set = bool(os.environ.get("LANGPLAYER_JS_RUNTIME_PATH", "").strip())
    user_runtime = find_js_runtime()
    if override_set:
        ytdlp = find_ytdlp()
        deno_path = None
        if ytdlp and not js_override_set and not user_runtime:
            try:
                _, deno_path = _ensure_managed_tools(
                    True, manage_ytdlp=False
                )
            except Exception:
                deno_path = None
    else:
        try:
            ytdlp, deno_path = _ensure_managed_tools(
                not js_override_set and not user_runtime
            )
        except Exception:
            ytdlp, deno_path = None, None
        if not ytdlp:
            ytdlp = find_ytdlp()
    if not ytdlp:
        return None, None

    js_runtime = user_runtime
    if not js_override_set and not js_runtime and deno_path:
        js_runtime = ("deno", deno_path)
    return ytdlp, js_runtime


def subtitle_attempts(auto, translated=False):
    """(player clients, timeout seconds) per subtitle download attempt.

    Manual tracks: android_vr answers in a few seconds. It has no
    auto-generated captions at all (verified live twice: exits
    cleanly, writes nothing; android_vr,web_safari,mweb and mweb/tv
    likewise carry none), so auto attempts must only use clients
    that actually carry auto captions: the default clients first
    (fastest live, about 8s), then web_embedded,visionos,android_vr,
    then visionos alone. Budgets are sized from those live timings
    so a failing download reports back instead of leaving the user
    waiting about 100 seconds with no answer (issue #123).

    Kept auto-translated tracks (direct HLS playlist) get one
    plugin-download attempt only if that playlist comes back empty:
    YouTube's on-demand translated download can be refused outright
    (HTTP 429, verified live across clients and formats) while the
    original auto captions work. Dead tlang-only tracks are hidden
    at resolve time, not tried. Burning three attempts first only
    makes the user wait and burns rate limit.
    """
    if auto and translated:
        return ((None, 30),)
    if auto:
        return ((None, 30), (ATTEMPTS[1][0], 25), ("visionos", 25))
    return (("android_vr", 30), (None, 40), (ATTEMPTS[1][0], 35))


def fetch_subtitle(url, language, auto, translated=False):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", language or ""):
        return fail("Those subtitles are not available.")
    ytdlp, js_runtime = _ensure_ytdlp_and_runtime()
    if not ytdlp:
        return fail(MISSING_MESSAGE)
    for player_clients, timeout in subtitle_attempts(auto, translated):
        with tempfile.TemporaryDirectory(prefix="langplayer-subs-") as tmp:
            template = os.path.join(tmp, "subtitle.%(ext)s")
            command = build_subtitle_command(
                ytdlp, url, language, auto, template, player_clients, js_runtime
            )
            try:
                proc = subprocess.run(
                    command,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    timeout=timeout,
                )
            except (subprocess.TimeoutExpired, OSError):
                continue
            candidates = []
            for name in os.listdir(tmp):
                path = os.path.join(tmp, name)
                if os.path.isfile(path) and os.path.getsize(path) > 0:
                    candidates.append(path)
            if not candidates:
                continue
            path = max(candidates, key=os.path.getsize)
            if os.path.getsize(path) > 4 * 1024 * 1024:
                continue
            with open(path, "rb") as handle:
                text = handle.read().decode("utf-8", "replace")
            if "-->" not in text:
                continue
            emit(
                {
                    "ok": True,
                    "text": text,
                    "format": "srt",
                    "language": language,
                    "auto": bool(auto),
                }
            )
            return 0
    return fail("Couldn't load those subtitles.")


def resolve(url, quality_height):
    ytdlp, js_runtime = _ensure_ytdlp_and_runtime()
    if not ytdlp:
        return fail(MISSING_MESSAGE)
    best_result = None
    best_probe_good_result = None
    last_probe_bad_result = None
    probe_count = 0
    all_probes_bad = True
    merged_subtitles = {}
    timed_out = False
    hint = ""
    for attempt_index, (player_clients, timeout) in enumerate(ATTEMPTS):
        command = build_ytdlp_command(ytdlp, url, player_clients, js_runtime)
        try:
            proc = subprocess.run(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            proc = None
            timed_out = True
        except OSError:
            return fail(MISSING_MESSAGE)

        if (
            proc is not None
            and proc.returncode != 0
            and js_runtime
            and "--js-runtimes" in (proc.stderr or "").lower()
            and any(
                marker in (proc.stderr or "").lower()
                for marker in ("unknown option", "unrecognized", "no such option")
            )
        ):
            command = build_ytdlp_command(ytdlp, url, player_clients)
            try:
                proc = subprocess.run(
                    command,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    timeout=timeout,
                )
            except subprocess.TimeoutExpired:
                proc = None
                timed_out = True
            except OSError:
                return fail(MISSING_MESSAGE)

        if proc is None:
            continue
        hint = hint or _diagnostic_hint(proc.stderr or "")
        if proc.returncode != 0:
            continue

        result = _parse_result(proc, quality_height)
        if result is None:
            continue
        _merge_subtitles(merged_subtitles, result.get("subtitles"))
        if best_result is None or _result_score(result) > _result_score(best_result):
            best_result = result

        degraded = result["_available_height"] <= 360
        probe_bad = _probe_streams(result["streams"])
        probe_count += 1
        if probe_bad:
            last_probe_bad_result = result
        else:
            all_probes_bad = False
            if (
                best_probe_good_result is None
                or _result_score(result) > _result_score(best_probe_good_result)
            ):
                best_probe_good_result = result
        if not degraded and not probe_bad:
            break
        if (
            attempt_index == 1
            and degraded
            and not probe_bad
            and best_probe_good_result is not None
            and best_probe_good_result["_available_height"] <= 360
        ):
            break

    if best_probe_good_result is not None:
        best_result = best_probe_good_result
    elif probe_count and all_probes_bad and last_probe_bad_result is not None:
        best_result = last_probe_bad_result
    if best_result is None:
        message = "Opening this link took too long. Please try again." if timed_out else "Could not open this link."
        if hint:
            message += " " + hint
        return fail(message)

    if merged_subtitles:
        best_result["subtitles"] = sorted(
            merged_subtitles.values(),
            key=lambda sub: (bool(sub.get("auto")), sub.get("language") or ""),
        )
    best_result.pop("_height", None)
    best_result.pop("_available_height", None)
    if hint:
        best_result["hint"] = hint
    emit(best_result)
    return 0


def setup_tools():
    ytdlp_override = bool(os.environ.get("LANGPLAYER_YTDLP_PATH", "").strip())
    js_override = bool(os.environ.get("LANGPLAYER_JS_RUNTIME_PATH", "").strip())
    user_runtime = find_js_runtime()
    if ytdlp_override:
        ytdlp = find_ytdlp()
        deno_path = None
        if ytdlp and not js_override and not user_runtime:
            try:
                _, deno_path = _ensure_managed_tools(
                    True,
                    manage_ytdlp=False,
                    setup_budget=SETUP_BUDGET,
                )
            except Exception:
                deno_path = None
    else:
        try:
            ytdlp, deno_path = _ensure_managed_tools(
                not js_override and not user_runtime,
                setup_budget=SETUP_BUDGET,
            )
        except Exception:
            ytdlp, deno_path = None, None
        if not ytdlp:
            ytdlp = find_ytdlp()
    if not ytdlp:
        return fail(MISSING_MESSAGE)

    state = _read_state(plugin_data_dir())
    versions = state.get("versions", {})
    if ytdlp_override:
        ytdlp_version = "user-installed"
    else:
        ytdlp_version = versions.get("yt-dlp", "user-installed")
    if user_runtime:
        runtime_version = user_runtime[0] + " (user-installed)"
    elif deno_path:
        # Shared Deno is always the pinned version, whoever installed it.
        try:
            runtime_version = _read_pins()["deno"]["version"]
        except Exception:
            runtime_version = versions.get("deno", "managed")
    else:
        runtime_version = None
    emit(
        {
            "ok": True,
            "ytDlpVersion": ytdlp_version,
            "jsRuntimeVersion": runtime_version,
        }
    )
    return 0


def main():
    try:
        request = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return fail("Invalid request.")
    if not isinstance(request, dict):
        return fail("Invalid request.")

    action = request.get("action")
    if action == "setup":
        return setup_tools()
    if action not in ("resolve", "subtitle"):
        return fail("Unsupported action.")

    url = (request.get("url") or "").strip()
    if not url.lower().startswith(("http://", "https://")):
        return fail("This link is not supported.")
    if action == "subtitle":
        return fetch_subtitle(
            url,
            (request.get("language") or "").strip(),
            bool(request.get("auto")),
            bool(request.get("translated")),
        )

    try:
        quality_height = int(request.get("qualityHeight") or 0)
    except (TypeError, ValueError):
        quality_height = 0

    return resolve(url, quality_height)


if __name__ == "__main__":
    sys.exit(main())
