# LangPlayer YouTube Plugin

Open YouTube links in [LangPlayer](https://langplayer.palashh.com.bd/) —
watch with subtitles, look up words, and learn from the video like any
other file in the app.

This plugin handles `youtube.com`, `youtu.be`, and
`youtube-nocookie.com` links. On first use it downloads the appropriate
yt-dlp build from the official yt-dlp GitHub release. When no supported
JavaScript runtime is available, it also uses Deno for YouTube
signature challenges. Deno is a shared runtime: one pinned copy
(currently 2.9.10) is shared with other add-ons that need it, so it is
downloaded only once. Downloads run in parallel, are SHA-256 verified
before execution, and are not bundled in the LangPlayer desktop app.

The first setup downloads about 25–40 MB for yt-dlp and, when needed
and not already present as the shared copy, about 42 MB more for Deno.
Setup is cached between uses. If managed yt-dlp setup fails, the plugin
falls back to an installed yt-dlp copy.

## Managed tools

During a resolve, the plugin checks for a verified yt-dlp update inline
about once a week, with a short time budget and no background process.
Failed checks are retried the next day; incomplete downloads can resume
on retry, and the current executable is kept if an update cannot finish.
Deno does not auto-update: it stays on the pinned version in
`tools.json`, and the pin only changes with a plugin release, so every
add-on keeps using the one shared copy. Downloads come only from the
official `github.com/yt-dlp/yt-dlp` and `github.com/denoland/deno`
HTTPS releases. yt-dlp updates are checked against both GitHub release
metadata and the official release checksum file; Deno is checked
against the pinned per-asset SHA-256 in `tools.json`.

yt-dlp is stored in the user's app data at `plugin-data/<plugin id>`,
next to (not inside) the replaceable plugin folder. Set
`LANGPLAYER_YT_PLUGIN_DATA` to choose another data directory. Removing
that directory removes the managed yt-dlp; the plugin downloads it again
the next time it is used.

Shared Deno lives at `deno/2.9.10/deno` (`deno.exe` on Windows) inside
the shared-runtime directory the desktop provides through
`LANGPLAYER_SHARED_RUNTIME_DIR`. With an older desktop that does not set
it, the plugin falls back to `shared-runtimes` next to `plugin-data`
(`../../shared-runtimes` from the plugin folder); when
`LANGPLAYER_YT_PLUGIN_DATA` is set, the shared directory is its sibling
`shared-runtimes`, which keeps tests isolated. If the shared copy
already exists it is used with no download. Otherwise an existing
private Deno of exactly the pinned version is moved into the shared
directory, or the official pinned zip is downloaded, SHA-256 verified
and extracted there. The old private duplicate in the plugin-data
directory is deleted once the shared copy is ready. `plugin.json`
declares this with `"sharedRuntimes": ["deno"]`.

An installed `deno`, `node`, `quickjs`, or `bun` is preferred to managed
Deno. `LANGPLAYER_YTDLP_PATH` selects a specific yt-dlp copy and takes
precedence over managed setup. To select a JavaScript runtime explicitly,
set `LANGPLAYER_JS_RUNTIME_PATH` to `name:/full/path/to/runtime`, for
example `node:/usr/local/bin/node`.

## Troubleshooting playback

- **Playback is slow to start:** the plugin skips DASH metadata and
  auto-translated subtitles, and starts with a 720p auto-quality cap;
  higher qualities remain available in the quality menu.
- **Playback fails, stalls, or reports missing formats:** retry later.
  The plugin tries alternate YouTube player clients when one has no
  playable streams.
- **403 errors or unavailable formats:** YouTube may require a PO token
  for that client or video. The plugin does not provide or download tokens.
- **Rate limits or bot checks:** wait and retry. The plugin does not
  access browser cookies or sign in.

## Install the plugin

Download `langplayer-ytdlp-plugin.zip` from the
[latest release](https://github.com/profile-palash/langplayer-plugin-yt/releases/latest)
and install it from LangPlayer's plugin settings. The zip contains the
manifest, plugin code, tool version/checksum pins, this README, the
plugin licence and third-party notices;
platform executables are downloaded only when needed.

The desktop currently extracts plugin packages but does not execute an
install hook. To prepare tools immediately after installing or updating
this source plugin, the desktop should run its `main.py` entry with
`{"action":"setup"}` on stdin after a successful package install/update,
using a setup timeout of up to five minutes and an indeterminate progress
status such as **“Setting up YouTube…”**. Setup failure should be
non-fatal; first playback retries setup and reports a plain connection
error if it cannot complete. This requires a desktop-side change and is
not implemented in this plugin repository.

## Plugin updates

LangPlayer checks
[`latest.json`](https://raw.githubusercontent.com/profile-palash/langplayer-plugin-yt/main/latest.json)
in this repository for a newer plugin version. That file lists the
version, release download link, and SHA-256 checksum of the zip. You can
also update manually by downloading the newest release zip and installing
it the same way as above.

## Security

- **Official sources and verification.** The plugin fetches only yt-dlp
  and Deno release assets from their official GitHub repositories over
  HTTPS. It verifies pinned SHA-256 hashes before making downloaded files
  executable; yt-dlp updates must match both the GitHub API digest and
  release checksum file. Deno never auto-updates and its archive is
  verified against the pinned SHA-256 before extracting only the
  expected runtime member. No other remote code is fetched.
- **Signature-checked pins.** Release automation verifies yt-dlp's
  `SHA2-256SUMS.sig` with the official repository `public.key` before
  refreshing asset pins. The plugin's Python standard library does not
  perform GPG verification; in-plugin updates rely on HTTPS, GitHub's
  release API digest, and a cross-check against the upstream checksum
  file.
- **Separate per-user storage.** Managed tools live outside the plugin
  folder in app data (yt-dlp privately, Deno in the shared-runtime
  directory), so plugin replacement does not erase them and the
  binaries are not packaged with LangPlayer.
- **Platform notices.** Downloaded macOS files are not given a quarantine
  flag by this plugin (expected behavior, not independently verified).
  Windows executables are unsigned and may display a SmartScreen warning.
- **Small, readable code.** Plugin logic is in [`main.py`](main.py), with
  version and checksum pins in [`tools.json`](tools.json); there are no
  Python dependencies beyond the standard library.
- **No account, no cookies.** The plugin passes the link to the resolver
  and returns title, stream links, and subtitle links. It does not sign in
  to YouTube, read browser cookies, or send data elsewhere.
- **Verified plugin updates.** Release zips are checksummed in
  `latest.json`, and the deterministic release build ensures the
  repository checksum matches the uploaded file.

## Author

Made by Palash, the author of LangPlayer.

## For maintainers: making a release

1. Bump `version` in `plugin.json`.
2. Run `python3 make_release.py`. This builds the plugin zip and rewrites
   `latest.json`.
3. Commit `plugin.json` and `latest.json` (the zip itself is not
   committed), then tag and push. The release workflow rebuilds and
   uploads the zip; its SHA-256 matches `latest.json`.

## License

The plugin is MIT licensed; see [LICENSE](LICENSE), included in
the release zip together with [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md). yt-dlp is Unlicense
licensed, and its executable release also contains ISC-licensed code and
PyInstaller-bundled components covered by notices in yt-dlp's
`THIRD_PARTY_LICENSES.txt`. Deno is MIT licensed. The plugin is separate
from the LangPlayer app.

## Add-on contract

`plugin.json` declares this add-on's category, capabilities,
languages/hosts, sign-in needs, setup, settings schema version 2 and
`sharedRuntimes: ["deno"]` for LangPlayer's pluggable add-on core. The
older fields stay, so LangPlayer 0.1.16 keeps working with it (the
shared Deno then uses the `shared-runtimes` fallback path above).
