# Play, Stop and Clear folder: design

Status: approved 2026-12-20, then changed by the user the same day: see "Changes after review", which wins over the text above it.

## Intent

After a scan, the user can watch each found opening/ending before approving it, stop
playback at any time, and clear a season out of the app when done with it or to start over.

The "watch before approving" purpose is our reading of the request, not the user's words.

## Goals

**Play**
- Every cut row has a Play button. It selects the row and plays that cut from its start to
  its end, using its current (possibly edited) times.
- Space still previews the 5 s on each side of the cut.
- Row Play buttons are disabled during a scan or export, like the rest of the row.

**Stop**
- A Stop button sits under the video, outside the cut list, so it also works during a scan
  or export. Esc does the same.
- It is enabled only while something is playing or waiting for the video to load.
- The playhead stays where playback stopped, so I and O can set a cut's start or end there.
- The "Confirm opening/ending" window has its own Stop button, because that window blocks
  the main one. Closing it, with Scan or Cancel, always stops playback. Today playback
  carries on if no episode is selected.

**Clear folder**
- A toolbar button next to Open folder. Enabled when a folder is open and no scan or export
  is running.
- It asks first, naming the folder and the number of cuts and of marked openings/endings
  that will be erased. The default answer is Cancel.
- On confirmation it stops playback, drops any pending autosave, deletes the saved project,
  and returns the window to its just-started state (no episodes, cuts, video or folder
  messages).
- "Saved project" means both places it can live: `oped-project.json` in the season folder
  and the per-user copy. Deleting only one would bring the old cuts back from the other.
- Marked openings/endings are in the same file and are erased too. Reopening the folder
  starts from nothing.
- If a file cannot be deleted, the folder stays open, the cuts are saved again, and the
  banner gives the reason.

## Non-goals and constraints

- Clear never touches videos, subtitles, the `(trimmed)` folder, cached fingerprints (so a
  new scan stays fast) or backups of corrupt project files.
- No undo for Clear, no pause/resume, no seek bar.
- When the built-in player cannot open a video, the app still plays a generated clip of at
  most 10 s, so Play is cut short for those files. Stop cannot interrupt the clip while it
  is being generated.

## Approaches

1. **One Stop under the video, Play on each row (chosen).** Stop is always in the same place
   and works during a scan.
2. **Each row's Play turns into Stop.** Fewer buttons, but rows are disabled during a scan
   and rebuilt on every edit, so Stop would be unavailable or lose its state.
3. **Full transport bar (play/pause/seek).** More than was asked for.

For Clear, the user chose erasing the saved cuts over only closing the folder.

## Left to the builder

Exact wording, how the player reports that it is playing, and test layout. Update the README
shortcut table and the usage steps.

## Changes after review

Requested by the user on 2026-12-20, after the first version was built. How each works in
detail is our reading.

- **Clear folder keeps the saved cuts.** It saves pending changes and closes the folder,
  without asking. If the changes cannot be saved, the folder stays open and the banner says so.
- **Play turns into Stop** on the row being played, and back when playback ends for any
  reason. The confirm window's Play buttons do the same. Stop under the video stays, because
  the rows are disabled during a scan.
- **Time marks** under the time bar, at round steps at least 60 px apart.
- **Dragging on the time bar.** The middle of the selected cut moves it, keeping its length;
  its ends adjust one edge. Clicking another cut selects it. Movement under 3 px is a click.
  A drag is a time edit like any other: it survives a re-scan, and dragging a reference's own
  cut moves the reference.
- **Open files** opens some of a folder's episodes. Only those are listed, scanned, approved
  and exported. The folder's other episodes keep their saved cuts, and a reference in one of
  them is still used. The files must be in one folder, because a season is one folder.
Second round, same day:

- **Save and Reset on each cut.** Changed times count at once (shown, autosaved, exported).
  Reset goes back to the times before the changes, also after reopening; Save makes the
  current times the ones Reset goes back to. Both are enabled only when times were changed.
- **Play/Stop under the video** plays the whole file from the marker. It replaces the
  Stop-only button.
- **Marker.** One lime line on the time bar: it follows playback, and Play starts from it.
  Click the bar to place it, or drag it. Moving it while playing continues from there.
