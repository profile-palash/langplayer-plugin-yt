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
      public test video (Big Buck Bunny by default). This is what proves a
      new yt-dlp release still works with the plugin. It can fail for
      network reasons (bot checks, rate limits) that say nothing about the
      plugin, which is why CI falls back to --fixture.

Exit code 0 means the contract held; anything else prints why and exits 1.
"""

import argparse
import json
import os
import stat
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.join(ROOT, "main.py")
DEFAULT_TEST_URL = "https://www.youtube.com/watch?v=aqz-KE-bpKQ"
MISSING_MESSAGE = "Please install yt-dlp on your computer to open this link."

# A trimmed-down yt-dlp -J answer: two video heights (one combined
# audio+video, one video-only), one audio-only format, subtitles.
FIXTURE_INFO = {
    "title": "Fixture Video Title",
    "duration": 596,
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
            "format_id": "140",
            "url": "https://example.invalid/audio.m4a",
            "protocol": "https",
            "ext": "m4a",
            "vcodec": "none",
            "acodec": "mp4a.40.2",
            "abr": 128,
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
            fh.write("#!/usr/bin/env python3\n")
            fh.write("import json, sys\n")
            fh.write("print(json.dumps(%r))\n" % (FIXTURE_INFO,))
        os.chmod(fake, os.stat(fake).st_mode | stat.S_IEXEC)

        answer = run_plugin(
            DEFAULT_TEST_URL, extra_env={"LANGPLAYER_YTDLP_PATH": fake}
        )
        title, qualities, streams = check_contract(
            answer, expect_title="Fixture Video Title"
        )
        heights = [q["height"] for q in qualities]
        if heights != [1080, 360]:
            raise AssertionError("unexpected quality heights: %r" % heights)
        kinds = [s["kind"] for s in streams]
        if kinds != ["video", "audio"]:
            raise AssertionError("expected video+audio streams, got %r" % kinds)
        if not answer["subtitles"]:
            raise AssertionError("expected subtitles in fixture answer")
        print("fixture: title=%r qualities=%s streams=%s subtitles=%d"
              % (title, heights, kinds, len(answer["subtitles"])))

        # Quality cap is honoured.
        capped = run_plugin(
            DEFAULT_TEST_URL, quality_height=360,
            extra_env={"LANGPLAYER_YTDLP_PATH": fake},
        )
        check_contract(capped)
        if capped["streams"][0]["height"] != 360:
            raise AssertionError("quality cap ignored: %r" % capped["streams"])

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
    answer = run_plugin(url)
    title, qualities, streams = check_contract(answer)
    print("live: title=%r" % title)
    print("live: qualities=%s" % [q["label"] for q in qualities])
    print("live: streams=%s" % [(s["kind"], s.get("height")) for s in streams])
    print("live: subtitles=%d" % len(answer["subtitles"]))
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
