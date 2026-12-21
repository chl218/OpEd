# Faster export: design

Status: approved 2026-12-21.

## Intent

Make exporting faster. Measured on real episodes, decoding the whole trimmed video to
check it took 89% of an AV1 export (102 of 115 s) and 65% of an H.264 one (17 of 26 s).

## Approaches

1. **Check around the cuts only (chosen).** Everything else is stream-copied from the
   source, so the joins and the re-encoded pieces are where smart cut can go wrong.
2. Split the full decode over parallel processes: only about 1.7 times faster.
3. Decode on the graphics card: slower on both files.

## Design

A smart cut is checked by (`cutter._validate`):

- **Decoding** every re-encoded piece in full, and `CHECK_AROUND` (10 s) on each side of
  every piece edge, including the start and end of the video. Overlapping windows are
  merged, so a short video is decoded whole.
- **Frame count**: the output has exactly as many video packets as the source has in the
  kept intervals. This is what notices footage missing from the copied parts.
- **Duration**: within 0.1 s, as before.

Decoding from the middle of a video can give errors that decoding from its start does not
(references to frames before the seek point). So a window with errors, or with frames
missing, is not a verdict: the whole video is then decoded, and that result counts.

A failed check still raises `SmartCutError`, and the user still chooses what to do. OP/ED
clips go through the same code. The progress shares and `work_estimate` are re-measured.

This replaces "`ffmpeg -v error -i out -f null -` must produce empty stderr" in Task 4 of
`docs/superpowers/plans/2026-11-12-oped.md`.

## Found on the way: lost frames

The frame count showed that copied pieces of the AV1 samples lost their last 2 to 4 frames.
The piece ended at a concat `outpoint`, which any track can trigger, and those files store
the audio slightly ahead of the video. Copied pieces now read `READ_PAST` further and end
after an exact number of packets. The keyframe fallback lost frames the same way and now
copies its parts with the same routine.

## Accepted limit

Damage that is already in the source, far from every cut, is no longer noticed on export.

## Not changed

Encoder settings, where the pieces start and end, the audio cut, the final mux, and exporting one
episode at a time.
