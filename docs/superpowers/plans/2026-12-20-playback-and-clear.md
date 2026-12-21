# Play, Stop and Clear folder Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Play any found cut in full, stop playback at any time, and erase a season's saved cuts while closing its folder.

**Architecture:** `Player` learns whether it is playing and owns the Stop button, so Stop works while the cut panel is disabled. `CutPanel` rows get a Play button. `project.delete_project` removes both saved copies, and `MainWindow.clear_folder` uses it after a confirmation dialog.

**Tech Stack:** Python 3.11+, uv, PySide6, pytest, pytest-qt. No new dependencies.

**Spec:** `docs/superpowers/specs/2026-12-20-playback-and-clear-design.md`

> **Changed after this plan was carried out:** Clear folder keeps the saved cuts (Tasks 4 and 5's erasing and confirmation were removed), and more was added. See "Changes after review" in the spec.

## Global Constraints

- The "Global Constraints" of `docs/superpowers/plans/2026-11-12-oped.md` still apply.
- Clear deletes only `local_path(folder)` and `fallback_path(folder)`. Never videos, subtitles, the `(trimmed)` folder, cached fingerprints or `backups/`.
- Clear always asks first; the default and Escape answers are Cancel.
- Space keeps previewing 5 s on each side of the cut. Generated preview clips stay capped at 10 s.
- Dialogs are module-level functions in `main_window.py`, so tests can patch them.
- Tests that touch saved projects patch `platformdirs.user_data_dir` to a temp dir.
- Work on branch `feat/playback-and-clear`. No Claude attribution in commits.

## Review Focus

1. **Esc in the confirm window while a preview plays**: stops the preview; it must not also cancel the scan. A second Esc cancels. Test in Task 3.
2. **Stop before the video has loaded**: playback must not start later by itself. Test in Task 1.
3. **Season on an unplugged drive when Clear is pressed**: Python reports the file as "not found", which looks like success. Clear must refuse, not claim the cuts were erased. Tests in Tasks 4 and 5.
4. **Clear, or closing the app, right after an edit**: the pending autosave must not write the cuts back. Test in Task 5.
5. **Stop during a generated clip**: the next clip must not start, and the playhead must be in episode time, not clip time. Test in Task 1.

---

### Task 1: Player can stop, unload and report playing

**Files:**
- Modify: `src/oped/gui/player.py`
- Test: `tests/gui/test_review.py` (`FakeMP`, `make_player`)

**Interfaces:**
- Produces:
  - `Player.playing_changed = Signal(bool)`, emitted only when the value changes
  - `Player.is_playing() -> bool`
  - `Player.stop() -> bool`: True if something was playing or waiting to load
  - `Player.unload() -> None`: stop and forget the video
  - `Player.stop_button: QPushButton`: text `■ Stop`, `Qt.NoFocus`, below the video

- [ ] **Step 1: Write the failing tests.** Give `FakeMP` a settable `pos = 0` that `position()` returns, and a `stopped` counter in `stop()`.

```python
def test_player_stop_keeps_playhead_and_drives_button(qtbot):
    pl, mp = make_player(qtbot)
    seen = []
    pl.playing_changed.connect(seen.append)
    assert not pl.stop_button.isEnabled() and pl.stop() is False
    pl.play_spans([(10.0, 100.0), (200.0, 210.0)])
    assert pl.is_playing() and pl.stop_button.isEnabled()
    mp.pos = 42000
    mp.positionChanged.emit(42000)
    qtbot.mouseClick(pl.stop_button, Qt.LeftButton)
    assert mp.paused == 1 and pl.position() == 42.0
    assert not pl.is_playing() and not pl.stop_button.isEnabled()
    mp.positionChanged.emit(100000)          # the second span must not start
    assert mp.positions == [10000] and seen == [True, False]

def test_player_stop_before_media_loads_never_starts(qtbot):
    pl, mp = make_player(qtbot, loaded=False)
    pl.play_spans([(10.0, 15.0)])
    assert pl.is_playing() and pl.stop() is True
    mp.emit_status(S.LoadedMedia)
    assert mp.played == 0 and not pl.is_playing()

def test_player_stop_during_preview_clip(qtbot, monkeypatch):
    monkeypatch.setattr(player_mod, "run", fake_run([]))
    pl, mp = make_player(qtbot)
    pl.tools = Tools("ffmpeg", "ffprobe")
    pl._source_failed = True
    pl.play_spans([(5.0, 8.0), (60.0, 80.0)])
    tmp, n = pl._tmp, len(mp.sources)
    mp.pos = 2000
    assert pl.stop() is True
    assert pl.position() == 7.0 and not tmp.exists() and not pl.is_playing()
    mp.mediaStatusChanged.emit(S.EndOfMedia)
    assert len(mp.sources) == n

@pytest.mark.parametrize("end", ["last_span", "end_of_media", "load", "error"])
def test_player_reports_not_playing_when_playback_ends(qtbot, end):
    pl, mp = make_player(qtbot)              # tools is None: an error has no fallback
    pl.play_spans([(5.0, 8.0)])
    assert pl.is_playing()
    {"last_span": lambda: (mp.positionChanged.emit(5100), mp.positionChanged.emit(8000)),
     "end_of_media": lambda: mp.mediaStatusChanged.emit(S.EndOfMedia),
     "load": lambda: pl.load(Path("other.mkv")),
     "error": lambda: mp.errorOccurred.emit(QMediaPlayer.Error.FormatError, "bad")}[end]()
    assert not pl.is_playing()

def test_player_unload_forgets_the_video(qtbot):
    pl, mp = make_player(qtbot)
    pl.play_spans([(5.0, 8.0)])
    pl.unload()
    assert mp.sources[-1] == "" and not pl.is_playing() and pl.position() == 0.0
    assert not pl._placeholder.isHidden()
    n = mp.played
    pl.play_spans([(5.0, 8.0)])              # nothing loaded: does nothing
    assert mp.played == n and not pl.is_playing()
```

- [ ] **Step 2:** Run `uv run pytest tests/gui/test_review.py -k player -v`. Expected: the new tests FAIL (`playing_changed` missing), the existing ones pass.
- [ ] **Step 3: Implement in `player.py`.** Decisions the tests leave open:
  - One private setter, `_set_playing(on: bool)`, changes the state, emits the signal and enables the button.
  - Playing is True from `play_spans` (including while waiting to load) until the last span or clip ends, end of media, `stop`, `load`, `unload`, or an error or clip failure with nothing left to play. Falling back from an error to generated clips stays "playing".
  - In a preview clip, `stop` computes episode time (`clip position + _preview_offset`) before `_restore_source`, stores it in `_last_pos`, and calls the media player's `stop()`. Otherwise it calls `pause()`.
  - `unload` sets an empty `QUrl()`, `_path = None`, `_last_pos = 0.0` and clears `_source_failed`. It hides the video widget and shows the placeholder; `load` reverses that.
- [ ] **Step 4:** Run `uv run pytest tests/gui/test_review.py -v`. Expected: all PASS.
- [ ] **Step 5:** Commit: `feat: player Stop button, unload and playing state`

### Task 2: Play button on every cut row

**Files:**
- Modify: `src/oped/gui/cut_panel.py`
- Test: `tests/gui/test_review.py`

**Interfaces:**
- Consumes: `player.play_spans(spans)` (existing)
- Produces: `CutPanel.play_cut(index: int) -> None`

- [ ] **Step 1: Write the failing test**

```python
def test_row_play_plays_the_whole_cut_with_current_times(qtbot):
    _p, fp, pn = make_panel(qtbot, [Cut("a", 10, 100), Cut("b", 1300, 1500)], duration=1400)
    row = pn.rows_layout.itemAt(1).widget()
    button = next(b for b in row.findChildren(QPushButton) if b.text() == "▶ Play")
    qtbot.mouseClick(button, Qt.LeftButton)
    assert pn.selected == 1 and fp.spans == [(1300, 1400)]   # clamped to the file
    pn.edit_time(0, "start", "00:20")
    pn.play_cut(0)
    assert pn.selected == 0 and fp.spans == [(20.0, 100)]
    pn.play_cut(9)                                                  # out of range: ignored
    assert fp.spans == [(20.0, 100)]
```

- [ ] **Step 2:** Run `uv run pytest tests/gui/test_review.py -k row_play -v`. Expected: FAIL (no Play button).
- [ ] **Step 3:** Implement `play_cut` and add `▶ Play` as the first button in `_make_row`, before Approve.
- [ ] **Step 4:** Run `uv run pytest tests/gui/test_review.py -v`. Expected: all PASS.
- [ ] **Step 5:** Commit: `feat: play a whole cut from its row`

### Task 3: Stop by Esc, in the confirm window, and on folder change

**Files:**
- Modify: `src/oped/gui/main_window.py`, `tests/conftest.py`, `README.md`
- Test: `tests/gui/test_workers.py`, `tests/gui/test_review.py`

**Interfaces:**
- Consumes: `Player.stop() -> bool` from Task 1
- Produces:
  - `CandidatesDialog(parent, candidates, play, stop)` with `stop_button`, where `stop: Callable[[], bool]`
  - `confirm_candidates(parent, candidates, play, stop)`
  - `FakePlayer.playing: bool`, `FakePlayer.stop() -> bool`, `FakePlayer.unload()`. `play_spans` sets `playing`; `load`, `stop` and `unload` clear it; `unload` sets `loaded = None`.

- [ ] **Step 1: Extend `FakePlayer`**, and add the fourth argument to the `confirm_candidates` stand-ins and the `CandidatesDialog` call in `test_workers.py`.
- [ ] **Step 2: Write the failing tests**

```python
# test_workers.py
def test_candidates_dialog_stop_and_escape(qtbot):
    state = {"playing": True, "stops": 0}
    def stop():
        was, state["playing"] = state["playing"], False
        state["stops"] += 1
        return was
    dlg = CandidatesDialog(None, [(Reference("a", "OP", "OP?", "E1.mkv", 30, 90), 3)], lambda r: None, stop)
    qtbot.addWidget(dlg)
    dlg.show()
    qtbot.mouseClick(dlg.stop_button, Qt.LeftButton)
    assert state["stops"] == 1 and dlg.isVisible()
    state["playing"] = True
    qtbot.keyClick(dlg, Qt.Key_Escape)       # stops the preview only
    assert dlg.isVisible() and not state["playing"]
    qtbot.keyClick(dlg, Qt.Key_Escape)       # nothing playing: cancels
    assert not dlg.isVisible() and dlg.result() == QDialog.Rejected

@pytest.mark.parametrize("answer", [None, []])
def test_closing_the_candidates_window_stops_playback(qtbot, window_with_project, monkeypatch, answer):
    w, p = window_with_project
    assert w.episode_list.currentItem() is None      # the case that kept playing
    ref = Reference("a", "OP", "OP?", "E1.mkv", 30, 90)
    monkeypatch.setattr(main_window, "confirm_candidates",
                        lambda parent, c, play, stop: play(ref) or answer)
    w._on_candidates([(ref, 3)])
    assert w.player.spans == [(30, 90)] and w.player.playing is False

# test_review.py
def test_escape_stops_even_while_busy_and_open_folder_stops(qtbot, window_with_project, tmp_path):
    w, _ = window_with_project
    w.player.play_spans([(1, 2)])
    w._set_busy("Scanning")
    assert w.trigger_shortcut("Esc") and not w.player.playing
    w._set_busy("")
    w.player.play_spans([(1, 2)])
    w.open_folder(tmp_path / "Show S1")
    assert not w.player.playing
```

- [ ] **Step 3:** Run `uv run pytest tests/gui -k "candidates or escape" -v`. Expected: the new tests FAIL.
- [ ] **Step 4: Implement in `main_window.py`.**
  - The dialog's `■ Stop` sits in the bottom button row and is always enabled. Escape is handled in `CandidatesDialog.keyPressEvent`: if `stop()` returns True, accept the event and stay open; otherwise use the default.
  - `_on_candidates` calls `self.player.stop()` as soon as `confirm_candidates` returns, whatever the answer.
  - Add `"Esc"` to the shortcut table and to `_SAFE_WHILE_BUSY`.
  - `open_folder` calls `self.player.stop()` right after its busy check.
- [ ] **Step 5: README.** Add `Esc | Stop playback` to the shortcut table and to the list of keys that work during a scan. In workflow step 4, mention Play on each row and Stop under the video. Under "Known limits", say Play is limited to 10 s when the built-in player cannot open the file.
- [ ] **Step 6:** Run `uv run pytest tests/gui -v`. Expected: all PASS.
- [ ] **Step 7:** Commit: `feat: stop playback with Esc and from the confirm window`

### Task 4: Delete a saved project

**Files:**
- Modify: `src/oped/project.py`
- Test: `tests/test_project.py`

**Interfaces:**
- Produces: `delete_project(folder: Path) -> None`. Removes both saved copies; a missing copy is fine. Raises `OSError` if the folder cannot be reached or a copy cannot be deleted.

- [ ] **Step 1: Write the failing tests**

```python
def test_delete_project_removes_both_copies_and_nothing_else(tmp_path, monkeypatch):
    monkeypatch.setattr(platformdirs, "user_data_dir", lambda app: str(tmp_path / "data"))
    season = tmp_path / "[Sub] Show's 進撃"
    season.mkdir()
    (season / "E1.mkv").write_bytes(b"v")
    other = fallback_path(tmp_path / "Other")
    for p in (local_path(season), fallback_path(season), other):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("{}", encoding="utf-8")
    delete_project(season)
    assert project_path(season) is None
    assert (season / "E1.mkv").read_bytes() == b"v" and other.exists()
    delete_project(season)                    # nothing saved: no error

def test_delete_project_refuses_an_unreachable_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(platformdirs, "user_data_dir", lambda app: str(tmp_path / "data"))
    gone = tmp_path / "unplugged"
    copy = fallback_path(gone)
    copy.parent.mkdir(parents=True)
    copy.write_text("{}", encoding="utf-8")
    with pytest.raises(OSError):
        delete_project(gone)
    assert copy.exists()
```

- [ ] **Step 2:** Run `uv run pytest tests/test_project.py -k delete -v`. Expected: FAIL (import error).
- [ ] **Step 3:** Implement `delete_project`. Check the folder is reachable first, then delete the season-folder copy, then the per-user copy, so the likeliest failure happens before anything is gone.
- [ ] **Step 4:** Run `uv run pytest tests/test_project.py -v`. Expected: all PASS.
- [ ] **Step 5:** Commit: `feat: delete a saved project`

### Task 5: Clear folder button

**Files:**
- Modify: `src/oped/gui/main_window.py`, `README.md`, `CLAUDE.md`
- Test: `tests/gui/test_shell.py`

**Interfaces:**
- Consumes: `delete_project(folder)` (Task 4), `Player.stop()` and `Player.unload()` (Task 1), `FakePlayer` (Task 3)
- Produces: `MainWindow.action_clear`, `MainWindow.clear_folder() -> None`, and `confirm_clear(parent, name: str, counts: tuple[int, int] | None) -> bool`, where `counts` is (cuts, references), or None when the saved project could not be read

Dialog text, with singular forms for 1:

```
Clear "<folder name>"?

This erases 24 saved cuts and 2 marked openings/endings. It cannot be undone.
Your video files are not touched.
```

With `counts=None`, the second paragraph starts "This erases the saved cuts and marked openings/endings, which could not be read."

- [ ] **Step 1: Write the failing tests.** Each patches `main_window.platformdirs.user_data_dir` to a temp dir.

```python
def test_clear_folder_erases_cuts_and_resets(qtbot, window_with_project, monkeypatch):
    w, p = window_with_project
    folder = Path(p.folder)
    p.references = [Reference("r", "OP", "OP 1", "E1.mkv", 0, 90)]
    p.episodes["E1.mkv"].cuts = [Cut("a", 0, 90), Cut("b", 100, 110)]
    w._autosave()
    w.mark_dirty()                             # an autosave is pending
    w.player.play_spans([(0, 90)])
    asked = []
    monkeypatch.setattr(main_window, "confirm_clear", lambda parent, name, counts: asked.append((name, counts)) or True)
    w.action_clear.trigger()
    assert asked == [("Show S1", (2, 1))]
    assert w.project is None and w.season is None and w.episode_list.count() == 0
    assert w.cut_panel.project is None and w.player.loaded is None and not w.player.playing
    assert w.windowTitle() == "OpEd" and w.banner_frame.isHidden()
    assert not w.action_clear.isEnabled() and not w.action_scan.isEnabled() and w.action_open.isEnabled()
    qtbot.wait(main_window.AUTOSAVE_MS + 200)
    w.close()
    assert sorted(f.name for f in folder.iterdir()) == ["E1.mkv", "E2.mkv", "E3.mkv"]
    w.open_folder(folder)
    assert w.project.references == [] and all(not s.cuts for s in w.project.episodes.values())

def test_clear_folder_cancelled_or_busy_changes_nothing(...):
    # confirm_clear -> False: project, saved file and playback are unchanged
    # _set_busy("Scanning"): action_clear is disabled and clear_folder() never asks

def test_clear_folder_failure_keeps_the_folder_open(...):
    # main_window.delete_project raises PermissionError("locked"), one unsaved cut present:
    # w.project is p, "locked" in the banner, and load_project(w.season) contains that cut

def test_clear_folder_on_unreachable_drive_keeps_cuts(...):
    # rename the season folder away, then clear: w.project is p and the banner is shown

def test_clear_folder_with_unreadable_project_passes_no_counts(...):
    # set up as test_unreadable_project_file_is_not_treated_as_corrupt: counts is None

@pytest.mark.parametrize("press,expected", [("Cancel", False), ("Clear folder", True), (None, False)])
def test_confirm_clear_dialog(...):
    # QTimer + activeModalWidget as in test_real_add_cut_dialog; None presses Escape.
    # text has "1 saved cut and 1 marked opening/ending" for counts=(1, 1);
    # the default button is Cancel
```

Write the outlined tests out in full with exactly the assertions in their comments.

- [ ] **Step 2:** Run `uv run pytest tests/gui/test_shell.py -k clear -v`. Expected: FAIL.
- [ ] **Step 3: Implement.** Toolbar order is Open folder, Clear folder, Scan, Approve all high, Export. Enable Clear when `season is not None` and not busy. After confirmation: stop playback, stop the save timer, `delete_project`, then reset. On `OSError`, keep everything, call `_autosave()` if a project is loaded, and set the task notice to `Could not clear <name>: <error>. The folder stays open.`
- [ ] **Step 4:** Run `uv run pytest tests/gui -v`. Expected: all PASS.
- [ ] **Step 5: Docs.** README workflow: a last step describing Clear folder, what it erases and what it leaves. CLAUDE.md: in the GUI bullet, note that `Player` owns Stop so it works while busy; in the `project.py` bullet, note that `delete_project` removes both copies.
- [ ] **Step 6:** Run `uv run pytest` with ffmpeg on PATH. Expected: all pass, none skipped.
- [ ] **Step 7: Check it by eye.** Run `uv run oped` on a scratch folder of generated videos: Play, Stop, Esc, and Clear, including that the last video frame disappears. Report anything that could not be checked on screen.
- [ ] **Step 8:** Commit: `feat: Clear folder erases the saved cuts and closes the season`
