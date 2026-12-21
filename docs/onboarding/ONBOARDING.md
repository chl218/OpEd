# OpEd: onboarding guide

> Generated 2026-12-21 from commit `b0be0a45ab1c`. Sources: specs: `docs/superpowers/specs/2026-11-12-oped-design.md`, `docs/superpowers/specs/2026-12-20-playback-and-clear-design.md`, `docs/superpowers/specs/2026-12-21-faster-export-design.md`, `docs/superpowers/plans/2026-11-12-oped.md`; code; no graphify output.

## Contents

- [What the software does](#what-the-software-does)
- [Glossary](#glossary)
- [Get it running](#get-it-running)
- [Architecture](#architecture)
- [Dependencies](#dependencies)
- [Workflows](#workflows)
- [Module reference](#module-reference)
- [Conventions and gotchas](#conventions-and-gotchas)
- [Spec drift and open questions](#spec-drift-and-open-questions)

## What the software does

`OpEd` is a desktop program that removes the OP and the ED from the episodes of a season. It finds them by their audio. The user reviews each cut, and then the program writes trimmed copies. It never changes the original files.

One person uses it on their own computer to watch a season without the repeated songs. The program runs from source with `uv run oped`.

- Open: the user selects a season folder, and the window lists its episodes.
- Scan: the program finds each reference in the other episodes and proposes cuts.
- Review: the user plays, changes, approves or rejects each cut.
- Export: the program writes the results to the folder `<Season> (trimmed)`.

Note: this guide describes the working copy on 2026-12-21. The working copy has changes that commit `b0be0a4` does not have.

## Glossary

| Term | Meaning |
|---|---|
| `season` | One folder that holds the episodes of a show. The program opens one season at a time. |
| `episode` | One video file at the top level of the season folder. |
| `OP` | The opening: the title song that repeats in most episodes. |
| `ED` | The ending: the credits song that repeats in most episodes. |
| `cut` | A time span in one episode. The export removes the cut if its status is `approved`. |
| `reference` | An OP or ED that the user marked or confirmed in one episode. The scan looks for its audio in the other episodes. |
| `proposed` | The status of a cut that the user has not reviewed. The export ignores a proposed cut. |
| `confidence` | A number from 0 to 1 that says how well the audio matches. The limits are `HIGH` (0.85) and `WEAK` (0.65). |
| `flag` | A short text on an episode that tells the user about a problem, such as `No OP 1 found`. |
| `fingerprint` | A table of numbers that describes the audio of an episode. It has 10 rows for each second and 12 columns. |
| `variant` | A different edit of the same OP or ED. The scan finds it part by part and never gives it a high confidence. |
| `gap` | A black picture, a white picture or silence next to a cut. The scan moves the ends of a cut over the gap. |
| `keyframe` | A video frame that a decoder can read without other frames. A copy of video data can start only at a keyframe. |
| `smart cut` | The default way to cut video. It encodes only the frames between a cut and the next keyframe, and copies the rest. |
| `piece` | One part of a smart cut. The program encodes it or copies it, and then joins all pieces. |
| `keep interval` | A time span of the episode that stays in the output. It is the opposite of a cut. |
| `TimeMap` | The object that changes a time in the source file to a time in the output file. |
| `sidecar` | A subtitle file next to the video, such as `E01.en.srt`. |
| `clip` | An OP or ED that the export writes as its own video. |
| `worker` | A function that runs in a background thread while the window stays usable. |
| `busy` | The state of the window while a scan or an export runs. The user cannot change cuts in this state. |

## Get it running

1. Install `ffmpeg`. On Windows, run `winget install Gyan.FFmpeg`. On macOS, run `brew install ffmpeg`. On Debian or Ubuntu, run `sudo apt install ffmpeg`.
2. Open a new shell, so that `ffmpeg` and `ffprobe` are on PATH.
3. Install `uv`.
4. Clone the repository and go to its folder.
5. Run `uv sync`.
6. Run `uv run oped` to start the program.
7. Run `uv run pytest` to run the tests.

Not run by this guide. The commands come from `README.md`.

Note: the tests that need media files do not run if `ffmpeg` is missing. Such a test run does not prove anything.

## Architecture

The code has 2 packages. `oped` holds the core and does not import Qt. `oped.gui` holds the PySide6 window and calls the core.

### Parts of the program and how they connect

```mermaid
flowchart TB
  arch_gui["gui: window, player, time bar"]
  arch_workers["gui.workers: background thread"]
  arch_scan["scan, matching, gaps: find the OP and ED"]
  arch_fp["fingerprint: audio to numbers"]
  arch_export["export, cutter, subs: write the copies"]
  arch_timeline["timeline: cut arithmetic"]
  arch_project["project: cuts and decisions"]
  arch_disc["discovery: files of a season"]
  arch_media["media: runs ffmpeg and ffprobe"]
  arch_ff["ffmpeg and ffprobe (external)"]
  arch_gui -->|opens a season| arch_disc
  arch_gui -->|reads and saves| arch_project
  arch_gui -->|starts scan and export| arch_workers
  arch_workers -->|runs| arch_scan
  arch_workers -->|runs| arch_export
  arch_scan -->|gets fingerprints| arch_fp
  arch_scan -->|writes proposed cuts| arch_project
  arch_fp -->|decodes audio| arch_media
  arch_export -->|calculates times| arch_timeline
  arch_export -->|reads approved cuts| arch_project
  arch_export -->|cuts and joins| arch_media
  arch_gui -->|probes and shows frames| arch_media
  arch_media -->|starts| arch_ff
```

The window gives a worker a copy of the project. The worker never sees the live project. The window copies the results back when the worker ends.

## Dependencies

| Package | Role | What it does |
|---|---|---|
| `PySide6` | runtime | Gives the window, the video player and the background threads. |
| `numpy` | runtime | Does the arithmetic on fingerprints and audio levels. |
| `av` | runtime | Reads and writes subtitle packets. This package is PyAV. |
| `pysubs2` | runtime | Reads and writes text subtitle files. |
| `platformdirs` | runtime | Gives the folders for user data and for the cache. |
| `pytest`, `pytest-qt` | development | Run the tests, also for the window. |
| `hatchling` | build | Builds the package. |
| `ffmpeg`, `ffprobe` | external programs | Read, cut, encode and join media. The user installs them. |

### Internal imports

The core modules never import a `gui` module. There are no circular imports.

```mermaid
flowchart LR
  deps_app["app"]
  deps_cut_panel["cut_panel"]
  deps_cutter["cutter"]
  deps_discovery["discovery"]
  deps_episode_list["episode_list"]
  deps_export["export"]
  deps_fingerprint["fingerprint"]
  deps_gaps["gaps"]
  deps_main_window["main_window"]
  deps_matching["matching"]
  deps_media["media"]
  deps_player["player"]
  deps_progress["progress"]
  deps_project["project"]
  deps_scan["scan"]
  deps_section["section"]
  deps_subs["subs"]
  deps_thumb_loader["thumb_loader"]
  deps_thumbs["thumbs"]
  deps_timeline["timeline"]
  deps_timeline_bar["timeline_bar"]
  deps_workers["workers"]
  deps_app --> deps_main_window
  deps_main_window --> deps_discovery
  deps_main_window --> deps_export
  deps_main_window --> deps_fingerprint
  deps_main_window --> deps_media
  deps_main_window --> deps_progress
  deps_main_window --> deps_project
  deps_main_window --> deps_scan
  deps_main_window --> deps_cut_panel
  deps_main_window --> deps_episode_list
  deps_main_window --> deps_player
  deps_main_window --> deps_section
  deps_main_window --> deps_thumb_loader
  deps_main_window --> deps_timeline_bar
  deps_main_window --> deps_workers
  deps_cut_panel --> deps_project
  deps_cut_panel --> deps_scan
  deps_cut_panel --> deps_player
  deps_cut_panel --> deps_section
  deps_cut_panel --> deps_timeline_bar
  deps_episode_list --> deps_project
  deps_player --> deps_media
  deps_thumb_loader --> deps_media
  deps_thumb_loader --> deps_thumbs
  deps_thumb_loader --> deps_workers
  deps_timeline_bar --> deps_project
  deps_timeline_bar --> deps_thumbs
  deps_export --> deps_cutter
  deps_export --> deps_discovery
  deps_export --> deps_media
  deps_export --> deps_project
  deps_export --> deps_subs
  deps_export --> deps_timeline
  deps_cutter --> deps_media
  deps_cutter --> deps_timeline
  deps_subs --> deps_media
  deps_subs --> deps_timeline
  deps_scan --> deps_discovery
  deps_scan --> deps_fingerprint
  deps_scan --> deps_matching
  deps_scan --> deps_media
  deps_scan --> deps_project
  deps_scan --> deps_gaps
  deps_gaps --> deps_fingerprint
  deps_gaps --> deps_media
  deps_matching --> deps_fingerprint
  deps_matching --> deps_project
  deps_fingerprint --> deps_media
  deps_project --> deps_discovery
  deps_thumbs --> deps_media
```

## Workflows

This workflow runs when the user starts the program, opens a folder and selects an episode.

### Workflow: open a season

```mermaid
flowchart TB
  wf_open_main["app.main"]
  wf_open_init["MainWindow.__init__"]
  wf_open_choose["MainWindow._choose_folder"]
  wf_open_ofolder["MainWindow.open_folder"]
  wf_open_open["MainWindow._open"]
  wf_open_discover["discover"]
  wf_open_load["load_project"]
  wf_open_ppath["project_path"]
  wf_open_rlist["MainWindow._refresh_list"]
  wf_open_elist["EpisodeList.refresh"]
  wf_open_sel["MainWindow._on_episode_selected"]
  wf_open_probe["probe"]
  wf_open_pload["Player.load"]
  wf_open_setep["CutPanel.set_episode"]
  wf_open_thumbs["ThumbLoader.load"]
  wf_open_main -->|makes| wf_open_init
  wf_open_init -.->|Open button| wf_open_choose
  wf_open_choose -->|calls| wf_open_ofolder
  wf_open_ofolder -->|calls| wf_open_open
  wf_open_open -->|calls| wf_open_discover
  wf_open_open -->|calls| wf_open_load
  wf_open_load -->|calls| wf_open_ppath
  wf_open_open -->|calls| wf_open_rlist
  wf_open_rlist -->|calls| wf_open_elist
  wf_open_init -.->|row selected| wf_open_sel
  wf_open_sel -->|calls| wf_open_pload
  wf_open_sel -->|calls| wf_open_probe
  wf_open_sel -->|calls| wf_open_setep
  wf_open_sel -->|calls| wf_open_thumbs
  classDef entry stroke-width:3px
  class wf_open_main entry
```

| Step | Method | Location | What it does | Check |
|---|---|---|---|---|
| 1 | `main` | [`src/oped/gui/app.py:7`](../../src/oped/gui/app.py#L7) | Starts Qt and shows the window. At the end it waits for the last worker. | entry point |
| 2 | `MainWindow.__init__` | [`src/oped/gui/main_window.py:363`](../../src/oped/gui/main_window.py#L363) | Builds the window and connects the signals of its parts. | proven (code) |
| 3 | `MainWindow._choose_folder` | [`src/oped/gui/main_window.py:612`](../../src/oped/gui/main_window.py#L612) | Asks the user for a folder. | unverified |
| 4 | `MainWindow._on_episode_selected` | [`src/oped/gui/main_window.py:815`](../../src/oped/gui/main_window.py#L815) | Loads the selected episode into the player, the cut panel and the time bar. | unverified |
| 5 | `MainWindow.open_folder` | [`src/oped/gui/main_window.py:637`](../../src/oped/gui/main_window.py#L637) | Opens a complete folder. `open_files` is the same for selected episodes. | proven (code) |
| 6 | `Player.load` | [`src/oped/gui/player.py:127`](../../src/oped/gui/player.py#L127) | Opens the video in the player. | proven (code) |
| 7 | `probe` | [`src/oped/media.py:206`](../../src/oped/media.py#L206) | Runs `ffprobe` and reads the streams, chapters and duration. | proven (code) |
| 8 | `CutPanel.set_episode` | [`src/oped/gui/cut_panel.py:269`](../../src/oped/gui/cut_panel.py#L269) | Shows the cuts of the episode as rows and on the time bar. | proven (code) |
| 9 | `ThumbLoader.load` | [`src/oped/gui/thumb_loader.py:45`](../../src/oped/gui/thumb_loader.py#L45) | Loads the still frames for the time bar in a worker. | proven (code) |
| 10 | `MainWindow._open` | [`src/oped/gui/main_window.py:640`](../../src/oped/gui/main_window.py#L640) | Saves pending changes, clears the window and loads the new season. It shows a banner if it cannot read a file. | proven (code) |
| 11 | `discover` | [`src/oped/discovery.py:64`](../../src/oped/discovery.py#L64) | Lists the videos in natural order. It gives each sidecar to exactly one video. | proven (code) |
| 12 | `load_project` | [`src/oped/project.py:131`](../../src/oped/project.py#L131) | Reads the saved project or makes an empty one. It raises `OSError` if it cannot read the file. | proven (code) |
| 13 | `MainWindow._refresh_list` | [`src/oped/gui/main_window.py:704`](../../src/oped/gui/main_window.py#L704) | Updates the episode list and the status list. | proven (code) |
| 14 | `project_path` | [`src/oped/project.py:118`](../../src/oped/project.py#L118) | Finds the saved file: in the season folder or in the user data folder. The newer file wins. | proven (code) |
| 15 | `EpisodeList.refresh` | [`src/oped/gui/episode_list.py:43`](../../src/oped/gui/episode_list.py#L43) | Shows the names of the open episodes. | proven (code) |

This workflow runs when the user clicks Scan all or Scan selected. The Cancel button sets an event, and the worker stops at its next check.

### Workflow: scan a season

```mermaid
flowchart TB
  wf_scan_start["MainWindow.start_scan"]
  wf_scan_cands["reference_candidates"]
  wf_scan_disco["discover_references"]
  wf_scan_oncand["MainWindow._on_candidates"]
  wf_scan_run["MainWindow._run_scan"]
  wf_scan_sw["MainWindow._start_worker"]
  wf_scan_wrun["Worker.run"]
  wf_scan_scan["scan"]
  wf_scan_sf["SeasonFeatures.__call__"]
  wf_scan_ef["episode_features"]
  wf_scan_find["find_reference"]
  wf_scan_var["find_variant"]
  wf_scan_grow["grow"]
  wf_scan_fill["SeasonFeatures.fill_gap"]
  wf_scan_done["MainWindow._on_scanned"]
  wf_scan_start -->|in a worker| wf_scan_cands
  wf_scan_cands -->|calls| wf_scan_disco
  wf_scan_start -->|if a reference exists| wf_scan_run
  wf_scan_start -->|calls| wf_scan_sw
  wf_scan_oncand -->|calls| wf_scan_run
  wf_scan_run -->|calls| wf_scan_sw
  wf_scan_sw -.->|starts| wf_scan_wrun
  wf_scan_wrun -.->|signal| wf_scan_oncand
  wf_scan_run -->|in a worker| wf_scan_scan
  wf_scan_scan -.->|feats| wf_scan_sf
  wf_scan_sf -->|calls| wf_scan_ef
  wf_scan_scan -->|calls| wf_scan_find
  wf_scan_scan -->|calls| wf_scan_var
  wf_scan_scan -->|calls| wf_scan_grow
  wf_scan_scan -.->|fill| wf_scan_fill
  wf_scan_wrun -.->|signal| wf_scan_done
  classDef entry stroke-width:3px
  class wf_scan_start entry
```

| Step | Method | Location | What it does | Check |
|---|---|---|---|---|
| 1 | `MainWindow.start_scan` | [`src/oped/gui/main_window.py:1007`](../../src/oped/gui/main_window.py#L1007) | Starts the scan. If there is no reference yet, it first looks for candidates in all open episodes. | entry point |
| 2 | `reference_candidates` | [`src/oped/scan.py:214`](../../src/oped/scan.py#L214) | Gets all fingerprints and returns the possible references. | proven (code) |
| 3 | `MainWindow._run_scan` | [`src/oped/gui/main_window.py:1100`](../../src/oped/gui/main_window.py#L1100) | Copies the project and gives the copy to a worker. | proven (code) |
| 4 | `MainWindow._start_worker` | [`src/oped/gui/main_window.py:962`](../../src/oped/gui/main_window.py#L962) | Makes a new cancel event, connects the signals and starts the worker. | proven (code) |
| 5 | `discover_references` | [`src/oped/matching.py:372`](../../src/oped/matching.py#L372) | Compares each episode with the next one. It keeps audio that repeats in at least half of the episodes. | proven (code) |
| 6 | `scan` | [`src/oped/scan.py:122`](../../src/oped/scan.py#L122) | Looks for each reference in each episode and writes proposed cuts. It keeps all decisions of the user. | proven (code) |
| 7 | `Worker.run` | [`src/oped/gui/workers.py:37`](../../src/oped/gui/workers.py#L37) | Runs a function in a background thread. It sends a signal when the function ends or fails. | unverified |
| 8 | `SeasonFeatures.__call__` | [`src/oped/scan.py:71`](../../src/oped/scan.py#L71) | Returns the fingerprint of an episode and keeps it in memory. | unverified |
| 9 | `find_reference` | [`src/oped/matching.py:121`](../../src/oped/matching.py#L121) | Finds the best position of the reference in the episode. | proven (code) |
| 10 | `find_variant` | [`src/oped/matching.py:163`](../../src/oped/matching.py#L163) | Finds a variant of the reference. The scan calls it only if `find_reference` finds nothing good. | proven (code) |
| 11 | `grow` | [`src/oped/matching.py:237`](../../src/oped/matching.py#L237) | Makes a match longer while the audio stays almost the same as in the reference episode. | proven (code) |
| 12 | `SeasonFeatures.fill_gap` | [`src/oped/scan.py:80`](../../src/oped/scan.py#L80) | Moves the ends of a cut over the gap next to it. The work is in `gaps.fill_gap`. | unverified |
| 13 | `MainWindow._on_candidates` | [`src/oped/gui/main_window.py:1054`](../../src/oped/gui/main_window.py#L1054) | Asks the user which candidates are correct. Then it starts the scan. | unverified |
| 14 | `MainWindow._on_scanned` | [`src/oped/gui/main_window.py:1150`](../../src/oped/gui/main_window.py#L1150) | Copies the results into the live project and updates the window. | unverified |
| 15 | `episode_features` | [`src/oped/fingerprint.py:82`](../../src/oped/fingerprint.py#L82) | Reads the fingerprint from the cache. If it is not there, it decodes the audio and calculates it. | proven (code) |

This workflow runs when the user moves the end of a cut with the arrow keys. A mouse drag on the time bar uses the same methods `_remember` and `_edited`.

### Workflow: change a cut and save it

```mermaid
flowchart TB
  wf_edit_key["MainWindow.trigger_shortcut"]
  wf_edit_nudge["CutPanel.nudge"]
  wf_edit_apply["CutPanel._apply_edge"]
  wf_edit_rem["CutPanel._remember"]
  wf_edit_edited["CutPanel._edited"]
  wf_edit_sync["CutPanel._sync_reference"]
  wf_edit_mut["CutPanel._mutated"]
  wf_edit_onch["MainWindow._on_cuts_changed"]
  wf_edit_dirty["MainWindow.mark_dirty"]
  wf_edit_auto["MainWindow._autosave"]
  wf_edit_save["save_project"]
  wf_edit_atomic["_write_atomic"]
  wf_edit_key -.->|Left or Right key| wf_edit_nudge
  wf_edit_nudge -->|calls| wf_edit_apply
  wf_edit_apply -->|calls| wf_edit_rem
  wf_edit_apply -->|calls| wf_edit_edited
  wf_edit_edited -->|calls| wf_edit_sync
  wf_edit_nudge -->|calls| wf_edit_mut
  wf_edit_mut -.->|signal| wf_edit_onch
  wf_edit_onch -->|calls| wf_edit_dirty
  wf_edit_dirty -.->|timer| wf_edit_auto
  wf_edit_auto -->|calls| wf_edit_save
  wf_edit_save -->|calls| wf_edit_atomic
  classDef entry stroke-width:3px
  class wf_edit_key entry
```

| Step | Method | Location | What it does | Check |
|---|---|---|---|---|
| 1 | `MainWindow.trigger_shortcut` | [`src/oped/gui/main_window.py:882`](../../src/oped/gui/main_window.py#L882) | Runs the action of a key. It ignores most keys if the window is busy or a text field is active. | entry point |
| 2 | `CutPanel.nudge` | [`src/oped/gui/cut_panel.py:446`](../../src/oped/gui/cut_panel.py#L446) | Moves the active end of the selected cut. | unverified |
| 3 | `CutPanel._apply_edge` | [`src/oped/gui/cut_panel.py:363`](../../src/oped/gui/cut_panel.py#L363) | Sets the new time and keeps it inside the episode. | proven (code) |
| 4 | `CutPanel._mutated` | [`src/oped/gui/cut_panel.py:290`](../../src/oped/gui/cut_panel.py#L290) | Draws the rows again and sends the signal `changed`. | proven (code) |
| 5 | `CutPanel._remember` | [`src/oped/gui/cut_panel.py:329`](../../src/oped/gui/cut_panel.py#L329) | Keeps the old times in `Cut.revert`, so that Reset can restore them. | proven (code) |
| 6 | `CutPanel._edited` | [`src/oped/gui/cut_panel.py:319`](../../src/oped/gui/cut_panel.py#L319) | Marks the cut as edited. A new scan does not replace an edited cut. | proven (code) |
| 7 | `MainWindow._on_cuts_changed` | [`src/oped/gui/main_window.py:838`](../../src/oped/gui/main_window.py#L838) | Starts the save timer and updates the lists. | unverified |
| 8 | `CutPanel._sync_reference` | [`src/oped/gui/cut_panel.py:358`](../../src/oped/gui/cut_panel.py#L358) | Moves the reference if the cut is the own cut of that reference. | proven (code) |
| 9 | `MainWindow.mark_dirty` | [`src/oped/gui/main_window.py:758`](../../src/oped/gui/main_window.py#L758) | Starts the timer for the automatic save. | proven (code) |
| 10 | `MainWindow._autosave` | [`src/oped/gui/main_window.py:761`](../../src/oped/gui/main_window.py#L761) | Saves the project and shows a banner if the save fails. | unverified |
| 11 | `save_project` | [`src/oped/project.py:163`](../../src/oped/project.py#L163) | Writes `oped-project.json` to the season folder. If this fails, it writes to the user data folder. | proven (code) |
| 12 | `_write_atomic` | [`src/oped/project.py:149`](../../src/oped/project.py#L149) | Writes a `.tmp` file and then renames it. A failed save does not damage the old file. | proven (code) |

This workflow runs when the user clicks Export. The export uses only cuts with the status `approved`.

### Workflow: export trimmed copies

```mermaid
flowchart TB
  wf_export_start["MainWindow.start_export"]
  wf_export_season["export_season"]
  wf_export_episode["export_episode"]
  wf_export_trim["_trim"]
  wf_export_keep["_final_keep"]
  wf_export_cutv["cut_video"]
  wf_export_smart["_smart"]
  wf_export_enc["_encode_piece"]
  wf_export_copy["_copy_piece"]
  wf_export_valid["_validate"]
  wf_export_cuta["cut_audio"]
  wf_export_subs["retime_embedded_subs"]
  wf_export_mux["_mux"]
  wf_export_onexp["MainWindow._on_exported"]
  wf_export_ask["ask_fallback"]
  wf_export_start -->|in a worker| wf_export_season
  wf_export_season -->|calls| wf_export_episode
  wf_export_episode -->|calls| wf_export_trim
  wf_export_trim -->|calls| wf_export_keep
  wf_export_trim -->|calls| wf_export_cutv
  wf_export_cutv -->|calls| wf_export_smart
  wf_export_smart -->|calls| wf_export_enc
  wf_export_smart -->|calls| wf_export_copy
  wf_export_cutv -->|calls| wf_export_valid
  wf_export_trim -->|calls| wf_export_cuta
  wf_export_trim -->|calls| wf_export_subs
  wf_export_trim -->|calls| wf_export_mux
  wf_export_start -.->|signal| wf_export_onexp
  wf_export_onexp -->|calls| wf_export_ask
  classDef entry stroke-width:3px
  class wf_export_start entry
```

| Step | Method | Location | What it does | Check |
|---|---|---|---|---|
| 1 | `MainWindow.start_export` | [`src/oped/gui/main_window.py:1206`](../../src/oped/gui/main_window.py#L1206) | Asks which episodes and clips to export. Then it starts a worker with a copy of the project. | entry point |
| 2 | `export_season` | [`src/oped/export.py:373`](../../src/oped/export.py#L373) | Exports the files one after the other. It adds each result to a list, so that a cancel keeps the finished files. | proven (code) |
| 3 | `MainWindow._on_exported` | [`src/oped/gui/main_window.py:1249`](../../src/oped/gui/main_window.py#L1249) | Gets the results. It asks the user what to do if a smart cut failed. | unverified |
| 4 | `export_episode` | [`src/oped/export.py:187`](../../src/oped/export.py#L187) | Copies an episode that has no approved cut. It trims all other episodes. | proven (code) |
| 5 | `ask_fallback` | [`src/oped/gui/main_window.py:275`](../../src/oped/gui/main_window.py#L275) | Shows the choices: encode all, cut at keyframes, or skip. | proven (code) |
| 6 | `_trim` | [`src/oped/export.py:226`](../../src/oped/export.py#L226) | Does all steps for one output file in a private work folder. It renames the file only when it is complete. | proven (code) |
| 7 | `_final_keep` | [`src/oped/export.py:152`](../../src/oped/export.py#L152) | Calculates the keep intervals on exact frame times. | proven (code) |
| 8 | `cut_video` | [`src/oped/cutter.py:482`](../../src/oped/cutter.py#L482) | Writes the video in the mode `smart`, `reencode` or `keyframe`. | proven (code) |
| 9 | `cut_audio` | [`src/oped/cutter.py:527`](../../src/oped/cutter.py#L527) | Copies all audio streams for the same keep intervals. | proven (code) |
| 10 | `retime_embedded_subs` | [`src/oped/subs.py:64`](../../src/oped/subs.py#L64) | Moves the subtitles inside the video file to their new times. | proven (code) |
| 11 | `_mux` | [`src/oped/export.py:304`](../../src/oped/export.py#L304) | Joins video, audio, subtitles, fonts, chapters and metadata into one file. | proven (code) |
| 12 | `_smart` | [`src/oped/cutter.py:255`](../../src/oped/cutter.py#L255) | Makes the pieces of a smart cut and joins them. | proven (code) |
| 13 | `_validate` | [`src/oped/cutter.py:361`](../../src/oped/cutter.py#L361) | Checks the length and the number of frames. It decodes the encoded pieces and 10 s around each join. | proven (code) |
| 14 | `_encode_piece` | [`src/oped/cutter.py:142`](../../src/oped/cutter.py#L142) | Encodes the frames between a cut and the nearest keyframe. | proven (code) |
| 15 | `_copy_piece` | [`src/oped/cutter.py:160`](../../src/oped/cutter.py#L160) | Copies an exact number of packets from a keyframe. It must count, because an end time also applies to the audio. | proven (code) |

## Module reference

### `discovery` (src/oped/discovery.py)

Finds the episodes, sidecars and font folders of a season.

| Symbol | What it does |
|---|---|
| `discover` | Reads a folder and returns a `Season`. |
| `Season` | Holds the episodes, font folders and warnings. |
| `EpisodeFiles` | Holds one video and its sidecars. |
| `natural_key` | Sorts `E2` before `E10`. |

**Change here when:** you change which files belong to an episode.

### `project` (src/oped/project.py)

Holds the references, cuts and decisions, and saves them as JSON.

| Symbol | What it does |
|---|---|
| `Project` | Holds the references and the state of each episode. |
| `Cut` | Holds the times, status and confidence of one cut. |
| `Reference` | Holds an OP or ED that the scan looks for. |
| `load_project` | Reads the saved project. |
| `save_project` | Saves the project safely. |
| `confidence_level` | Changes a confidence to `high`, `weak`, `none` or `manual`. |

**Change here when:** you add a field to the saved project or change the confidence limits.

### `media` (src/oped/media.py)

Runs `ffmpeg` and `ffprobe`. No other module starts a program.

| Symbol | What it does |
|---|---|
| `run` | Runs a command. It can stop the command through `progress` or `check`. |
| `probe` | Returns the streams, chapters and duration of a file. |
| `find_tools` | Finds the 2 programs or raises `ToolsMissing`. |
| `FfmpegError` | Holds the error text of a failed command. |
| `MediaInfo` | Describes one media file. |

**Change here when:** you change how the program starts or stops `ffmpeg`.

### `fingerprint` (src/oped/fingerprint.py)

Changes the audio of an episode to a fingerprint and keeps it in a cache.

| Symbol | What it does |
|---|---|
| `episode_features` | Returns the fingerprint from the cache or calculates it. |
| `decode_audio` | Decodes the main audio stream to one channel. |
| `features_from_pcm` | Calculates the fingerprint from audio samples. |

**Change here when:** you change the fingerprint. Then also change the version in `_cache_key`.

### `matching` (src/oped/matching.py)

Compares fingerprints and finds a reference in an episode.

| Symbol | What it does |
|---|---|
| `find_reference` | Finds the best position of a reference. |
| `find_variant` | Finds a variant of a reference. |
| `grow` | Makes a match longer at both ends. |
| `discover_references` | Finds repeated audio without a reference. |
| `Match` | Holds the times and the confidence of a match. |

**Change here when:** you change how the program finds the OP or ED.

### `gaps` (src/oped/gaps.py)

Moves the ends of a cut over the gap next to it.

| Symbol | What it does |
|---|---|
| `fill_gap` | Returns the new start and end of a cut. |
| `quiet_reach` | Measures how far the silence goes. |

**Change here when:** you change where a cut ends in a black picture or in silence.

### `scan` (src/oped/scan.py)

Changes references into proposed cuts for each episode.

| Symbol | What it does |
|---|---|
| `scan` | Scans the episodes and keeps the decisions of the user. |
| `SeasonFeatures` | Gives fingerprints and durations by episode name. |
| `reference_candidates` | Finds possible references for the user to confirm. |
| `make_feature_source` | Makes a `SeasonFeatures` object. |

**Change here when:** you change which cuts a scan proposes, keeps or flags.

### `timeline` (src/oped/timeline.py)

Does the arithmetic with cuts and times for video, audio, subtitles and chapters.

| Symbol | What it does |
|---|---|
| `TimeMap` | Changes source times to output times. |
| `merge_cuts` | Joins cuts that overlap. |
| `keep_intervals` | Returns the parts that stay. |
| `complement` | Returns the spans between the cuts. |

**Change here when:** you change how times move after a cut.

### `cutter` (src/oped/cutter.py)

Cuts video and audio with `ffmpeg`.

| Symbol | What it does |
|---|---|
| `cut_video` | Writes the video for the keep intervals. |
| `cut_audio` | Writes all audio streams for the keep intervals. |
| `snap_to_frames` | Moves times to exact frames. |
| `keyframe_intervals` | Moves times to the nearest keyframes. |
| `SmartCutError` | Says that a smart cut is not possible. |

**Change here when:** you add a video codec or change the smart cut.

### `subs` (src/oped/subs.py)

Moves subtitles and chapters to their new times.

| Symbol | What it does |
|---|---|
| `retime_embedded_subs` | Changes the subtitles inside a video file. |
| `retime_sidecar` | Changes one sidecar. |
| `write_ffmetadata` | Writes the new chapters for `ffmpeg`. |

**Change here when:** you change what happens to subtitles at a cut.

### `export` (src/oped/export.py)

Writes the output files of a season.

| Symbol | What it does |
|---|---|
| `export_season` | Exports a list of episodes and clips. |
| `export_episode` | Exports one episode and its sidecars. |
| `export_clip` | Exports one OP or ED as a video. |
| `output_folder` | Returns the path of the folder `<Season> (trimmed)`. |
| `work_estimate` | Estimates how long each file takes. |

**Change here when:** you change the output files or their names.

### `progress` (src/oped/progress.py)

Calculates the total progress and the time left.

| Symbol | What it does |
|---|---|
| `Progress` | Holds the progress of a job with several files. |
| `time_left_text` | Changes seconds to a text for the user. |

**Change here when:** you change the time estimate.

### `thumbs` (src/oped/thumbs.py)

Makes still frames of an episode for the time bar.

| Symbol | What it does |
|---|---|
| `thumbnail` | Returns one frame as a PNG image. |
| `thumb_times` | Returns the times of the frames. |
| `load_order` | Returns the order in which the frames load. |

**Change here when:** you change the size or the number of frames.

### `gui.app` (src/oped/gui/app.py)

Starts the program.

| Symbol | What it does |
|---|---|
| `main` | Shows the window and runs Qt. |

**Change here when:** you change what happens at the start or at the end.

### `gui.main_window` (src/oped/gui/main_window.py)

Connects all parts: folder, project, automatic save, scan, export and dialogs.

| Symbol | What it does |
|---|---|
| `MainWindow.start_scan` | Starts a scan. |
| `MainWindow.start_export` | Starts an export. |
| `MainWindow.cancel_work` | Stops the active scan or export. |
| `MainWindow.mark_dirty` | Starts the timer for the automatic save. |
| `ask_fallback` | Asks what to do after a failed smart cut. |
| `summarize` | Makes the text of the export summary. |

**Change here when:** you add an action, a dialog or a step to a workflow.

### `gui.cut_panel` (src/oped/gui/cut_panel.py)

Shows the cuts of one episode and changes them.

| Symbol | What it does |
|---|---|
| `CutPanel.set_episode` | Shows an episode. |
| `CutPanel.nudge` | Moves an end of the cut. |
| `CutPanel.approve` | Approves the selected cut. |
| `CutPanel.add_cut` | Adds a cut by hand. |
| `CutPanel.mark_reference` | Makes a reference from a cut. |

**Change here when:** you change how the user edits a cut.

### `gui.timeline_bar` (src/oped/gui/timeline_bar.py)

Draws the time bar and reports mouse drags. It does not change cuts.

| Symbol | What it does |
|---|---|
| `Timeline.set_data` | Sets the cuts to draw. |
| `Timeline.view` | Returns the visible part of the episode. |
| `Timeline.set_view` | Shows a part of the episode. |
| `Timeline.set_marker` | Moves the playback line. |

**Change here when:** you change the look of the time bar or the zoom.

### `gui.player` (src/oped/gui/player.py)

Plays the episode. If Qt cannot play a file, `ffmpeg` makes a short preview video.

| Symbol | What it does |
|---|---|
| `Player.load` | Opens a video. |
| `Player.play_spans` | Plays a list of time spans. |
| `Player.seek` | Moves to a time. |
| `Player.stop` | Stops playback. |

**Change here when:** you change playback or the preview.

### `gui.thumb_loader` (src/oped/gui/thumb_loader.py)

Loads the still frames in a worker and keeps them in memory.

| Symbol | What it does |
|---|---|
| `ThumbLoader.load` | Loads the frames of an episode. |
| `ThumbLoader.load_more` | Loads exact frames for a zoomed time bar. |
| `ThumbLoader.cancel` | Stops the loading. |

**Change here when:** you change when or how frames load.

### `gui.episode_list` (src/oped/gui/episode_list.py)

Shows the episode names and the status comments.

| Symbol | What it does |
|---|---|
| `EpisodeList` | Lists the open episodes. |
| `StatusList` | Lists the comments for each episode. |
| `status_lines` | Makes the comments of one episode. |

**Change here when:** you change a status comment.

### `gui.workers` (src/oped/gui/workers.py)

Runs a function in a background thread and reports through signals.

| Symbol | What it does |
|---|---|
| `Worker` | Runs the function and sends the result. |
| `Cancelled` | Stops a worker. It is not an `Exception`. |
| `WorkerSignals` | Holds the signals of a worker. |

**Change here when:** you change how background jobs report or stop.

### `gui.section` (src/oped/gui/section.py)

Draws a title above a part of the window.

| Symbol | What it does |
|---|---|
| `Section` | Holds one part of the window and its title. |

**Change here when:** you change the title style.

## Conventions and gotchas

- Core and window: the core in `oped` never imports `oped.gui`. You can use and test the core without a window.
- Commands: only `media.run` starts programs. It takes a list of arguments and never uses a shell.
- Errors: `FfmpegError` holds the error text of `ffmpeg`. The export changes errors into an `EpisodeResult` with a message.
- Scan errors: `scan` changes each `Exception` into the flag `Scan failed: ...` and continues with the next episode.
- Cancel: `Cancelled` is a `BaseException`, so that `scan` does not change it into a flag.
- Long commands: a scan or export must start `ffmpeg` with `progress` or `check`. If it does not, Cancel must wait for the command.
- Threads: only the main thread changes widgets and the live project. A worker gets a copy.
- Cut times: call `CutPanel._remember` before you change the times of a cut. Call `CutPanel._edited` after the change.
- Output times: build the `TimeMap` from the final keep intervals (`export._final_keep`). If you use the raw cuts, subtitles do not match the video.
- Smart cut errors: the program always asks the user before it uses a different mode.
- Private names: a name that starts with `_` belongs to its module or class.
- Circular imports: there are none.
- Settings: read and write settings only through `main_window._settings`. This function always uses an INI file.

| Data | Place |
|---|---|
| Project | `<season folder>/oped-project.json`, or `<user data dir>/projects/` if a save to the folder fails |
| Damaged project files | `<user data dir>/backups/` |
| Fingerprint cache | `<user cache dir>/fingerprints/` |
| Paths of `ffmpeg` and `ffprobe` | The INI file `oped/oped.ini` in the settings folder of the user |
| Trimmed episodes | `<season folder> (trimmed)/` |
| Clips | `<season folder> (trimmed)/OP and ED/` |

Note: the export writes to a file with the extension `.part` first. It renames the file when it is complete.

## Spec drift and open questions

| Document | Document says | Code does |
|---|---|---|
| `2026-11-12-oped-design.md` and the plan | The project uses Python 3.11 or newer. | `pyproject.toml` accepts Python 3.10 or newer. |
| The plan, project file | `project_path` makes a test file to see if it can write to the folder. | `save_project` tries the real save. `project_path` only finds the saved file. |
| The plan, audio cut | `ffmpeg` cuts the audio with `inpoint` and `outpoint` on the source. | `cut_audio` first copies each keep interval to its own file. Then it joins the files. |
| The plan, keyframe mode | `ffmpeg` cuts with `inpoint` and `outpoint` on the source. | `_keyframe` copies an exact number of packets for each part. `2026-12-21-faster-export-design.md` gives the reason. |
| `2026-11-12-oped-design.md`, scan | The scan makes a match shorter where the audio is different. | The scan also makes a match longer (`grow`), finds a variant and moves the ends over a gap. |
| `2026-11-12-oped-design.md`, chapters | The program drops a chapter inside a cut or moves it to the cut. | `write_ffmetadata` always drops it. |
| `2026-11-12-oped-design.md`, export | The export writes only episodes. | The export can also write each OP and ED as a clip. |

The design files keep the history of the decisions. The code shows how the program works now.