- **Preview while dragging a cut:** the video shows the frame at the dragged edge (the start
  when the whole cut is moved). Not for files the built-in player cannot open.
- **Title bars:** Episodes, Video, Timeline, Cuts.
- **One Open button** with Folder and Files, as no system dialog picks both.
- **Scan all** scans every listed episode; **Scan selected** only the highlighted one. With no
  reference yet, both first look for one in all listed episodes.
Third round, same day:

- **Frames on the time bar:** 24 stills per episode, loaded in the background, spread over the
  whole episode first. They are keyframes, so a few seconds off at most GOP lengths. The last 12
  episodes are kept in memory. A file that cannot be read just shows no frames.
- **Status panel** below the episode list has the status comments; the list shows only names.
  Clicking a comment selects the episode.
- **Padding** around the window's edges and between its sections.
- **Time bar redrawn:** rounded, see-through coloured cuts with labels over the frames, handles
  on the selected cut, finer time marks, and the marker's time below it.
Fourth round, same day:

- **Time under the video:** current time and the episode's length, updated during playback.
- **Select all / Deselect all** in the export window. Export is disabled with nothing ticked.
- **Smart cut supports AV1.** It refused every AV1 file, and the exact re-encode fallback would
  have turned 10-bit AV1 into 10-bit H.264. Both now stay AV1 at the source's bit depth.
Fifth round, 2026-12-21:

- **Zoom on the time bar.** Ctrl + mouse wheel zooms around the pointer, down to 2 s. Zoomed
  in, the wheel alone or a scroll bar moves along, exact frames are loaded for the part shown
  (an overview frame stands in, dimmed, until then), and the view follows playback unless the
  user moved it away. Selecting a cut that is out of view brings it in.
- **Zoom to cut** shows the selected cut with a fifth of its length, at least 5 s, on each side.
- **Full timeline** shows the whole episode.
Sixth round, 2026-12-21:

- **The marker goes before a cut under it.** Within 5 px of its line, or on the small tick at
  its top, the mouse lights it up and grabs it, also over the selected cut. Grabbing does not
  move it. An end of the cut that the marker covers can be grabbed further out on both sides.- **Pictures line up with the cut.** Zoomed in, each picture shows the frame at its left edge
  and one begins at the selected cut's start; they are loaded again when that start changes
  (after a drag, not during it) or another cut is selected.
Seventh round, 2026-12-21:

- **An OP/ED as its own video.** The export popup lists each reference that has an approved
  cut in an open episode, once, preferring the reference's own cut. A clip is the episode with
  everything else cut away, titled with its label, in `<Season> (trimmed)/OP and ED/`.
- **Export progress.** One bar for all files, weighted by how long each takes, with the time
  left estimated from the pace of the last 30 s. Most of a smart cut is decoding the result to
  check it, so ffmpeg's own progress is read there and while re-encoding.
Eighth round, 2026-12-21:

- **Fill the silence around a cut** (`silence.py`). Each end moves outwards over the longest
  silence (-50 dB or less) that begins within 1.5 s of it, then over the fade beyond, up to
  3 dB below its loudest point, but there only while the picture is black. At most 15 s, never
  inwards. A scan does this for every cut it proposes, the reference's own included (the
  reference keeps the span of the music); "Fill silence" does it for the selected cut.
Ninth round, 2026-12-21 (replaces the eighth's rule):

- **Cuts go to the edge of the black** (`gaps.py`), both ends of openings and endings, whatever
  the sound does there. Black means blank (99.9 % of the picture): with the 97 % that allows for
  credits, a starfield with the episode's title on it counted as black too. Only the start of an
  ending is followed back over credits on black, to the first blank picture before them. Without
  black within 1.5 s the silence decides as before; the rule for fades is gone.
- The button is now called "Extend to black".- Frames at the edge of the black in which the neighbouring scene already shows as a few bright
  dots (up to 3 in the sample openings) stay with that scene.- A fully white picture counts like a black one, and white that turns into black (within 0.5 s)
  is one gap with it. Of several gaps near an end, the nearest counts.- White with a little text on it (the sample openings end on a "Created by" card) is followed to
  its end only if the cut already ends within it: a card after the cut may be the episode's title.
