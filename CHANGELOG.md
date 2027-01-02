# Changelog

## 1.0.9 - 2027-01-02

- Deno is now a shared runtime (desktop issue #263): the plugin declares
  `"sharedRuntimes": ["deno"]` and uses one pinned Deno 2.9.10 copy from
  the desktop's shared-runtime directory (`LANGPLAYER_SHARED_RUNTIME_DIR`,
  falling back to `shared-runtimes` next to `plugin-data` on older
  desktops) instead of keeping a private copy. An existing shared copy
  is used with no download; an existing private copy of the pinned
  version is moved into the shared directory; otherwise the official
  pinned zip is downloaded and SHA-256 verified as before. The private
  duplicate is deleted once the shared copy is ready.
- The weekly inline update check now covers yt-dlp only. Deno no longer
  auto-updates; its pin only changes with a plugin release, so all
  add-ons keep sharing the one copy.

## 1.0.8 - 2027-01-01

- Manifest-only update for LangPlayer's pluggable add-on core: this
  add-on now declares its category, capabilities, languages/hosts,
  sign-in needs, setup and settings schema version 2 in `plugin.json`.
  No behaviour change; it still works with LangPlayer 0.1.16.

## 1.0.7

- The release zip now includes the plugin licence (LICENSE) and
  third-party notices for the tools downloaded on first use. No
  behaviour change.

## 1.0.6

- Auto-generated subtitle downloads give up sooner with a clear
  answer instead of trying a client combination that never carries
  auto-generated captions: only clients that actually have them are
  tried, within a shorter total wait.
- Dead auto-translated subtitle entries are hidden: YouTube lists
  about 159 on-demand translated languages (Bangla, Hindi and many
  more), but refuses most of those downloads outside its own player
  and does not offer them in its top-level caption list, so they no
  longer appear as menu choices that never load. Manual subtitles,
  original auto-generated captions, and translated languages
  YouTube serves directly through its caption playlist (such as
  Spanish and Arabic) stay and load directly.

## 1.0.5

- Auto-generated subtitles load again: tracks titled
  "Auto-generated" are now downloaded by the plugin itself, like
  manual tracks, instead of LangPlayer fetching their caption
  segments directly (which can return an empty body on some
  networks). The plugin also asks the player clients that actually
  carry auto-generated captions first, and accepts both language
  spellings (for example en and en-orig). No LangPlayer update is
  needed; this works with the current app.

## 1.0.4

- Manual (uploaded) subtitles such as English and Arabic load again:
  tracks that need browser impersonation are flagged for LangPlayer,
  and the new `subtitle` action downloads the chosen track through
  yt-dlp itself instead of LangPlayer fetching a timedtext URL that
  can return an empty body. Auto-generated tracks can be downloaded
  the same way as a fallback.

## 1.0.3

- Download and verify yt-dlp and, when needed, Deno on first use; store tools
  outside the plugin directory and check for verified updates weekly.
- Fall back to an installed yt-dlp if managed setup is unavailable.

## 1.0.2

- Speed up YouTube resolution by skipping DASH and translated-subtitle
  extraction, lowering the automatic quality cap to 720p, and using shorter
  timeouts.
- Detect installed JavaScript runtimes and retry with alternate YouTube
  player clients when extraction or stream checks fail.
- Preserve original-first audio-language selection and surface plain
  troubleshooting hints for common YouTube extraction failures.

## 1.0.1

- Retry transient yt-dlp failures and return all available audio languages,
  with the original track first.
- Add subtitle discovery and update plugin packaging and release metadata.
