# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

OpEd finds the repeated opening/ending (OP/ED) in every episode of a season by audio matching, lets the user review each cut, and writes trimmed copies. Originals are never modified. The design is in `docs/superpowers/specs/2026-11-12-oped-design.md` and the task-by-task plan in `docs/superpowers/plans/2026-11-12-oped.md`. The plan's "Global Constraints" and "Review Focus" sections are binding. All plan tasks are implemented; the GUI entry point is `oped = "oped.gui.app:main"`. Real media, on-screen GUI behaviour and Linux/macOS are still unverified.

## Commands

Python project managed with `uv`. ffmpeg and ffprobe must be on PATH; the tests generate their own synthetic media, and the `tools` fixture skips media tests when ffmpeg is missing. A skipped run does not verify anything, so make sure ffmpeg is found.

```
uv run pytest                                  # whole suite
uv run pytest tests/test_cutter.py -v          # one file
uv run pytest tests/test_cutter.py::test_short_interval_inside_one_gop   # one test
uv run oped                                    # launch the GUI
```

The full suite takes about 4.5 minutes; `tests/test_matching.py` alone is about 2 minutes (fixture feature building), so run focused files while iterating.

Real-episode tests (`tests/test_samples.py`, marker `samples`) are left out of the default run by `addopts`; run them with `uv run pytest -m samples`. Each subfolder of the git-ignored `samples/` (or `$OPED_SAMPLES`) is one season: videos plus `expected_cuts.txt` (`<stem>  - OP: h:mm:ss-h:mm:ss, ED: h:mm:ss-h:mm:ss`). The season's second episode is the reference. Fingerprints are cached in `.pytest_cache/d/oped-fingerprints`. Never commit anything under `samples/`.

On Windows a winget install of ffmpeg only reaches new shells. In an already-open shell, prepend the winget `...\Gyan.FFmpeg_...\ffmpeg-*-full_build\bin` directory to PATH.

There is no linter configured. `pythonpath = ["tests"]` lets tests do `from fixtures import ...`.

Settings isolation: the app reads and writes settings only through `main_window._settings()` (IniFormat, UserScope), and the autouse `_isolated_qsettings` fixture redirects that path to a temp dir. Never use `QSettings("oped", "oped")` in code or tests: it is NativeFormat (the real HKCU registry on Windows) and `setPath` does not redirect it.

## Architecture

A GUI-free core package `oped.*` with a PySide6 GUI (`oped.gui.*`) on top. Core modules and how they connect:

