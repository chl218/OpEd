# OpEd

OpEd finds the repeated opening and ending (OP/ED) in every episode of a season by matching audio, lets you review each proposed cut, and writes trimmed copies of the episodes.

Originals are never modified. Output goes to a sibling folder named `<Season folder> (trimmed)/` with the same file names. The only file written into the season folder is `oped-project.json` (your references, cuts and decisions). Each save writes `oped-project.json.tmp` first and renames it onto `oped-project.json`, so that temporary file exists for a moment during a save (it is removed if the save fails). If the season folder is not writable, an existing `oped-project.json` is still read, and saves go to the per-user data directory instead; the banner says where (see "Files OpEd writes").

Status: all features are implemented and the automated tests pass on Windows. Scanning and smart cut have also been run on ten real episodes from two live-action seasons (one H.264, one AV1); every cut passed the checks described under "Export". Real HEVC files and real anime releases have not been tried yet. To try one of your own files, run `uv run python scripts/spike_cut.py <video> <start> <end> --out <scratch dir>` and check the result in a player.

## Install and run from source

1. Install ffmpeg (includes ffprobe) and make sure both are on PATH:
   - Windows: `winget install Gyan.FFmpeg` (open a new shell afterwards)
   - macOS: `brew install ffmpeg`
   - Linux (Debian/Ubuntu): `sudo apt install ffmpeg`
