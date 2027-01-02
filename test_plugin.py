#!/usr/bin/env python3
"""Contract test for the LangPlayer YouTube plugin (main.py).

Two modes:

  python3 test_plugin.py --fixture
      Offline. Runs the plugin against a fake yt-dlp (a tiny script that
      prints a canned ``-J`` JSON answer), so the plugin's request/response
      contract is verified without any network. Also checks the
      "yt-dlp missing" message.

  python3 test_plugin.py --live [url]
      Runs the plugin against the real yt-dlp found on this machine and a
      public multi-audio test video by default. This is what proves a
      new yt-dlp release still works with the plugin. It can fail for
      network reasons (bot checks, rate limits) that say nothing about the
      plugin, which is why CI falls back to --fixture.

Exit code 0 means the contract held; anything else prints why and exits 1.
"""

import argparse
import contextlib
import importlib.util
import io
import inspect
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from unittest import mock

ROOT = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.join(ROOT, "main.py")
DEFAULT_TEST_URL = "https://www.youtube.com/watch?v=hUYP14z7zOQ"
MISSING_MESSAGE = (
    "Could not set up YouTube playback. Check your internet connection and try again."
)
spec = importlib.util.spec_from_file_location("plugin_main", PLUGIN)
plugin = importlib.util.module_from_spec(spec)
spec.loader.exec_module(plugin)
release_spec = importlib.util.spec_from_file_location(
    "auto_release", os.path.join(ROOT, "auto_release.py")
)
auto_release = importlib.util.module_from_spec(release_spec)
release_spec.loader.exec_module(auto_release)

# A trimmed-down yt-dlp -J answer: three video heights, three audio
# languages, and subtitles.
FIXTURE_INFO = {
    "title": "Fixture Video Title",
    "duration": 596,
    "language": "en",
    "formats": [
        {
            "format_id": "18",
            "url": "https://example.invalid/video-360.mp4",
            "protocol": "https",
            "ext": "mp4",
            "vcodec": "avc1.42001E",
            "acodec": "mp4a.40.2",
            "height": 360,
            "tbr": 600,
            "http_headers": {"User-Agent": "fixture"},
        },
        {
            "format_id": "137",
            "url": "https://example.invalid/video-1080.mp4",
            "protocol": "https",
            "ext": "mp4",
            "vcodec": "avc1.640028",
            "acodec": "none",
            "height": 1080,
            "tbr": 4500,
            "http_headers": {"User-Agent": "fixture"},
        },
        {
            "format_id": "136",
            "url": "https://example.invalid/video-720.mp4",
            "protocol": "https",
            "ext": "mp4",
            "vcodec": "avc1.64001F",
            "acodec": "none",
            "height": 720,
            "tbr": 3000,
        },
        {
            "format_id": "140",
            "url": "https://example.invalid/audio.m4a",
            "protocol": "https",
            "ext": "m4a",
            "vcodec": "none",
            "acodec": "mp4a.40.2",
            "abr": 128,
            "language": "en",
            "format_note": "English original (default), medium",
        },
        {
            "format_id": "141",
            "url": "https://example.invalid/audio-es.m4a",
            "protocol": "https",
            "ext": "m4a",
            "vcodec": "none",
            "acodec": "mp4a.40.2",
            "abr": 128,
            "language": "es",
            "format_note": "Spanish, medium",
        },
        {
            "format_id": "142",
            "url": "https://example.invalid/audio-fr.m4a",
            "protocol": "https",
            "ext": "m4a",
            "vcodec": "none",
            "acodec": "mp4a.40.2",
            "abr": 128,
            "language": "fr",
            "format_note": "French, medium",
            "http_headers": {"User-Agent": "fixture"},
        },
        {
            "format_id": "sb0",
            "url": "https://example.invalid/storyboard.jpg",
            "protocol": "mhtml",
            "ext": "mhtml",
            "vcodec": "none",
            "acodec": "none",
            "height": 90,
        },
    ],
    "subtitles": {
        "en": [
            {"ext": "srt", "url": "https://example.invalid/en.srt", "name": "English", "impersonate": True}
        ],
        "bn": [
            {"ext": "srt", "url": "https://example.invalid/bn.srt", "name": "Bangla", "impersonate": True}
        ],
        "es-ES": [
            {"ext": "srt", "url": "https://example.invalid/es-es.srt", "name": "Spanish (Spain)", "impersonate": True}
        ],
    },
    "automatic_captions": {
        "en": [
            {"ext": "srt", "url": "https://example.invalid/timedtext?lang=en&kind=asr&fmt=srt", "name": "English"}
        ],
        "bn": [
            {"ext": "srt", "url": "https://example.invalid/timedtext?lang=en&tlang=bn&kind=asr&fmt=srt", "name": "Bangla"}
        ],
        "hi": [
            {"ext": "srv3", "url": "https://example.invalid/timedtext?lang=en&tlang=hi&kind=asr&fmt=srv3", "name": "Hindi"},
            {"ext": "srt", "url": "https://example.invalid/timedtext?lang=en&tlang=hi&kind=asr&fmt=srt", "name": "Hindi"},
        ],
        "es": [
            {"ext": "srt", "url": "https://example.invalid/timedtext?lang=en&tlang=es&kind=asr&fmt=srt", "name": "Spanish"},
            {"ext": "vtt", "url": "https://example.invalid/api/manifest/hls_timedtext_playlist/x/playlist/index.m3u8"},
        ],
        "ar": [
            {"ext": "srt", "url": "https://example.invalid/timedtext?lang=en&tlang=ar&kind=asr&fmt=srt", "name": "Arabic"},
            {"ext": "vtt", "url": "https://example.invalid/api/manifest/hls_timedtext_playlist/y/playlist/index.m3u8"},
        ],
        # Unnamed HLS-only auto track: label comes from the uploaded
        # track name, not the raw language code.
        "es-ES": [
            {"ext": "vtt", "url": "https://example.invalid/api/manifest/hls_timedtext_playlist/z/playlist/index.m3u8"},
        ],
    },
}


def run_plugin(url, quality_height=0, extra_env=None):
    env = dict(os.environ)
    if extra_env:
        env.update(extra_env)
    proc = subprocess.run(
        [sys.executable, PLUGIN],
        input=json.dumps(
            {"action": "resolve", "url": url, "qualityHeight": quality_height}
        ),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=120,
        env=env,
    )
    if proc.returncode != 0:
        raise AssertionError(
            "plugin exited %d: %s" % (proc.returncode, proc.stderr.strip()[:500])
        )
    try:
        return json.loads(proc.stdout)
    except ValueError:
        raise AssertionError("plugin did not print JSON: %r" % proc.stdout[:500])


def check_contract(answer, expect_title=None):
    if "error" in answer:
        raise AssertionError("plugin returned error: %s" % answer.get("message"))
    title = answer.get("title") or ""
    if not title:
        raise AssertionError("answer has no title")
    if expect_title and title != expect_title:
        raise AssertionError("title %r != expected %r" % (title, expect_title))
    qualities = answer.get("qualities") or []
    if not qualities or not all(q.get("height") for q in qualities):
        raise AssertionError("answer has no usable qualities: %r" % qualities)
    streams = answer.get("streams") or []
    videos = [s for s in streams if s.get("kind") == "video" and s.get("url")]
    if not videos:
        raise AssertionError("answer has no video stream: %r" % streams)
    if not isinstance(answer.get("subtitles"), list):
        raise AssertionError("answer subtitles is not a list")
    return title, qualities, streams


