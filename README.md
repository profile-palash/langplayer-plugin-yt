# LangPlayer YouTube Plugin

Open YouTube links in [LangPlayer](https://langplayer.palashh.com.bd/) —
watch with subtitles, look up words, and learn from the video like any
other file in the app.

This plugin handles `youtube.com`, `youtu.be`, and
`youtube-nocookie.com` links. It does not contain any video-downloading
code of its own: it asks **yt-dlp**, a tool you install on your own
computer, for the video's stream and subtitle links, and hands those to
LangPlayer to play.

## Before you install: get yt-dlp

The plugin only works if yt-dlp is already installed on your computer.
It will never download or install anything for you.

1. Install yt-dlp by following the
   [official installation instructions](https://github.com/yt-dlp/yt-dlp#installation)
   for Windows, macOS, or Linux.
2. Make sure it runs from a terminal: `yt-dlp --version` should print a
   version number. If yt-dlp is installed somewhere unusual, set the
   `LANGPLAYER_YTDLP_PATH` environment variable to its full path before
   starting LangPlayer.

If yt-dlp is missing, LangPlayer will simply tell you to install it when
you open a YouTube link.

Recent yt-dlp versions also need a JavaScript runtime for some YouTube
signature challenges. The plugin automatically uses an installed `deno`,
`node`, `quickjs`, or `bun` runtime; it never installs one. To select a
runtime installed outside the usual locations, set
`LANGPLAYER_JS_RUNTIME_PATH` to `name:/full/path/to/runtime` before starting
LangPlayer, for example `node:/usr/local/bin/node`.

## Troubleshooting playback

- **Playback is slow to start:** update yt-dlp first. The plugin skips DASH
  metadata and auto-translated subtitles, and starts with a 720p auto-quality
  cap; higher qualities remain available in the quality menu.
- **Playback fails, stalls, or reports missing formats:** update yt-dlp and
  make sure a supported JavaScript runtime is installed. The plugin tries
  alternate YouTube player clients when a client has no playable streams.
- **403 errors or unavailable formats:** YouTube may require a PO token for
  that client or video. Update yt-dlp and any PO-token provider plugin you
  have configured; the plugin does not provide or download tokens.
- **Rate limits or bot checks:** wait and retry, and make sure yt-dlp is
  current. The plugin does not access browser cookies or sign in.

## Install the plugin

Download `langplayer-ytdlp-plugin.zip` from the
[latest release](https://github.com/profile-palash/langplayer-plugin-yt/releases/latest)
and install it from LangPlayer's plugin settings. The zip contains just
three files: `plugin.json` (the manifest), `main.py` (all of the code),
and this README.

## Updates

LangPlayer checks
[`latest.json`](https://raw.githubusercontent.com/profile-palash/langplayer-plugin-yt/main/latest.json)
in this repository for a newer version. That file lists the version, the
release download link, and the SHA-256 checksum of the zip, so the
download can be verified before it is installed. You can also update
manually at any time by downloading the newest release zip and
installing it the same way as above.

## Security

- **Nothing is bundled or downloaded.** The plugin never ships, fetches,
  or installs yt-dlp or any other program. It only runs the copy of
  yt-dlp you installed yourself, found on your `PATH`, in a common
  install location, or at `LANGPLAYER_YTDLP_PATH`.
- **Small, readable code.** Everything the plugin does is in one short
  Python file, [`main.py`](main.py). Read it before installing if you
  like — there are no other files and no dependencies beyond Python's
  standard library.
- **Only YouTube links.** The manifest (`plugin.json`) limits the plugin
  to `youtube.com`, `youtu.be`, and `youtube-nocookie.com` hosts, and it
  declares just two permissions: `network` (yt-dlp talks to YouTube, and
  LangPlayer streams the video and subtitles) and `run-external-tool`
  (running your yt-dlp).
- **No account, no cookies.** The plugin passes the link you opened to
  yt-dlp and returns the title, stream links, and subtitle links. It
  does not sign in to YouTube, read browser cookies, or send your data
  anywhere else.
- **Verified updates.** Release zips are checksummed in `latest.json`
  (SHA-256), and the release build is reproducible: rebuilding the same
  source produces byte-identical zip files, so the checksum in this
  repository matches the file on the release page.

## Author

Made by Palash, the author of LangPlayer.

## For maintainers: making a release

1. Bump `version` in `plugin.json`.
2. Run `python3 make_release.py`. This builds
   `langplayer-ytdlp-plugin.zip` and rewrites `latest.json` with the new
   version, download URL, and SHA-256.
3. Commit `plugin.json` and `latest.json` (the zip itself is not
   committed), then tag and push: `git tag v<version> && git push origin main v<version>`.
4. The release workflow rebuilds the zip from the tagged source and
   uploads it (plus `latest.json`) to the GitHub release. Because the
   build is deterministic, the uploaded zip's SHA-256 matches the
   `latest.json` committed on `main`, which is what LangPlayer checks
   for updates.

## License

MIT — see [LICENSE](LICENSE). The plugin is separate from the LangPlayer
app, so community forks and improvements are welcome under the same terms.
