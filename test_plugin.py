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
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.join(ROOT, "main.py")
DEFAULT_TEST_URL = "https://www.youtube.com/watch?v=hUYP14z7zOQ"
MISSING_MESSAGE = "Please install yt-dlp on your computer to open this link."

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
            {"ext": "vtt", "url": "https://example.invalid/en.vtt", "name": "English"}
        ]
    },
    "automatic_captions": {
        "en": [
            {"ext": "vtt", "url": "https://example.invalid/en-auto.vtt", "name": "English (auto)"}
        ]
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
        if "hint" not in fallback or "Update yt-dlp" not in fallback["hint"]:
            raise AssertionError("missing user-facing SABR hint: %r" % fallback)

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
            or "PO-token provider plugin" not in token_error.get("message", "")
            or "ERROR:" in token_error.get("message", "")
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
    print("FIXTURE TEST PASSED")


def test_live(url):
    started = time.perf_counter()
    answer = run_plugin(url)
    elapsed = time.perf_counter() - started
    title, qualities, streams = check_contract(answer)
    print("live: title=%r" % title)
    print("live: qualities=%s" % [q["label"] for q in qualities])
    print("live: streams=%s" % [(s["kind"], s.get("height")) for s in streams])
    print("live: subtitles=%d" % len(answer["subtitles"]))
    print("live: resolve_seconds=%.2f (selected stream URLs range-probed)" % elapsed)
    print("LIVE TEST PASSED")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", action="store_true", help="offline contract test")
    parser.add_argument("--live", action="store_true", help="test with real yt-dlp")
    parser.add_argument("url", nargs="?", default=DEFAULT_TEST_URL)
    args = parser.parse_args()
    if args.fixture == args.live:
        parser.error("pass exactly one of --fixture or --live")
    try:
        if args.fixture:
            test_fixture()
        else:
            test_live(args.url)
    except (AssertionError, subprocess.TimeoutExpired) as exc:
        print("TEST FAILED: %s" % exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