def test_fixture():
    with tempfile.TemporaryDirectory() as tmp:
        fake = os.path.join(tmp, "yt-dlp")
        with open(fake, "w", encoding="utf-8") as fh:
            fh.write(
                "#!/usr/bin/env python3\n"
                "import json, os, sys\n"
                "with open(os.environ['LANGPLAYER_TEST_ARGS'], 'a') as log:\n"
                "    log.write(json.dumps(sys.argv[1:]) + '\\n')\n"
                "client = any(arg.startswith('youtube:player_client=') "
                "for arg in sys.argv)\n"
                "if os.environ.get('LANGPLAYER_TEST_FAIL_DEFAULT') and not client:\n"
                "    print('ERROR: SABR client returned no playable formats', "
                "file=sys.stderr)\n"
                "    sys.exit(1)\n"
                "if os.environ.get('LANGPLAYER_TEST_UNKNOWN_JS_OPTION') and "
                "'--js-runtimes' in sys.argv:\n"
                "    print('yt-dlp: error: no such option: --js-runtimes', "
                "file=sys.stderr)\n"
                "    sys.exit(2)\n"
                "if os.environ.get('LANGPLAYER_TEST_FAIL_ALL'):\n"
                "    print(os.environ['LANGPLAYER_TEST_FAIL_ALL'], file=sys.stderr)\n"
                "    sys.exit(1)\n"
                "info = json.loads(%r)\n"
                "scenario = os.environ.get('LANGPLAYER_TEST_SCENARIO')\n"
                "client_arg = next((arg for arg in sys.argv if "
                "arg.startswith('youtube:player_client=')), '')\n"
                "if scenario and client_arg == "
                "'youtube:player_client=android_vr,web_safari,mweb':\n"
                "    print('ERROR: later attempt intentionally unavailable', "
                "file=sys.stderr)\n"
                "    sys.exit(1)\n"
                "if scenario == 'lowres' or (scenario == 'good360_bad720' "
                "and not client_arg):\n"
                "    info['formats'] = [fmt for fmt in info['formats'] "
                "if not fmt.get('height') or fmt['height'] <= 360]\n"
                "if scenario == 'lowres':\n"
                "    scenario_url = os.environ['VIDEO_URL_LOW']\n"
                "elif scenario == 'good360_bad720' and not client_arg:\n"
                "    scenario_url = os.environ['VIDEO_URL_LOW']\n"
                "elif scenario == 'good360_bad720':\n"
                "    scenario_url = os.environ['VIDEO_URL_BAD']\n"
                "else:\n"
                "    scenario_url = None\n"
                "if scenario_url:\n"
                "    for fmt in info['formats']:\n"
                "        if fmt.get('vcodec') != 'none':\n"
                "            fmt['url'] = scenario_url\n"
                "video_url = os.environ.get('VIDEO_URL_GOOD' if client "
                "else 'VIDEO_URL_BAD')\n"
                "if video_url and not scenario:\n"
                "    for fmt in info['formats']:\n"
                "        if fmt.get('vcodec') != 'none':\n"
                "            fmt['url'] = video_url\n"
                "print(json.dumps(info))\n"
                % (json.dumps(FIXTURE_INFO),)
            )
        os.chmod(fake, os.stat(fake).st_mode | stat.S_IEXEC)

        args_file = os.path.join(tmp, "args.jsonl")
        runtime = os.path.join(tmp, "node")
        with open(runtime, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\nexit 0\n")
        os.chmod(runtime, os.stat(runtime).st_mode | stat.S_IEXEC)
        env = {
            "LANGPLAYER_YTDLP_PATH": fake,
            "LANGPLAYER_TEST_ARGS": args_file,
            "LANGPLAYER_PLUGIN_NO_PROBE": "1",
            "LANGPLAYER_JS_RUNTIME_PATH": "node:" + runtime,
        }
        answer = run_plugin(
            DEFAULT_TEST_URL, extra_env=env
        )
        title, qualities, streams = check_contract(
            answer, expect_title="Fixture Video Title"
        )
        heights = [q["height"] for q in qualities]
        if heights != [1080, 720, 360]:
            raise AssertionError("unexpected quality heights: %r" % heights)
        if streams[0]["height"] != 720:
            raise AssertionError("auto quality should cap at 720p: %r" % streams)
        audios = [s for s in streams if s["kind"] == "audio"]
        if [s["language"] for s in audios] != ["en", "fr", "es"]:
            raise AssertionError("audio languages missing or unordered: %r" % audios)
        if not audios[0]["original"]:
            raise AssertionError("original audio was not listed first")
        if not answer["subtitles"]:
            raise AssertionError("expected subtitles in fixture answer")
        with open(args_file, encoding="utf-8") as fh:
            command = json.loads(fh.readline())
        for argument in (
            "-J",
            "--no-playlist",
            "--socket-timeout",
            "10",
            "--extractor-retries",
            "1",
            "youtube:skip=dash,translated_subs",
            "--js-runtimes",
            "node:" + runtime,
        ):
            if argument not in command:
                raise AssertionError("missing command argument %r: %r" % (argument, command))
        if "--no-warnings" in command:
            raise AssertionError("--no-warnings hides extractor diagnostics")
        print("fixture: title=%r qualities=%s audio=%s subtitles=%d"
              % (title, heights, [s["language"] for s in audios], len(answer["subtitles"])))

        # Quality cap is honoured.
        capped = run_plugin(
            DEFAULT_TEST_URL, quality_height=360,
            extra_env=env,
        )
        check_contract(capped)
        if capped["streams"][0]["height"] != 360:
            raise AssertionError("quality cap ignored: %r" % capped["streams"])

        # A failed default-client attempt is retried with alternate clients.
        with open(args_file, "w", encoding="utf-8"):
            pass
        fallback_env = dict(env)
        fallback_env["LANGPLAYER_TEST_FAIL_DEFAULT"] = "1"
        fallback = run_plugin(DEFAULT_TEST_URL, extra_env=fallback_env)
        check_contract(fallback)
        with open(args_file, encoding="utf-8") as fh:
            commands = [json.loads(line) for line in fh]
        if len(commands) != 2:
            raise AssertionError("expected one alternate-client retry: %r" % commands)
        if not any(
            argument == "youtube:player_client=web_embedded,visionos,android_vr"
            for argument in commands[1]
        ):
            raise AssertionError("fallback did not use alternate clients: %r" % commands[1])
        for argument in ("--no-playlist", "youtube:skip=dash,translated_subs"):
            if argument not in commands[1]:
                raise AssertionError("fallback omitted %r: %r" % (argument, commands[1]))
        if "hint" not in fallback or "update yt-dlp" in fallback["hint"].lower():
            raise AssertionError("unexpected user-facing SABR hint: %r" % fallback)

        # Older yt-dlp versions reject --js-runtimes; retry that attempt once
        # without the optional flag.
        with open(args_file, "w", encoding="utf-8"):
            pass
        old_ytdlp_env = dict(env)
        old_ytdlp_env["LANGPLAYER_TEST_UNKNOWN_JS_OPTION"] = "1"
        old_ytdlp = run_plugin(DEFAULT_TEST_URL, extra_env=old_ytdlp_env)
        check_contract(old_ytdlp)
        with open(args_file, encoding="utf-8") as fh:
            commands = [json.loads(line) for line in fh]
        if (
            len(commands) != 2
            or "--js-runtimes" not in commands[0]
            or "--js-runtimes" in commands[1]
        ):
            raise AssertionError("old yt-dlp compatibility retry failed: %r" % commands)

        # Provider/runtime diagnostics stay actionable without exposing raw
        # yt-dlp stderr in the user-facing error.
        with open(args_file, "w", encoding="utf-8"):
            pass
        token_env = dict(env)
        token_env["LANGPLAYER_TEST_FAIL_ALL"] = "ERROR: PO Token required"
        token_error = run_plugin(DEFAULT_TEST_URL, extra_env=token_env)
        if (
            "error" not in token_error
            or "verification token" not in token_error.get("message", "")
            or "ERROR:" in token_error.get("message", "")
            or "yt-dlp" in token_error.get("message", "").lower()
        ):
            raise AssertionError("PO-token diagnostic was not plain and actionable: %r" % token_error)

        # A rejected stream URL triggers an alternate-client attempt.
        requests = []

        class ProbeHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append(self.path)
                status = 403 if self.path == "/bad" else 206
                self.send_response(status)
                self.send_header("Content-Length", "1")
                self.end_headers()
                if status == 206:
                    self.wfile.write(b"x")

            def log_message(self, *_args):
                pass

        server = HTTPServer(("127.0.0.1", 0), ProbeHandler)
        server_thread = threading.Thread(target=server.serve_forever)
        server_thread.daemon = True
        server_thread.start()
        try:
            host = "http://127.0.0.1:%d" % server.server_port
            probe_env = dict(env)
            probe_env.pop("LANGPLAYER_PLUGIN_NO_PROBE")
            probe_env["VIDEO_URL_BAD"] = host + "/bad"
            probe_env["VIDEO_URL_GOOD"] = host + "/good"
            with open(args_file, "w", encoding="utf-8"):
                pass
            probed = run_plugin(DEFAULT_TEST_URL, extra_env=probe_env)
            check_contract(probed)
            with open(args_file, encoding="utf-8") as fh:
                commands = [json.loads(line) for line in fh]
            if len(commands) != 2 or "/bad" not in requests or "/good" not in requests:
                raise AssertionError(
                    "403 probe did not trigger fallback: commands=%r requests=%r"
                    % (commands, requests)
                )

            # If all client URLs fail their probes, return the final streams
            # instead of converting the transient probe result into an error.
            requests[:] = []
            with open(args_file, "w", encoding="utf-8"):
                pass
            all_bad_env = dict(probe_env)
            all_bad_env["VIDEO_URL_GOOD"] = host + "/bad"
            all_bad = run_plugin(DEFAULT_TEST_URL, extra_env=all_bad_env)
            check_contract(all_bad)
            with open(args_file, encoding="utf-8") as fh:
                commands = [json.loads(line) for line in fh]
            if len(commands) != 3 or all_bad["streams"][0]["url"] != host + "/bad":
                raise AssertionError(
                    "all-bad probes should return the last streams: %r" % all_bad
                )

            # A good 360p result must beat a higher-resolution candidate
            # whose URL is known-bad, even when the final attempt fails.
            with open(args_file, "w", encoding="utf-8"):
                pass
            good360_env = dict(probe_env)
            good360_env["LANGPLAYER_TEST_SCENARIO"] = "good360_bad720"
            good360_env["VIDEO_URL_LOW"] = host + "/good360"
            good360 = run_plugin(DEFAULT_TEST_URL, extra_env=good360_env)
            check_contract(good360)
            with open(args_file, encoding="utf-8") as fh:
                commands = [json.loads(line) for line in fh]
            if (
                len(commands) != 3
                or good360["streams"][0]["height"] != 360
                or good360["streams"][0]["url"] != host + "/good360"
            ):
                raise AssertionError(
                    "probe-good 360p must beat probe-bad 720p: %r" % good360
                )

            # When both initial clients confirm a <=360p stream, stop before
            # the final alternate-client attempt.
            with open(args_file, "w", encoding="utf-8"):
                pass
            lowres_env = dict(probe_env)
            lowres_env["LANGPLAYER_TEST_SCENARIO"] = "lowres"
            lowres_env["VIDEO_URL_LOW"] = host + "/good-low"
            lowres = run_plugin(DEFAULT_TEST_URL, extra_env=lowres_env)
            check_contract(lowres)
            with open(args_file, encoding="utf-8") as fh:
                commands = [json.loads(line) for line in fh]
            if (
                len(commands) != 2
                or lowres["streams"][0]["height"] != 360
                or lowres["streams"][0]["url"] != host + "/good-low"
            ):
                raise AssertionError(
                    "low-resolution result should stop after attempt B: %r" % lowres
                )
        finally:
            server.shutdown()
            server.server_close()
            server_thread.join(timeout=2)

    # Missing yt-dlp: exact user-facing message, nothing else.
    missing = run_plugin(
        DEFAULT_TEST_URL,
        extra_env={"LANGPLAYER_YTDLP_PATH": "/nonexistent/yt-dlp"},
    )
    if missing.get("message") != MISSING_MESSAGE:
        raise AssertionError("unexpected missing-tool answer: %r" % missing)
    print("fixture: missing yt-dlp message OK")
    test_subtitle_download()
    test_managed_tools()
    print("FIXTURE TEST PASSED")



def test_subtitle_download():
    # Manual tracks marked impersonate must be flagged for the app, and
    # the subtitle action must download through yt-dlp itself (a plain
    # app fetch of the timedtext URL can return an empty body).
    subs = plugin.collect_subtitles(FIXTURE_INFO)
    manual = [s for s in subs if not s["auto"]]
    if not manual or manual[0].get("impersonate") is not True:
        raise AssertionError("manual subtitle impersonate flag lost: %r" % subs)
    auto = [s for s in subs if s["auto"]]
    # Auto-generated tracks must also be flagged: their HLS segment
    # URLs are timedtext endpoints that can return an empty body to a
    # plain app fetch, so LangPlayer must ask the plugin to download
    # them itself, exactly like manual tracks. Shipped LangPlayer
    # already honours the flag, so this is a plugin-only fix.
    if not auto or auto[0].get("impersonate") is not True:
        raise AssertionError("auto subtitle impersonate flag wrong: %r" % subs)
    # Dead auto-translated tracks are hidden by direct metadata
    # only: Bangla/Hindi here are tlang-only on-demand translations
    # with no HLS caption playlist, the class YouTube refuses
    # outside its own player and does not offer in its top-level
    # caption list. No entry is probed or downloaded to decide.
    # Manual Bangla and the original auto English track stay.
    by_language = {(s["language"], s["auto"]): s for s in subs}
    for target in ("bn", "hi"):
        if (target, True) in by_language:
            raise AssertionError("dead auto-translated %s must be hidden: %r" % (target, subs))
    if ("bn", False) not in by_language:
        raise AssertionError("manual Bangla must stay: %r" % subs)
    if by_language[("en", True)].get("translated"):
        raise AssertionError("original auto track must not be translated: %r" % subs)
    # A translated language with an HLS caption playlist stays and
    # must offer that playlist: its segments are served directly in
    # that language, while the timedtext entry is the refused
    # on-demand translation.
    for target, label in (("es", "Spanish"), ("ar", "Arabic")):
        track = by_language.get((target, True)) or {}
        if "hls_timedtext_playlist" not in (track.get("url") or "") or track.get("label") != label:
            raise AssertionError("auto HLS playlist must be preferred for %s: %r" % (target, subs))
        if track.get("translated") is not True or track.get("sourceLanguage") != "en":
            raise AssertionError("kept auto-translated %s flag wrong: %r" % (target, subs))
    if by_language.get(("es-ES", True), {}).get("label") != "Spanish (Spain)":
        raise AssertionError("unnamed HLS auto label must be plain: %r" % subs)
    if plugin.subtitle_languages("en-orig", True) != ["en-orig", "en"]:
        raise AssertionError("en-orig variants wrong")
    if plugin.subtitle_languages("en", True) != ["en", "en-orig"]:
        raise AssertionError("en variants wrong")
    if plugin.subtitle_languages("ar", False) != ["ar"]:
        raise AssertionError("manual language must stay exact")

    command = plugin.build_subtitle_command(
        "yt-dlp", "https://www.youtube.com/watch?v=x", "ar", False,
        "/tmp/subtitle.%(ext)s", None, ("deno", "/tmp/deno"),
    )
    for argument in ("--skip-download", "--write-subs", "--sub-langs", "ar",
                     "--sub-format", "srt", "--js-runtimes", "deno:/tmp/deno"):
        if argument not in command:
            raise AssertionError("subtitle command missing %r: %r" % (argument, command))
    if "--write-auto-subs" in command:
        raise AssertionError("manual download must not use --write-auto-subs")
    auto_command = plugin.build_subtitle_command(
        "yt-dlp", "https://www.youtube.com/watch?v=x", "en", True,
        "/tmp/subtitle.%(ext)s",
    )
    if "--write-auto-subs" not in auto_command or "--write-subs" in auto_command:
        raise AssertionError("auto download flags wrong: %r" % auto_command)
    if "en,en-orig" not in auto_command:
        raise AssertionError("auto command must ask both spellings: %r" % auto_command)

    # End to end with a fake yt-dlp that writes an SRT file, like the
    # real --write-subs does.
    with tempfile.TemporaryDirectory() as tmp:
        fake = os.path.join(tmp, "yt-dlp")
        with open(fake, "w", encoding="utf-8") as fh:
            fh.write(
                "#!/usr/bin/env python3\n"
                "import sys\n"
                "template = sys.argv[sys.argv.index('-o') + 1]\n"
                "lang = sys.argv[sys.argv.index('--sub-langs') + 1]\n"
                "path = template.replace('%(ext)s', lang + '.srt')\n"
                "with open(path, 'w', encoding='utf-8') as out:\n"
                "    out.write('1\\n00:00:01,000 --> 00:00:02,000\\nHello\\n')\n"
            )
        os.chmod(fake, os.stat(fake).st_mode | stat.S_IEXEC)
        env = dict(os.environ)
        env["LANGPLAYER_YTDLP_PATH"] = fake
        env["LANGPLAYER_JS_RUNTIME_PATH"] = "node:" + fake
        proc = subprocess.run(
            [sys.executable, PLUGIN],
            input=json.dumps({
                "action": "subtitle",
                "url": "https://www.youtube.com/watch?v=x",
                "language": "ar",
                "auto": False,
            }),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            timeout=60, env=env,
        )
        answer = json.loads(proc.stdout)
        if not answer.get("ok") or "-->" not in answer.get("text", ""):
            raise AssertionError("subtitle action failed: %r %s" % (answer, proc.stderr))
        if answer.get("language") != "ar" or answer.get("auto") is not False:
            raise AssertionError("subtitle answer metadata wrong: %r" % answer)

        # A language that could smuggle extra yt-dlp options is refused.
        proc = subprocess.run(
            [sys.executable, PLUGIN],
            input=json.dumps({
                "action": "subtitle",
                "url": "https://www.youtube.com/watch?v=x",
                "language": "en,ar",
                "auto": False,
            }),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            timeout=60, env=env,
        )
        answer = json.loads(proc.stdout)
        if answer.get("ok"):
            raise AssertionError("comma language must be refused: %r" % answer)
    merged = {}
    plugin._merge_subtitles(merged, [
        {"language": "en", "auto": False, "url": "manual-en"},
        {"language": "en", "auto": True, "url": "auto-en"},
        # Timedtext first for Spanish/Arabic; HLS must win either way.
        {"language": "es", "auto": True,
         "url": "https://example.invalid/timedtext?lang=en&tlang=es",
         "translated": True, "sourceLanguage": "en"},
        {"language": "ar", "auto": True,
         "url": "https://example.invalid/api/manifest/hls_timedtext_playlist/y/playlist/index.m3u8",
         "translated": True, "sourceLanguage": "en"},
    ])
    plugin._merge_subtitles(merged, [
        {"language": "en", "auto": False, "url": "other-manual-en"},
        {"language": "ar", "auto": False, "url": "manual-ar"},
        {"language": "en", "auto": True, "url": "auto-en-2", "impersonate": True},
        {"language": "es", "auto": True,
         "url": "https://example.invalid/api/manifest/hls_timedtext_playlist/x/playlist/index.m3u8",
         "translated": True, "sourceLanguage": "en"},
        {"language": "ar", "auto": True,
         "url": "https://example.invalid/timedtext?lang=en&tlang=ar",
         "translated": True, "sourceLanguage": "en"},
        # Dead tlang-only entries never re-enter through merging.
        {"language": "bn", "auto": True,
         "url": "https://example.invalid/timedtext?lang=en&tlang=bn",
         "translated": True, "sourceLanguage": "en"},
        {"language": "hi", "auto": True,
         "url": "https://example.invalid/timedtext?lang=en&tlang=hi",
         "translated": True, "sourceLanguage": "en"},
    ])
    if not merged[("en", True)].get("impersonate"):
        raise AssertionError("merge must keep impersonate flag: %r" % merged)
    if ("bn", True) in merged or ("hi", True) in merged:
        raise AssertionError("merge must hide dead translated entries: %r" % merged)
    if sorted((k, v["url"]) for k, v in merged.items()) != [
        (("ar", False), "manual-ar"),
        (("ar", True),
         "https://example.invalid/api/manifest/hls_timedtext_playlist/y/playlist/index.m3u8"),
        (("en", False), "manual-en"),
        (("en", True), "auto-en"),
        (("es", True),
         "https://example.invalid/api/manifest/hls_timedtext_playlist/x/playlist/index.m3u8"),
    ]:
        raise AssertionError("subtitle merge across attempts wrong: %r" % merged)
    # Auto attempts only use clients that carry auto-generated
    # captions, within a bounded total budget (issue #123): the
    # android_vr,web_safari,mweb combination writes nothing for auto
    # tracks and must not burn the last attempt.
    auto_attempts = plugin.subtitle_attempts(True)
    if [clients for clients, _ in auto_attempts] != [
        None,
        "web_embedded,visionos,android_vr",
        "visionos",
    ]:
        raise AssertionError("auto subtitle attempts wrong: %r" % (auto_attempts,))
    if sum(timeout for _, timeout in auto_attempts) > 80:
        raise AssertionError("auto subtitle budget too long: %r" % (auto_attempts,))
    if plugin.subtitle_attempts(False)[0][0] != "android_vr":
        raise AssertionError("manual subtitle attempts must stay android_vr first")
    # Kept auto-translated tracks (direct HLS playlist) get one
    # plugin-download attempt if that playlist comes back empty,
    # instead of the user waiting through refused downloads
    # (issue #123). Dead tlang-only tracks are hidden, not tried.
    if plugin.subtitle_attempts(True, translated=True) != ((None, 30),):
        raise AssertionError("translated auto attempts must fail fast: %r"
                             % (plugin.subtitle_attempts(True, translated=True),))
    print("fixture: subtitle download OK")


def test_managed_tools():
    pins = plugin._read_pins()
    for tool in pins.values():
        for asset, digest in tool["assets"].items():
            if len(digest) != 64 or any(
                character not in "0123456789abcdef" for character in digest
            ):
                raise AssertionError("invalid pinned SHA-256 for %s" % asset)
    cases = [
        (("Windows", "AMD64", "", ""), ("yt-dlp.exe", "deno-x86_64-pc-windows-msvc.zip")),
        (("Windows", "ARM64", "", ""), ("yt-dlp_arm64.exe", "deno-aarch64-pc-windows-msvc.zip")),
        (("Windows", "x86", "", ""), ("yt-dlp_x86.exe", None)),
        (("Darwin", "x86_64", "", ""), ("yt-dlp_macos", "deno-x86_64-apple-darwin.zip")),
        (("Darwin", "arm64", "", ""), ("yt-dlp_macos", "deno-aarch64-apple-darwin.zip")),
        (("Linux", "x86_64", "glibc", ""), ("yt-dlp_linux", "deno-x86_64-unknown-linux-gnu.zip")),
        (("Linux", "aarch64", "glibc", ""), ("yt-dlp_linux_aarch64", "deno-aarch64-unknown-linux-gnu.zip")),
        (("Linux", "armv7l", "glibc", ""), ("yt-dlp_linux_armv7l", None)),
        (("Linux", "x86_64", "musl", ""), ("yt-dlp_musllinux", None)),
        (("Linux", "aarch64", "musl", ""), ("yt-dlp_musllinux_aarch64", None)),
        (("Plan9", "x86_64", "", ""), (None, None)),
    ]
    for args, expected in cases:
        actual = plugin.platform_assets(*args)
        if actual != expected:
            raise AssertionError(
                "platform_assets%r = %r, expected %r" % (args, actual, expected)
            )
    if plugin._official_asset_name("yt-dlp_linux_armv7l") != "yt-dlp_linux_armv7l.zip":
        raise AssertionError("armv7l executable archive mapping is incorrect")

    with tempfile.TemporaryDirectory() as tmp:
        def fake_download(_url, destination, **_kwargs):
            partial = destination + ".part"
            with open(partial, "wb") as fh:
                fh.write(b"not the pinned tool")
            return partial

        pins = {
            "yt-dlp": {
                "repository": "yt-dlp/yt-dlp",
                "tag": "release",
                "version": "release",
                "assets": {"yt-dlp_linux": "0" * 64},
            }
        }
        with mock.patch.object(plugin, "_download", fake_download):
            try:
                plugin._pinned_install("yt-dlp", "yt-dlp_linux", tmp, pins)
            except ValueError:
                pass
            else:
                raise AssertionError("checksum mismatch did not fail")
        if os.path.exists(os.path.join(tmp, "yt-dlp.part")):
            raise AssertionError("checksum mismatch left an executable partial")

        resume_path = os.path.join(tmp, "resumed")
        with open(resume_path + ".part", "wb") as fh:
            fh.write(b"prefix")

        class RangeResponse:
            status = 206
            def __enter__(self):
                return self
            def __exit__(self, *_args):
                pass
            def read(self, _size):
                if hasattr(self, "read_once"):
                    return b""
                self.read_once = True
                return b"-suffix"

        requests = []
        def fake_urlopen(request, timeout):
            requests.append((request, timeout))
            return RangeResponse()
        with mock.patch.object(plugin.urllib.request, "urlopen", fake_urlopen):
            plugin._download(
                "https://github.com/yt-dlp/yt-dlp/releases/download/test/asset",
                resume_path,
            )
        with open(resume_path + ".part", "rb") as fh:
            if fh.read() != b"prefix-suffix":
                raise AssertionError("partial download was not resumed")
        if requests[0][0].get_header("Range") != "bytes=6-":
            raise AssertionError("resume request omitted the HTTP Range header")
        for untrusted in (
            "http://github.com/yt-dlp/yt-dlp/releases/download/test/asset",
            "https://github.com/example/repo/releases/download/test/asset",
            "https://github.com/yt-dlp/yt-dlp/releases/download/test/../asset",
        ):
            try:
                plugin._download(untrusted, resume_path)
            except ValueError:
                pass
            else:
                raise AssertionError("non-official tool URL was accepted: %s" % untrusted)

        class InterruptedResponse(RangeResponse):
            def read(self, _size):
                raise TimeoutError("simulated network timeout")

        with mock.patch.object(
            plugin.urllib.request,
            "urlopen",
            lambda *_args, **_kwargs: InterruptedResponse(),
        ):
            try:
                plugin._download(
                    "https://github.com/yt-dlp/yt-dlp/releases/download/test/asset",
                    resume_path,
                )
            except TimeoutError:
                pass
        if not os.path.exists(resume_path + ".part"):
            raise AssertionError("interrupted update did not preserve its partial")

        malicious = os.path.join(tmp, "malicious.zip")
        with zipfile.ZipFile(malicious, "w") as archive:
            archive.writestr("../deno", b"bad")
        try:
            plugin._extract_deno(malicious, os.path.join(tmp, "deno"))
        except ValueError:
            pass
        else:
            raise AssertionError("traversal archive member was accepted")
        valid_runtime = os.path.join(tmp, "valid-runtime.zip")
        runtime_path = os.path.join(tmp, "runtime-deno")
        with zipfile.ZipFile(valid_runtime, "w") as archive:
            archive.writestr("deno", b"verified runtime")
        plugin._extract_deno(valid_runtime, runtime_path)
        with open(runtime_path, "rb") as fh:
            if fh.read() != b"verified runtime" or not os.access(runtime_path, os.X_OK):
                raise AssertionError("safe Deno archive member was not installed")

        target = os.path.join(tmp, "managed-tool")
        partial = target + ".part"
        with open(target, "wb") as fh:
            fh.write(b"old")
        with open(partial, "wb") as fh:
            fh.write(b"new")
        real_replace = os.replace

        def fail_new_replace(source, destination):
            if source == partial and destination == target:
                raise PermissionError("simulated executable lock")
            return real_replace(source, destination)

        with mock.patch.object(plugin.os, "replace", fail_new_replace):
            try:
                plugin._replace_binary(partial, target)
            except PermissionError:
                pass
        with open(target, "rb") as fh:
            if fh.read() != b"old":
                raise AssertionError("failed atomic replacement lost old tool")

        with plugin._tool_lock(tmp):
            try:
                with plugin._tool_lock(tmp):
                    pass
            except RuntimeError:
                pass
            else:
                raise AssertionError("lock contention was not detected")

        data_dir = os.path.join(tmp, "state")
        os.makedirs(data_dir)
        # Sentinel private Deno: the weekly update check must not touch it
        # (Deno is pinned/shared; only yt-dlp auto-updates).
        deno_sentinel = os.path.join(data_dir, "deno")
        with open(deno_sentinel, "wb") as fh:
            fh.write(b"pinned deno sentinel")
        state = {
            "last_check": time.time(),
            "versions": {"yt-dlp": "2026.12.12", "deno": "2.9.10"},
        }
        plugin._write_state(data_dir, state)
        with mock.patch.object(plugin, "_api_release") as api:
            plugin._check_updates(data_dir, "yt-dlp_linux")
            if api.called:
                raise AssertionError("weekly release check ran before it was due")
        state["last_check"] = time.time() - plugin.WEEK - 1
        plugin._write_state(data_dir, state)
        with mock.patch.object(
            plugin, "_api_release",
            return_value={"tag_name": "2026.12.12", "assets": []},
        ) as api:
            with mock.patch.object(plugin, "_update_asset") as update:
                plugin._check_updates(data_dir, "yt-dlp_linux", budget=8)
                if update.called:
                    raise AssertionError("update attempted a same-version or downgrade")
                if [call.args[0] for call in api.call_args_list] != ["yt-dlp/yt-dlp"]:
                    raise AssertionError("weekly check queried a tool other than yt-dlp")
                if any(call.kwargs.get("timeout", 99) > 4 for call in api.call_args_list):
                    raise AssertionError("inline release request timeout was not short")

        state["last_check"] = time.time() - plugin.WEEK - 1
        plugin._write_state(data_dir, state)
        with mock.patch.object(
            plugin, "_api_release",
            return_value={"tag_name": "2026.12.13", "assets": []},
        ) as api:
            with mock.patch.object(plugin, "_update_asset") as update:
                plugin._check_updates(data_dir, "yt-dlp_linux", budget=8)
                if update.call_count != 1:
                    raise AssertionError("newer verified yt-dlp was not updated inline")
                if [call.args[0] for call in api.call_args_list] != ["yt-dlp/yt-dlp"]:
                    raise AssertionError("weekly check queried Deno releases")
        state = plugin._read_state(data_dir)
        if state["versions"] != {"yt-dlp": "2026.12.13", "deno": "2.9.10"}:
            raise AssertionError("inline update changed the pinned Deno version")
        with open(deno_sentinel, "rb") as fh:
            if fh.read() != b"pinned deno sentinel":
                raise AssertionError("weekly update check touched Deno")
        state["last_check"] = time.time() - plugin.WEEK - 1
        state["versions"] = {"yt-dlp": "2026.12.12", "deno": "2.9.10"}
        plugin._write_state(data_dir, state)
        update_calls = []
        def timeout_update(asset, _target, _release, deadline):
            update_calls.append((asset, deadline))
            raise TimeoutError("simulated time budget exhausted")
        with mock.patch.object(
            plugin, "_api_release",
            return_value={"tag_name": "2026.12.13", "assets": []},
        ):
            with mock.patch.object(plugin, "_update_asset", side_effect=timeout_update):
                plugin._check_updates(data_dir, "yt-dlp_linux", budget=8)
        retry_state = plugin._read_state(data_dir)
        if len(update_calls) != 1 or retry_state.get("retry_after", 0) <= time.time():
            raise AssertionError("failed inline update was not throttled daily")
        if retry_state["versions"] != state["versions"]:
            raise AssertionError("failed update changed recorded tool versions")
        with mock.patch.object(plugin, "_api_release") as api:
            plugin._check_updates(data_dir, "yt-dlp_linux", budget=8)
            if api.called:
                raise AssertionError("failed inline update was retried before one day")
        release = {
            "tag_name": "2026.12.13",
            "assets": [{"name": "yt-dlp_linux", "digest": "sha256:" + "a" * 64}],
        }
        with mock.patch.object(plugin, "_release_checksum", return_value="b" * 64):
            with mock.patch.object(plugin, "_download") as download:
                try:
                    plugin._update_asset(
                        "yt-dlp_linux",
                        os.path.join(data_dir, "yt-dlp"),
                        release,
                    )
                except ValueError:
                    pass
                else:
                    raise AssertionError("API and release checksum mismatch was accepted")
                if download.called:
                    raise AssertionError("mismatched release was downloaded")
        source = inspect.getsource(plugin)
        if any(token in source for token in ("Popen", "start_new_session", "DETACHED_PROCESS", "--update-tools")):
            raise AssertionError("plugin contains a background updater process")

        # --- Shared Deno (desktop #263) ---
        deno_asset = "deno-x86_64-unknown-linux-gnu.zip"
        real_pins = plugin._read_pins()
        if real_pins["deno"]["version"] != "2.9.10":
            raise AssertionError("Deno pin is not 2.9.10")
        if real_pins["deno"]["repository"] != "denoland/deno":
            raise AssertionError("Deno pin is not the official repository")

        def write_executable(path, content=b"#!/bin/sh\n"):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as fh:
                fh.write(content)
            os.chmod(path, 0o755)
            return path

        def private_duplicates(data):
            return [
                os.path.join(data, name)
                for name in ("deno", "deno.exe", "deno.old", "deno.exe.old")
            ]

        # Path derivation: desktop env wins; data override derives a
        # sibling shared-runtimes (test isolation); neither falls back to
        # ../../shared-runtimes from the plugin folder.
        shared_root = os.path.join(tmp, "desktop-shared")
        with mock.patch.dict(os.environ, {
            "LANGPLAYER_SHARED_RUNTIME_DIR": shared_root,
            "LANGPLAYER_YT_PLUGIN_DATA": os.path.join(tmp, "elsewhere"),
        }, clear=True):
            if plugin._shared_deno_path(real_pins, deno_asset) != os.path.join(
                shared_root, "deno", "2.9.10", "deno"
            ):
                raise AssertionError("shared Deno path ignores desktop env")
        with mock.patch.dict(os.environ, {
            "LANGPLAYER_YT_PLUGIN_DATA": os.path.join(tmp, "plug", "data"),
        }, clear=True):
            if plugin._shared_deno_path(real_pins, deno_asset) != os.path.join(
                tmp, "plug", "shared-runtimes", "deno", "2.9.10", "deno"
            ):
                raise AssertionError("shared Deno path not derived from data override")
        with mock.patch.dict(os.environ, {}, clear=True):
            expected = os.path.normpath(os.path.join(
                plugin.ROOT, "..", "..", "shared-runtimes", "deno", "2.9.10", "deno"
            ))
            if plugin._shared_deno_path(real_pins, deno_asset) != expected:
                raise AssertionError("shared Deno fallback path is wrong")

        # Shared hit: no download, private duplicates removed.
        hit_data = os.path.join(tmp, "hit-data")
        hit_shared = write_executable(
            os.path.join(shared_root, "deno", "2.9.10", "deno"), b"shared deno"
        )
        for duplicate in private_duplicates(hit_data):
            write_executable(duplicate, b"private duplicate")
        with mock.patch.dict(os.environ, {
            "LANGPLAYER_SHARED_RUNTIME_DIR": shared_root,
        }, clear=True):
            with mock.patch.object(plugin, "_download") as download:
                with mock.patch.object(plugin, "_pinned_install") as install:
                    got = plugin._ensure_shared_deno(hit_data, deno_asset, real_pins)
            if got != hit_shared or download.called or install.called:
                raise AssertionError("shared Deno hit downloaded or returned wrong path")
        if any(os.path.exists(path) for path in private_duplicates(hit_data)):
            raise AssertionError("private Deno duplicates kept after shared hit")

        # Migration: private copy with matching recorded version moves to
        # shared with no download; duplicates removed.
        mig_root = os.path.join(tmp, "mig-shared")
        mig_data = os.path.join(tmp, "mig-data")
        write_executable(os.path.join(mig_data, "deno"), b"private pinned deno")
        write_executable(os.path.join(mig_data, "deno.old"), b"old duplicate")
        plugin._write_state(mig_data, {"versions": {"deno": "2.9.10"}})
        with mock.patch.dict(os.environ, {
            "LANGPLAYER_SHARED_RUNTIME_DIR": mig_root,
        }, clear=True):
            with mock.patch.object(plugin, "_download") as download:
                got = plugin._ensure_shared_deno(mig_data, deno_asset, real_pins)
            if download.called:
                raise AssertionError("matching private Deno was re-downloaded")
        if got != os.path.join(mig_root, "deno", "2.9.10", "deno"):
            raise AssertionError("migrated Deno landed outside the shared dir")
        with open(got, "rb") as fh:
            if fh.read() != b"private pinned deno" or not os.access(got, os.X_OK):
                raise AssertionError("migrated Deno content/mode is wrong")
        if any(os.path.exists(path) for path in private_duplicates(mig_data)):
            raise AssertionError("private Deno duplicates kept after migration")

        # Download: no usable private copy -> official pinned zip, SHA-256
        # verified, extracted into the shared version dir.
        zip_path = os.path.join(tmp, "deno-fixture.zip")
        with zipfile.ZipFile(zip_path, "w") as archive:
            archive.writestr("deno", b"downloaded shared deno")
        fixture_pins = {"deno": {
            "repository": "denoland/deno", "version": "2.9.10", "tag": "v2.9.10",
            "assets": {deno_asset: plugin._sha256(zip_path)},
        }}

        def fake_zip_download(url, destination, **_kwargs):
            if url != ("https://github.com/denoland/deno/releases/download/"
                       "v2.9.10/" + deno_asset):
                raise AssertionError("Deno download URL is not the official pin: %s" % url)
            partial = destination + ".part"
            with open(zip_path, "rb") as source, open(partial, "wb") as target:
                target.write(source.read())
            return partial

        dl_root = os.path.join(tmp, "dl-shared")
        dl_data = os.path.join(tmp, "dl-data")
        write_executable(os.path.join(dl_data, "deno"), b"stale private deno")
        plugin._write_state(dl_data, {"versions": {"deno": "2.9.9"}})
        with mock.patch.dict(os.environ, {
            "LANGPLAYER_SHARED_RUNTIME_DIR": dl_root,
        }, clear=True):
            with mock.patch.object(plugin, "_download", side_effect=fake_zip_download):
                got = plugin._ensure_shared_deno(dl_data, deno_asset, fixture_pins)
        with open(got, "rb") as fh:
            if fh.read() != b"downloaded shared deno" or not os.access(got, os.X_OK):
                raise AssertionError("downloaded shared Deno content/mode is wrong")
        if any(os.path.exists(path) for path in private_duplicates(dl_data)):
            raise AssertionError("private Deno duplicates kept after download")

        # Hash mismatch: rejected, no shared binary, private copy kept
        # (it is only deleted after the shared copy is ready).
        bad_pins = {"deno": {
            "repository": "denoland/deno", "version": "2.9.10", "tag": "v2.9.10",
            "assets": {deno_asset: "0" * 64},
        }}
        bad_root = os.path.join(tmp, "bad-shared")
        bad_data = os.path.join(tmp, "bad-data")
        write_executable(os.path.join(bad_data, "deno"), b"stale private deno")
        plugin._write_state(bad_data, {"versions": {"deno": "2.9.9"}})
        with mock.patch.dict(os.environ, {
            "LANGPLAYER_SHARED_RUNTIME_DIR": bad_root,
        }, clear=True):
            with mock.patch.object(plugin, "_download", side_effect=fake_zip_download):
                try:
                    plugin._ensure_shared_deno(bad_data, deno_asset, bad_pins)
                except ValueError:
                    pass
                else:
                    raise AssertionError("shared Deno hash mismatch was accepted")
        if os.path.exists(os.path.join(bad_root, "deno", "2.9.10", "deno")):
            raise AssertionError("hash-mismatched Deno was installed as shared")
        if not os.path.exists(os.path.join(bad_data, "deno")):
            raise AssertionError("private Deno deleted before shared copy was ready")

        # Deno-only setup (user yt-dlp): installs shared, records the pin,
        # and does not set last_check (that is the yt-dlp weekly check).
        only_root = os.path.join(tmp, "only-shared")
        only_data = os.path.join(tmp, "only-data")
        def fake_deno_install(tool, asset, directory, _pins, *_a, **_k):
            return write_executable(os.path.join(directory, "deno"), b"shared")
        with mock.patch.dict(os.environ, {
            "LANGPLAYER_SHARED_RUNTIME_DIR": only_root,
            "LANGPLAYER_YT_PLUGIN_DATA": only_data,
        }, clear=True):
            with mock.patch.object(
                plugin, "detected_platform_assets",
                return_value=("yt-dlp_linux", deno_asset),
            ):
                with mock.patch.object(
                    plugin, "_pinned_install", side_effect=fake_deno_install
                ):
                    only_result = plugin._ensure_managed_tools(
                        True, manage_ytdlp=False, setup_budget=270
                    )
        if only_result != (None, os.path.join(only_root, "deno", "2.9.10", "deno")):
            raise AssertionError("deno-only setup did not return shared Deno")
        only_state = plugin._read_state(only_data)
        if only_state.get("versions", {}).get("deno") != "2.9.10" or "last_check" in only_state or "deno_retry_after" in only_state:
            raise AssertionError("deno-only setup state is wrong: %r" % (only_state,))

        setup_data = os.path.join(tmp, "setup-data")
        installed = []

        def fake_install(tool, asset, directory, _pins, *_args, **_kwargs):
            name = "deno" if tool == "deno" else "yt-dlp"
            path = os.path.join(directory, name)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("#!/bin/sh\n")
            os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)
            installed.append((tool, asset))
            return path

        with mock.patch.dict(
            os.environ, {"LANGPLAYER_YT_PLUGIN_DATA": setup_data}, clear=True
        ):
            with mock.patch.object(
                plugin,
                "detected_platform_assets",
                return_value=("yt-dlp_linux", "deno-x86_64-unknown-linux-gnu.zip"),
            ):
                with mock.patch.object(plugin, "_pinned_install", side_effect=fake_install):
                    with mock.patch.object(plugin, "_check_updates", return_value=True):
                        first_setup = plugin._ensure_managed_tools(True, setup_budget=270)
                        second_setup = plugin._ensure_managed_tools(True, setup_budget=270)
        if len(installed) != 2 or first_setup != second_setup:
            raise AssertionError("managed setup was not idempotent")
        if first_setup[1] != os.path.join(
            tmp, "shared-runtimes", "deno", "2.9.10", "deno"
        ):
            raise AssertionError("setup Deno is not the shared copy: %r" % (first_setup,))
        if os.path.exists(os.path.join(setup_data, "deno")):
            raise AssertionError("setup left a private Deno duplicate")

        setup_output = io.StringIO()
        with mock.patch.dict(
            os.environ, {"LANGPLAYER_YT_PLUGIN_DATA": setup_data}, clear=True
        ):
            with mock.patch.object(plugin, "find_js_runtime", return_value=None):
                with mock.patch.object(
                    plugin,
                    "_ensure_managed_tools",
                    return_value=(first_setup[0], first_setup[1]),
                ) as setup:
                    with contextlib.redirect_stdout(setup_output):
                        plugin.setup_tools()
        setup_answer = json.loads(setup_output.getvalue())
        if (
            setup_answer.get("ok") is not True
            or setup_answer.get("ytDlpVersion") != "2026.12.12"
            or setup_answer.get("jsRuntimeVersion") != "2.9.10"
            or setup.call_args.kwargs.get("setup_budget") != 270
        ):
            raise AssertionError("setup action did not return managed tool versions")

        action_output = io.StringIO()
        with mock.patch.object(plugin.sys, "stdin", io.StringIO('{"action":"setup"}')):
            with mock.patch.object(
                plugin,
                "setup_tools",
                side_effect=lambda: (plugin.emit({"ok": True}) or 0),
            ) as setup_action:
                with contextlib.redirect_stdout(action_output):
                    plugin.main()
        if (
            setup_action.call_count != 1
            or json.loads(action_output.getvalue()) != {"ok": True}
        ):
            raise AssertionError("stdin setup action was not dispatched")

        error_output = io.StringIO()
        with mock.patch.dict(os.environ, {}, clear=True):
            with mock.patch.object(plugin, "find_js_runtime", return_value=None):
                with mock.patch.object(plugin, "_ensure_managed_tools", return_value=(None, None)):
                    with mock.patch.object(plugin, "find_ytdlp", return_value=None):
                        with contextlib.redirect_stdout(error_output):
                            plugin.setup_tools()
        if json.loads(error_output.getvalue()).get("message") != MISSING_MESSAGE:
            raise AssertionError("setup failure did not return the plain setup message")

        release_response = b"official checksum contents"
        class BytesResponse:
            def __init__(self, payload):
                self.payload = payload
            def __enter__(self):
                return self
            def __exit__(self, *_args):
                pass
            def read(self):
                return self.payload

        urls = []
        def fake_release_open(request, timeout):
            urls.append(request.full_url)
            if request.full_url.endswith("public.key"):
                return BytesResponse(b"official signing key")
            if request.full_url.endswith(".sig"):
                return BytesResponse(b"signature")
            return BytesResponse(release_response)

        with mock.patch.object(auto_release.shutil, "which", return_value="/usr/bin/gpg"):
            with mock.patch.object(auto_release.urllib.request, "urlopen", side_effect=fake_release_open):
                with mock.patch.object(auto_release.subprocess, "run") as gpg:
                    verified = auto_release.verify_ytdlp_checksums("2026.12.12")
        if (
            verified != release_response.decode()
            or not urls[0].endswith("/SHA2-256SUMS")
            or not urls[1].endswith("/SHA2-256SUMS.sig")
            or not urls[2].endswith("/public.key")
            or len(gpg.call_args_list) != 2
            or gpg.call_args_list[1].args[0][-3] != "--verify"
        ):
            raise AssertionError("CI checksum signature verification was not performed")
        with mock.patch.object(auto_release.shutil, "which", return_value="/usr/bin/gpg"):
            with mock.patch.object(auto_release.urllib.request, "urlopen", side_effect=fake_release_open):
                with mock.patch.object(
                    auto_release.subprocess,
                    "run",
                    side_effect=[mock.Mock(), subprocess.CalledProcessError(1, "gpg")],
                ):
                    try:
                        auto_release.verify_ytdlp_checksums("2026.12.12")
                    except subprocess.CalledProcessError:
                        pass
                    else:
                        raise AssertionError("invalid yt-dlp checksum signature was accepted")

        fixture = os.path.join(tmp, "fixture-yt-dlp")
        with open(fixture, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\n")
        os.chmod(fixture, os.stat(fixture).st_mode | stat.S_IEXEC)
        managed_path = os.path.join(tmp, "managed-yt-dlp")
        user_path = os.path.join(tmp, "user-yt-dlp")
        for path in (managed_path, user_path):
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("#!/bin/sh\n")
            os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)

        calls = []

        def fake_subprocess(command, **_kwargs):
            calls.append(command)
            return mock.Mock(
                returncode=0, stdout=json.dumps(FIXTURE_INFO), stderr=""
            )

        with mock.patch.dict(os.environ, {"LANGPLAYER_YTDLP_PATH": fixture}):
            if plugin.find_ytdlp() != fixture:
                raise AssertionError("yt-dlp override was not authoritative")
        with mock.patch.dict(
            os.environ,
            {"LANGPLAYER_YTDLP_PATH": fixture, "LANGPLAYER_JS_RUNTIME_PATH": ""},
            clear=True,
        ):
            with mock.patch.object(plugin, "_ensure_managed_tools", return_value=(None, user_path)) as setup:
                with mock.patch.object(plugin, "find_ytdlp", return_value=fixture):
                    with mock.patch.object(plugin, "find_js_runtime", return_value=None):
                        with mock.patch.object(plugin.subprocess, "run", side_effect=fake_subprocess):
                            with mock.patch.object(plugin, "_probe_streams", return_value=False):
                                with contextlib.redirect_stdout(io.StringIO()):
                                    plugin.resolve(DEFAULT_TEST_URL, 0)
            if (
                calls[-1][0] != fixture
                or setup.call_args.args != (True,)
                or setup.call_args.kwargs.get("manage_ytdlp") is not False
            ):
                raise AssertionError("yt-dlp override prevented managed JavaScript runtime setup")
        with mock.patch.dict(os.environ, {}, clear=True):
            with mock.patch.object(plugin, "_ensure_managed_tools", return_value=(managed_path, None)) as setup:
                with mock.patch.object(plugin, "find_ytdlp", return_value=user_path):
                    with mock.patch.object(plugin, "find_js_runtime", return_value=("node", fixture)):
                        with mock.patch.object(plugin.subprocess, "run", side_effect=fake_subprocess):
                            with mock.patch.object(plugin, "_probe_streams", return_value=False):
                                with contextlib.redirect_stdout(io.StringIO()):
                                    plugin.resolve(DEFAULT_TEST_URL, 0)
            if calls[-1][0] != managed_path or setup.call_args.args != (False,):
                raise AssertionError("managed precedence or user-runtime precedence failed")

            calls.clear()
            with mock.patch.object(plugin, "_ensure_managed_tools", return_value=(None, None)):
                with mock.patch.object(plugin, "find_ytdlp", return_value=user_path):
                    with mock.patch.object(plugin, "find_js_runtime", return_value=None):
                        with mock.patch.object(plugin.subprocess, "run", side_effect=fake_subprocess):
                            with mock.patch.object(plugin, "_probe_streams", return_value=False):
                                with contextlib.redirect_stdout(io.StringIO()):
                                    plugin.resolve(DEFAULT_TEST_URL, 0)
            if calls[-1][0] != user_path:
                raise AssertionError("installed yt-dlp fallback was not used")

        print("fixture: managed tool checks OK")


