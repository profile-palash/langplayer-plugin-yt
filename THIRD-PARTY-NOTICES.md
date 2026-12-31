# Third-party notices

This plugin package contains only the plugin's own code (MIT licensed,
see LICENSE) plus its manifest, tool version/checksum pins and
documentation. No third-party executables are bundled in this zip.

On first use, and for weekly verified updates, the plugin downloads
the following tools from their official GitHub releases, verifies
their SHA-256 checksums, and stores them in the user's app data,
outside this plugin folder:

- yt-dlp (github.com/yt-dlp/yt-dlp) — released into the public domain
  under the Unlicense. Its executable release also contains
  ISC-licensed code and PyInstaller-bundled components; the full
  notices ship with that download in its `THIRD_PARTY_LICENSES.txt`
  file and in the yt-dlp repository.
- Deno (github.com/denoland/deno) — MIT licensed, Copyright the Deno
  authors. The full licence text ships with that download and in the
  Deno repository.

Those tools remain under their own licences. Nothing in this
plugin's licence changes or restricts the rights those licences
give you in the downloaded tools.
