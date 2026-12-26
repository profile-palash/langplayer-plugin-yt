#!/usr/bin/env python3
"""LangPlayer source plugin: YouTube links via the user's own yt-dlp.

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

This plugin never bundles or downloads yt-dlp. It only runs a copy the
user has already installed (found on PATH, in a common install location,
or pointed to by the LANGPLAYER_YTDLP_PATH environment variable).
"""

import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

MISSING_MESSAGE = "Please install yt-dlp on your computer to open this link."
JS_RUNTIME_NAMES = ("deno", "node", "quickjs", "bun")
ATTEMPTS = (
    (None, 30),
    ("web_embedded,visionos,android_vr", 25),
    ("android_vr,web_safari,mweb", 25),
)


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


def collect_subtitles(info):
    subtitles = []
    for key, auto in (("subtitles", False), ("automatic_captions", True)):
        tracks = info.get(key) or {}
        for language in sorted(tracks):
            entries = [e for e in (tracks[language] or []) if e.get("url")]
            if not entries:
                continue
            best = min(entries, key=_subtitle_rank)
            subtitles.append(
                {
                    "language": language,
                    "label": best.get("name") or language,
                    "url": best["url"],
                    "format": (best.get("ext") or "").lower(),
                    "auto": auto,
                }
            )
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
        return (
            "Update yt-dlp and install a supported JavaScript runtime "
            "(deno, node, quickjs, or bun); see README."
        )
    if "po token" in detail or "po_token" in detail:
        return (
            "Update yt-dlp and check your PO-token provider plugin; see README."
        )
    if "sabr" in detail:
        return "Update yt-dlp; this YouTube client returned no playable formats. See README."
    if any(marker in detail for marker in ("sign in to confirm", "not a bot", "429")):
        return "YouTube is blocking or rate-limiting this request; try again later. See README."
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


def _result_score(result):
    return (result["_height"], len(result["streams"]), result["_available_height"])


def resolve(url, quality_height):
    ytdlp = find_ytdlp()
    if not ytdlp:
        return fail(MISSING_MESSAGE)

    js_runtime = find_js_runtime()
    best_result = None
    best_probe_good_result = None
    last_probe_bad_result = None
    probe_count = 0
    all_probes_bad = True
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

    best_result.pop("_height", None)
    best_result.pop("_available_height", None)
    if hint:
        best_result["hint"] = hint
    emit(best_result)
    return 0


def main():
    try:
        request = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return fail("Invalid request.")
    if not isinstance(request, dict):
        return fail("Invalid request.")

    action = request.get("action")
    if action != "resolve":
        return fail("Unsupported action.")

    url = (request.get("url") or "").strip()
    if not url.lower().startswith(("http://", "https://")):
        return fail("This link is not supported.")

    try:
        quality_height = int(request.get("qualityHeight") or 0)
    except (TypeError, ValueError):
        quality_height = 0

    return resolve(url, quality_height)


if __name__ == "__main__":
    sys.exit(main())