def test_live(url, managed=False):
    started = time.perf_counter()
    if managed:
        with tempfile.TemporaryDirectory() as tmp:
            env = {
                "LANGPLAYER_YT_PLUGIN_DATA": os.path.join(tmp, "plugin-data"),
                "HOME": tmp,
                "USERPROFILE": tmp,
                "LOCALAPPDATA": os.path.join(tmp, "local-app-data"),
                "PATH": os.path.join(tmp, "empty-path"),
                "LANGPLAYER_PLUGIN_NO_PROBE": "1",
                "LANGPLAYER_YTDLP_PATH": "",
                "LANGPLAYER_JS_RUNTIME_PATH": "",
            }
            os.makedirs(env["PATH"])
            os.makedirs(env["LOCALAPPDATA"])
            data_dir = env["LANGPLAYER_YT_PLUGIN_DATA"]

            def resolve_managed():
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    plugin.resolve(url, 0)
                return json.loads(output.getvalue())

            commands = []
            real_run = subprocess.run

            def capture_command(command, *args, **kwargs):
                commands.append(command)
                return real_run(command, *args, **kwargs)

            first_started = time.perf_counter()
            with mock.patch.dict(os.environ, env):
                with mock.patch.object(plugin, "find_js_runtime", return_value=None):
                    with mock.patch.object(plugin.subprocess, "run", side_effect=capture_command):
                        answer = resolve_managed()
                        elapsed = time.perf_counter() - first_started
            tools = [
                os.path.join(data_dir, name)
                for name in ("yt-dlp", "yt-dlp.exe")
                if os.path.isfile(os.path.join(data_dir, name))
            ]
            if not tools:
                raise AssertionError("managed yt-dlp was not installed")
            tool = tools[0]
            version = subprocess.check_output([tool, "--version"], text=True).strip()
            if not commands or commands[0][0] != tool:
                raise AssertionError("live resolve did not use the managed yt-dlp path")
            _, deno_asset = plugin.detected_platform_assets()
            deno_path = os.path.join(
                tmp, "shared-runtimes", "deno",
                plugin._read_pins()["deno"]["version"],
                "deno.exe" if deno_asset and deno_asset.endswith("windows-msvc.zip") else "deno",
            )
            if os.path.exists(os.path.join(data_dir, "deno")) or os.path.exists(
                os.path.join(data_dir, "deno.exe")
            ):
                raise AssertionError("managed Deno left a private duplicate")
            if deno_asset and not os.path.isfile(deno_path):
                raise AssertionError("managed Deno was not installed without a user runtime")
            if deno_asset:
                if "--js-runtimes" not in commands[0] or ("deno:" + deno_path) not in commands[0]:
                    raise AssertionError("live resolve did not use the managed Deno runtime")
                deno_version = subprocess.check_output(
                    [deno_path, "--version"], text=True
                ).splitlines()[0]
                print("live: managed_runtime_path=%s version=%s" % (deno_path, deno_version))
            cached_mtimes = {
                path: os.stat(path).st_mtime_ns
                for path in (
                    os.path.join(data_dir, "yt-dlp"),
                    os.path.join(data_dir, "yt-dlp.exe"),
                    deno_path,
                )
                if os.path.isfile(path)
            }
            second_started = time.perf_counter()
            with mock.patch.dict(os.environ, env):
                with mock.patch.object(plugin, "find_js_runtime", return_value=None):
                    with mock.patch.object(plugin.subprocess, "run", side_effect=capture_command):
                        second = resolve_managed()
                        second_elapsed = time.perf_counter() - second_started
            if any(os.stat(path).st_mtime_ns != mtime for path, mtime in cached_mtimes.items()):
                raise AssertionError("cached resolve re-downloaded a managed tool")
            print("live: managed_path=%s version=%s" % (tool, version))
            print("live: first_resolve_seconds=%.2f" % elapsed)
            print("live: cached_resolve_seconds=%.2f" % second_elapsed)
            check_contract(answer)
            check_contract(second)
    else:
        answer = run_plugin(url)
        elapsed = time.perf_counter() - started
    title, qualities, streams = check_contract(answer)
    print("live: title=%r" % title)
    print("live: qualities=%s" % [q["label"] for q in qualities])
    print("live: streams=%s" % [(s["kind"], s.get("height")) for s in streams])
    audios = [s for s in streams if s["kind"] == "audio"]
    if managed and (not audios or not audios[0].get("original")):
        raise AssertionError("managed live video did not return original audio first")
    print("live: audio_languages=%s" % [s.get("language") for s in audios])
    print("live: subtitles=%d" % len(answer["subtitles"]))
    print("live: resolve_seconds=%.2f (selected stream URLs range-probed)" % elapsed)
    print("LIVE TEST PASSED")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", action="store_true", help="offline contract test")
    parser.add_argument("--live", action="store_true", help="test with real yt-dlp")
    parser.add_argument("--managed", action="store_true", help="test managed download and cache")
    parser.add_argument("url", nargs="?", default=DEFAULT_TEST_URL)
    args = parser.parse_args()
    if args.fixture == args.live:
        parser.error("pass exactly one of --fixture or --live")
    try:
        if args.fixture:
            test_fixture()
        else:
            test_live(args.url, args.managed)
    except (AssertionError, subprocess.TimeoutExpired) as exc:
        print("TEST FAILED: %s" % exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
