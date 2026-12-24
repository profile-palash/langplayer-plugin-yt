# Building a LangPlayer source plugin

A source plugin teaches LangPlayer to open links from one website. LangPlayer
core stays stable; when a site changes, only its plugin needs an update —
users install/update the plugin without waiting for a LangPlayer release.

This guide is for plugin authors. It describes contract **apiVersion 1**.

## How it works

1. The user opens a link. If an enabled plugin claims the link's host,
   LangPlayer runs that plugin as a separate process.
2. LangPlayer sends one JSON request on the plugin's **stdin**:

   ```json
   { "action": "resolve", "url": "https://example.com/watch/123", "qualityHeight": 720 }
   ```

   `qualityHeight` is `0` for Auto/best, or a height the user picked
   (e.g. `720`). LangPlayer asks again when the user changes quality, so
   stream URLs may be short-lived.
3. The plugin prints **one JSON object** on **stdout** and exits:

   ```json
   {
     "title": "The video title",
     "durationSeconds": 596,
     "qualities": [
       { "label": "1080p", "height": 1080 },
       { "label": "720p", "height": 720 }
     ],
     "streams": [
       { "kind": "video", "url": "https://cdn.example.com/v720.mp4", "height": 720,
         "headers": { "Referer": "https://example.com/" } },
       { "kind": "audio", "url": "https://cdn.example.com/a.m4a", "language": "en" }
     ],
     "subtitles": [
       { "language": "en", "label": "English", "url": "https://cdn.example.com/en.srt",
         "format": "srt", "auto": false },
       { "language": "es", "label": "Spanish (auto)", "url": "https://cdn.example.com/es.vtt",
         "format": "vtt", "auto": true }
     ]
   }
   ```

   On failure, print an error object instead (still exit normally):

   ```json
   { "error": "message", "message": "This video needs a login." }
   ```

   The `message` is shown to the user as-is: one simple sentence.

## Contract rules

- `title` is required and becomes the player and history name. Never return
  a URL fragment like `watch`.
- `streams[].kind` is `video`, `audio`, or `video+audio`. Return the streams
  for the requested quality: one video (or combined) stream, plus a separate
  audio stream if the video stream has no sound. URLs must be plain
  http(s) URLs a media player can open. Put any required request headers in
  `headers` (e.g. `Referer`, `User-Agent`).
- `qualities` lists every height the video offers, best first. LangPlayer
  shows Auto plus these in the quality menu. Omit it (or return one entry)
  when there is only one quality.
- `subtitles[].format` is `srt`, `vtt`, or `ass`. `language` is a language
  code (`en`, `es`, `pt-BR`…). Set `auto: true` for auto-generated captions.
  LangPlayer prefers an uploaded subtitle in the user's learning language,
  then auto-generated, then others — return everything you found and let
  LangPlayer choose. Do not download subtitle files yourself; return URLs.
- Answer within **60 seconds** and keep stdout under **8 MB**. Print nothing
  else to stdout (logs go to stderr).
- Your plugin only ever receives the link the user opened. It never receives
  the user's library, saved words, or account data.

## Package layout

```
my-plugin/
  plugin.json   manifest (required)
  main.py       entry file (name/type from the manifest)
  README.md     optional, for your repo/users
```

`plugin.json`:

```json
{
  "id": "org.example.mysite",
  "name": "MySite",
  "version": "1.0.0",
  "apiVersion": 1,
  "author": "Your name",
  "homepage": "https://example.com/my-plugin",
  "hosts": ["mysite.example", "*.mysite.example"],
  "entry": { "type": "python", "file": "main.py" },
  "permissions": ["network"],
  "updateUrl": "https://example.com/my-plugin/latest.json"
}
```

- `id`: stable, unique, reverse-domain style. Changing it makes a new plugin.
- `name`: shown in Settings and as the history source label. Keep it short.
- `version`: your own semantic version. Bump it for every release.
- `apiVersion`: the contract version. LangPlayer refuses plugins built for a
  different API version.
