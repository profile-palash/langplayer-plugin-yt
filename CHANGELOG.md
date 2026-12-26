# Changelog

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