2. Install [uv](https://docs.astral.sh/uv/).
3. Clone and run (Python 3.10 or newer; uv fetches dependencies, including PySide6). On Linux with X11, PySide6 may also need the system package `libxcb-cursor0` (untested here):

```
git clone <repository url>
cd OpEd
uv sync
uv run oped
```

If ffmpeg is not on PATH the app tells you and offers a "Choose ffmpeg..." button. Smart cut uses a `noise` bitstream filter expression (`drop=lt(pts\,startpts)+gte(n\,...)`), which needs a reasonably recent ffmpeg; the latest tests used 9.1. A minimum version has not been determined, so use a recent release.

## Workflow

1. Open > Folder: choose the season folder (episodes at its top level; subfolders are not scanned for episodes). Or Open > Files: choose some of its episodes. Only those are listed, scanned, approved and exported; the folder's other episodes keep their saved cuts, and a reference in one of them is still used.
2. Optional: mark the OP/ED in one episode. Select the episode and add a cut (Ctrl+N). It asks for OP, ED or a plain cut (and a label); an OP or ED becomes the reference for the other episodes straight away. Set its start and end (I/O, or type times). "Mark as reference" turns an existing cut into one.
3. Scan all, or Scan selected for just the highlighted episode: OpEd fingerprints the audio and looks for the reference in every other episode. Each hit becomes a proposed cut. Candidate references found automatically are shown for you to confirm before the scan runs.
   - A bar at the bottom shows the progress and an estimate of the time left. Cancel, next to it, stops the scan: episodes that are already done keep their new cuts, and the others stay as they were. The first scan of an episode is the slow one, because its audio has to be read; after that its fingerprint is kept (see "Files OpEd writes"), so a scan started again after a cancel does not repeat that work.
   - A hit grows past the reference (up to 60 s at each end) while the episode carries the same audio as the reference episode, so marking only part of an OP/ED still finds all of it elsewhere. The reference's own cut stays as you marked it.
   - An ED that ends within 2 minutes of the end of the file runs to the end (what follows is usually black).
   - A re-edited version of the OP/ED (the same music with sections added or removed, often in a pilot) is found piece by piece. It is proposed as weak and flagged "different version", so check it. Music that occurs in only one episode cannot be found; add that cut by hand.
4. Review: step through episodes and cuts, adjust, approve or reject (shortcuts below). "▶ Play" on a cut's row plays the whole cut and turns into "■ Stop" while it plays; Space previews just the cut's edges. The button under the video plays the episode from the marker, and stops it (as does Esc); next to it are the current time and the episode's length.
   - The time bar shows still frames of the episode, loaded in the background, with the cuts over them: amber is proposed, green approved, red rejected. Each frame is the nearest keyframe, so it can be a few seconds off.
   - The lime marker on the time bar shows where playback is and where Play starts. Click the bar to place it, or drag along free space or the time marks. To move it where it crosses a cut, drag the line itself or the small tick at its top: it lights up when the mouse is on it, and then goes before the cut. I/O use it too.
   - Ctrl + mouse wheel zooms the time bar in and out around the pointer. Zoomed in, the wheel alone or the scroll bar moves along, and the exact frames for that part are loaded, with one picture beginning exactly where the selected cut begins. "Zoom to cut" shows the selected cut with some space around it; "Full timeline" shows the whole episode again.
   - Click a cut on the time bar to select it. Drag the selected cut to move it, or one of its ends to adjust that end; the video shows the frame at the edge you drag. The arrow keys fine-tune the end you dragged.
   - Scanning also extends each cut it proposes to where the picture goes black or white before it and comes back after it, or over the silence there if it does neither. Sound that is still fading out over the black goes with the cut. "Extend to black" does the same for the selected cut, also an approved or edited one (a re-scan leaves those alone); Reset undoes it.
   - Changed times count at once: they are what is shown, saved with the project and exported. "Reset" on the row goes back to the times before your changes; "Save" keeps the new times, and Reset then goes back to those.
   - "Approve all high" approves every proposed cut with high confidence and also every manual cut: the reference's own cut and cuts you added by hand (Ctrl+N), even an untouched 60 s placeholder, so check or delete those first.
   - Your decisions survive a re-scan: approved, rejected and hand-added cuts are kept, and so is a proposed cut whose times you changed. Changing the times of a reference's own cut moves the reference too.
   - Deleting a reference's own cut deletes the reference (after a confirmation). Its unreviewed proposals in other episodes are removed; approved, rejected and edited cuts from it stay as hand-added cuts.
5. Export: pick the episodes (Select all / Deselect all help with a long list). Below them, pick the openings and endings to save as their own videos: each one once, from its approved cut, into the `OP and ED` subfolder of the output. To get just one of them, use Deselect all and tick it. Embedded subtitles come along, separate subtitle files do not. The same bar shows the progress. Cancel stops the export: files that are already done are kept, the one being written is discarded, and the summary lists what was not exported. Only approved cuts are applied. Episodes with no approved cut are copied unchanged.
6. Clear folder closes the season. Your cuts, decisions and references stay saved in `oped-project.json`, so opening the folder again brings them back.

### Keyboard shortcuts

These match the bindings in `src/oped/gui/main_window.py`. They are ignored while a text field is being edited. While a scan or export runs, only Space, Esc, Tab, Up, Down, PageUp and PageDown work.

| Key | Action |
| --- | --- |
| Space | Play the current edge preview |
| Esc | Stop playback |
| A | Approve the selected cut |
| X | Reject the selected cut |
| Tab | Switch between the start and end edge |
| Left / Right | Nudge the edge by -0.1 s / +0.1 s |
| Shift+Left / Shift+Right | Nudge by -1 s / +1 s |
| Ctrl+Left / Ctrl+Right | Nudge by one frame back / forward |
| Up / Down | Select previous / next cut |
| PageUp / PageDown | Previous / next episode |
| I / O | Set the selected cut's start / end to the playhead |
| Ctrl+N | Add a new cut |

### Status panel

Below the episode list; click a comment to go to that episode.

- `✓ <kind> approved`: has an approved cut (the reference's kind, for example OP or ED).
- `⚠ <text>`: scan flag, such as `No <label> found` or `<label> match weak`.
- `● <n> cuts to review`: proposed cuts still waiting for a decision.
- `Nothing approved: copied unchanged`: scanned, and no cut is approved, so export copies the file as is.
- `Not scanned`: no scan yet, and no cuts.

Confidence thresholds (`src/oped/project.py`): 0.85 and above is high, 0.65 up to 0.85 is weak (flagged), below 0.65 is treated as not found.

## Export

- Smart cut is the default, for H.264, HEVC and AV1 video (AV1 needs an ffmpeg with `libsvtav1`). Only the part of each cut point up to the next keyframe is re-encoded, and everything else is stream-copied. Video and audio are cut separately and muxed with the source's other tracks.
- A smart cut is checked before it is accepted: the re-encoded parts and 10 s around each join are decoded, and the frames are counted. Damage that the original already has far from every cut is not noticed.
- If smart cut fails for a file, OpEd asks you to choose: exact re-encode (slow), fast keyframe cut (may keep about 2 s of the cut region), or skip. It never falls back silently. Sources with open-GOP x264 currently fail smart cut and take this path.
- Subtitles: text subtitles are clipped at cut edges and retimed. Image subtitles (PGS, VobSub) are kept or dropped whole; the exception is a packet without a duration (PGS "clear" packets, for example), which is moved to the cut edge when it falls inside a cut. External sidecar subtitles next to the video (extensions `.srt`, `.ass`, `.ssa`, `.vtt`, `.sup`) are matched by exact stem (`Show - 01.ass`) or by stem plus `.` (`Show - 01.en.ass`), and each file goes to one episode only: the one with the longest matching stem, so `Show - 01.5.ass` belongs to `Show - 01.5.mkv`, not `Show - 01.mkv`. Sidecars are also taken from a `Subs/` (or `subs/`) folder, either by the same name rule or from `Subs/<episode stem>/`.
- Chapters: retimed to the output; chapters that start inside a cut are dropped.
- Attachments (fonts) and cover art are carried over, and stream metadata and dispositions are preserved.
- Files are written as `.part` and renamed when complete, so a half-written file never has its final name. The video is renamed first, then its sidecars; if a rename fails (for example the old output is open in a player), the summary names the files that were already replaced.
- A season folder at a drive root (for example `E:\`) cannot be exported, because there is no place for a sibling `(trimmed)` folder. Move the episodes into a folder.

## Files OpEd writes

| What | Where |
| --- | --- |
| Project (references, cuts, decisions) | `<season folder>/oped-project.json`; if saving there fails, `<user data dir>/projects/<sha1 of folder path>.json`. When both exist, the more recently saved one is read. |
| Backup of a project file that is not valid JSON or not a project | `<user data dir>/backups/<sha1>-<timestamp>.json` (a fresh project is started). A project file that exists but cannot be read (locked, offline) is not replaced: nothing is loaded or saved until you open the folder again. |
| Saved ffmpeg/ffprobe paths | Qt INI settings file `oped/oped.ini` in the per-user location (Windows: `%APPDATA%\oped\oped.ini`) |
| Audio fingerprint cache | `<user cache dir>/fingerprints/` |
| Trimmed episodes | `<season folder> (trimmed)/` next to the season folder |

`<user data dir>` and `<user cache dir>` are `platformdirs.user_data_dir("oped")` and `platformdirs.user_cache_dir("oped")`. On Windows (checked) these are `%LOCALAPPDATA%\oped\oped` and `%LOCALAPPDATA%\oped\oped\Cache`. On macOS (`~/Library/Application Support/oped`, `~/Library/Caches/oped`) and Linux (`~/.local/share/oped`, `~/.cache/oped`) they come from platformdirs defaults and are untested.

## For developers

`docs/onboarding/ONBOARDING.md` explains the code to someone new to it: the parts, four workflows traced through the code, and the conventions. `docs/onboarding/onboarding.html` is the same guide with diagrams you can click to see the code (it needs a network connection for the diagrams). Both are generated and show the code of the day they were made. `CLAUDE.md` has the rules that are easy to break.

## Tests

```
uv run pytest
```

The full suite takes about 4.5 minutes and needs ffmpeg and ffprobe on PATH; media tests are skipped when ffmpeg is missing, and a skipped run verifies nothing. Tests generate their own synthetic media, so no real episodes are needed. Optional checks against real episodes (`uv run pytest -m samples`) read season folders under the git-ignored `samples/`, each with an `expected_cuts.txt`; they are not run by default. Verified on Windows only; Linux and macOS are untested.

## Known limits

- External `.mka` audio files are not supported (a warning is shown and the file is ignored).
- Image subtitles (PGS, VobSub) are kept or dropped whole, not clipped (packets without a duration snap to the cut edge).
- One reference match per episode per reference.
- Cancel stops ffmpeg at once, but copying an episode that has no approved cut is finished first. Closing the window during a scan or export asks for confirmation and then cancels in the same way.
- Playback needs a working Qt Multimedia backend. If the built-in player cannot open a file, OpEd plays an ffmpeg-generated clip instead, at most 10 s long, so "▶ Play" is cut short for that file, and there is no picture while dragging.
- Open-GOP x264 sources fail smart cut and need the re-encode or keyframe choice.
- The high/weak thresholds (0.85 / 0.65) have been checked on two live-action seasons only, not on anime.