- `media.py` is the only place that shells out. `run()` takes argument lists (no shell) and raises `FfmpegError`, and with `progress=` follows ffmpeg's position and kills it if the callback raises; `find_tools()` raises `ToolsMissing` with a per-OS install hint; `probe()` and `keyframes()` return `MediaInfo`/keyframe times.
- `discovery.py` turns a folder into a `Season`: top-level videos in natural order, sidecar subtitles matched by exact stem or `stem + "."` prefix, each sidecar given to exactly one video (`Subs/<stem>/` folder, then exact stem, then longest prefix stem, so `E1.ass` never attaches to `E10.mkv` and `01.5.ass` never to `01.mkv`), font dirs, and warnings.
- `project.py` holds `Reference`/`Cut`/`EpisodeState`/`Project` and JSON persistence. `save_project` tries `oped-project.json` in the season folder (atomic `.tmp` + replace, no probe files) and falls back to the platformdirs data dir on error; `load_project` reads whichever of the two exists and is newer, and raises `OSError` for an unreadable file (the GUI then attaches no project rather than treating it as corrupt). Every cut starts `proposed`, and only `approved` cuts are ever exported (`approved_intervals`). `Cut.edited` marks a user time edit; `Cut.revert` holds the times (and `edited`) from before unsaved time changes, for Reset. Call `CutPanel._remember` before changing a cut's times and `_edited` after.
- `timeline.py` has the cut math shared by video, audio, subtitles and chapters: `merge_cuts`, `keep_intervals`, `complement`, and `TimeMap` (source time to output time).
- `cutter.py` (smart/reencode/keyframe cut, `snap_to_frames`, `keyframe_intervals`), `subs.py` (subtitle/chapter retiming), `export.py` (per-episode pipeline and final mux; `export_clip` writes one OP/ED on its own through the same `_trim`), `progress.py` (overall fraction and time left; `export.work_estimate` gives the weights), `fingerprint.py` + `matching.py` (audio features and reference search), `gaps.py` (`fill_gap`: extends a cut to the edge of the blank picture next to it, else over the silence; used by `scan(fill=...)` on what it proposes and by the cut panel's Extend to black), `scan.py` (references to proposed cuts; keeps approved, rejected, hand-added and edited cuts; leaves cuts sorted). When no single alignment matches, `matching.find_variant` chains 6 s pieces of the reference inside the kind's region to find a re-edited version; such a cut is capped at weak and flagged `<label> match weak (different version)`. Every match then grows (`matching.grow`, up to `GROW_MAX` 60 s per edge) while the episode carries near-identical audio (smoothed >= 0.9) to the reference episode at the same alignment; the bar is deliberately above detection's 0.6 so a similar teaser cue next to an OP is not swallowed. An ED match ending within `scan.ED_TAIL` (120 s) of the file's end runs to the end, using the probed duration from `SeasonFeatures.duration`. "+ Add cut" asks OP/ED/plain (`cut_panel.ask_new_cut`, patch it in tests or the dialog blocks); OP/ED makes the new cut a confirmed reference.
- Open files: `MainWindow.season` then holds only the chosen episodes (`_files` has their names) while `_folder_season` and the `Project` still hold the whole folder. Anything that lists, scans, approves or exports must stay within the chosen ones (`_is_open`, `scan(files=...)`); saving writes the whole project, and a reference may be in an episode that is not open.
- GUI: `main_window.py` (folder/project, banner, autosave, toolbar actions, the patchable module-level dialogs), `cut_panel.py` (cut rows, edge edits, rows rebuilt only at the end of a drag, Mark as reference, deleting a reference via its own cut), `player.py` (Qt Multimedia with an ffmpeg preview-clip fallback; it owns the playhead (`position_changed`, thinned-out `seek`) and the file's Play/Stop button, because the cut panel is disabled while busy, and the modal candidates dialog has its own), `timeline_bar.py` (the time bar: painting, and mouse drags it only reports; the cut panel changes the cuts; it shows a part of the episode, `view()`, so convert with `_x`/`_time_at`, never `width / duration`, and the view must not move during a drag), `thumb_loader.py` + core `thumbs.py` (its frames, one cancellable worker per selected episode, plus one for the exact frames a zoomed-in view asks for through `frames_wanted`; failures silent), `section.py` (title bars), `episode_list.py` (names, and `StatusList` with the status comments), `workers.py` (`Worker` on the global thread pool, cooperative cancel at progress reports).
- Threading: a worker never sees the live `Project`. Scan and export run on a `copy.deepcopy` taken on the GUI thread, and scan results (cuts, flags, scanned) are copied back on the GUI thread. While a worker runs the window is busy (`_busy`): Open folder/Open files/Clear/Scan/Approve/Export and the cut panel are disabled and editing shortcuts are ignored, so the copy-back cannot lose edits.

Cross-module invariants that are easy to break:

- **Smart cut**: each cut point is re-encoded only up to the next keyframe, and everything else is stream-copied. Video and audio are cut separately and then muxed with the source's tracks, subtitles, attachments, chapters and metadata. Smart-cut failure must surface as an explicit user choice (`reencode` or `keyframe`), never a silent fallback.
- **TimeMap from the snapped keep**: the cut video keeps the frame-snapped intervals (`snap_to_frames`), or the keyframe intervals (`keyframe_intervals`) in keyframe mode, not the raw `keep_intervals` (which also drops slivers under 0.05 s). The `TimeMap` for subtitles and chapters must be built from the complement of that snapped keep (`export._final_keep` / `_time_map`). Otherwise subtitle and chapter times drift from the video.
- Text subtitles are clipped at cut edges, image subtitles (PGS/VobSub) are kept or dropped whole (packets without a duration snap to the cut edge), and chapters starting inside a cut are dropped.
- Output goes to the sibling folder `<Season> (trimmed)/` with the same file names (a drive root has none: `OutputFolderError`). Files are written to `.part` and renamed, video first and then sidecars, and a half-written file never keeps its final name.
- User decisions survive a re-scan, and the deleted reference stays deleted; "Approve all high" also approves manual cuts (`confidence is None`) by design.
- Paths in tests and code can contain spaces, brackets, apostrophes and Japanese characters (fansub names like `[SubsPlease] Show - 01 (1080p) [A1B2C3D4].mkv`). Never build a shell string, and mind ffmpeg concat-list escaping.
- Tests use synthetic media from `tests/fixtures.py` (`make_color_video`, `frame_color`, `dominant_freq`). Copyrighted episodes never go in the repo or CI.

## Working conventions

The subagent-driven workflow keeps its scratch state (ledger, task briefs, review diffs) in the git-ignored `.superpowers/` directory. Never commit it.