- `hosts`: exact hosts, or `*.example.com` for subdomains (not the bare
  domain — list both if you want both).
- `entry.type`: `python` (system Python 3), `node` (system Node), or
  `executable` (a program file in the package, run directly). LangPlayer
  bundles no interpreter; if it is missing, the user gets a simple message.
- `permissions`: declare what you use — `network`, `run-external-tool`
  (you run another program the user installed), `cookies` (you ask the user
  for their cookies). These are shown to the user before installing.
- `updateUrl`: optional; enables the Update button (see Publishing).

## Example plugin (Python)

```python
#!/usr/bin/env python3
import json, sys, urllib.request

def main():
    request = json.load(sys.stdin)
    url = request["url"]
    height = request.get("qualityHeight", 0)
    # ... fetch the page / call the site's API, find streams + subtitles ...
    print(json.dumps({
        "title": "…",
        "qualities": [{"label": "720p", "height": 720}],
        "streams": [{"kind": "video+audio", "url": "https://…/video.mp4", "height": 720}],
        "subtitles": [{"language": "en", "label": "English",
                       "url": "https://…/en.srt", "format": "srt", "auto": False}],
    }))

if __name__ == "__main__":
    main()
```

Handle errors by printing `{"error": "message", "message": "…"}` — never a
traceback on stdout.

## Testing your plugin

1. Test the contract directly:

   ```sh
   echo '{"action":"resolve","url":"https://mysite.example/watch/123","qualityHeight":720}' \
     | python3 main.py
   ```

   Check the title, streams, qualities and subtitles, and the error case
   (bad link, missing tool, login wall).
2. Package it (below), install it in LangPlayer via
   **Settings → Plugins → Install plugin from file…**, open a link from your
   site, and check playback, quality switching, subtitles, and the history
   entry (title + your plugin name as the source label).
3. Test with the tool/interpreter missing, if you depend on one: the user
   should see one clear sentence, not a crash.

## Packaging

Zip the package files at the zip root (or inside one top folder):

```sh
zip -r my-plugin.zip plugin.json main.py README.md
```

Users install the `.zip` (or rename it `.lpplugin`) from
Settings → Plugins. LangPlayer shows a trust warning before installing.

## Publishing and updates

Host the zip anywhere (e.g. a GitHub release asset) and publish a small
`latest.json` at your `updateUrl`:

```json
{
  "version": "1.1.0",
  "downloadUrl": "https://example.com/releases/my-plugin-1.1.0.zip",
  "sha256": "<hex sha256 of the zip>"
}
```

When the user presses **Update**, LangPlayer fetches `latest.json`, compares
versions, downloads the zip, verifies its SHA-256 against `sha256`, and
installs it. Updates are never silent or automatic. Keep `latest.json` and
the zip in sync: bump `version` in both `plugin.json` and `latest.json`, and
recompute the hash for every release.

## Security rules

Plugins run as the user, like any program they install. LangPlayer warns
users to only install plugins from people they trust. As an author:

- **Never bundle or download other programs** (tools, binaries) inside your
  plugin or at runtime. If you need an external tool, use the copy the user
  installed themselves and declare `run-external-tool`. If it is missing,
  return a simple install message.
- **No silent anything**: no background daemons, no auto-updating yourself,
  no phoning home except the requests needed to resolve the user's link.
- **Cookies/login**: only with the `cookies` permission declared, and only
  cookies the user gives you themselves. Never read browser cookie stores.
- **Least data**: you receive one link. Do not collect or send user data.
- LangPlayer strips secret-looking environment variables before running your
  plugin and runs it in its own folder with a timeout — do not rely on
  environment secrets or on writing outside your plugin folder (use a cache
  folder inside it if you must).
- Respect the site's terms and the law in the user's country. A plugin that
  breaks them can be removed from any curated listing.

## Versioning and compatibility

- `apiVersion` only changes when the contract breaks. Plugins for
  apiVersion 1 keep working across LangPlayer releases that support it.
- Additive contract fields may appear; ignore fields you do not know, and
  LangPlayer ignores extra fields you return.
