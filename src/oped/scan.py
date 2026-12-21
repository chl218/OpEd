"""Project scan: locate confirmed OP/ED references in every episode and propose cuts.

User decisions are sacred. A re-scan replaces only an episode's *proposed*, unedited cuts
that came from a reference; approved, rejected, edited (``Cut.edited``) and hand-added
(``reference_id is None``) cuts are kept, and a new proposal that overlaps (> 50 % of the
shorter interval) an approved, rejected or edited cut of the same reference is skipped.
An episode's cuts are left sorted by start.

An ED match that ends within ``ED_TAIL`` seconds of the end of the file is extended to the
end: what follows is usually black. The reference's own cut is left as the user marked it.

When no single alignment matches (``find_reference`` below WEAK), ``find_variant`` looks
for a different version of the reference (the same music re-edited). Such a match is
proposed at weak confidence at most, with the flag ``<label> match weak (different
version)``, so it is reviewed and never taken by "Approve all high".

Every match then grows past the reference (``grow``, up to ``GROW_MAX`` per edge) while the
episode keeps matching the reference episode's audio, so a reference marked inside the
OP/ED still finds the whole of it elsewhere.

With ``fill`` (``SeasonFeatures.fill_gap``) every proposal, the reference's own cut
included, is then extended to the edge of the black (or silence) around it. The reference
itself keeps the span of the music, which is what is searched for.

Failure handling: if features cannot be built for an episode, or the reference itself is
unusable (its episode is missing from the project, or its span is empty or beyond the
episode), the episode gets the flag ``Scan failed: <reason>``, its existing proposals for
that reference are left untouched, and the scan continues with the other episodes.
"""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Callable, Collection

import numpy as np

from oped.discovery import Season
from oped.fingerprint import FPS, episode_features
from oped.matching import discover_references, find_reference, find_variant, grow
from oped.media import Tools, probe
from oped.project import HIGH, WEAK, Cut, Kind, Project, Reference, new_id
from oped.gaps import fill_gap

FeatureSource = Callable[[str], np.ndarray]
DurationSource = Callable[[str], float]
Fill = Callable[[str, float, float, Kind], tuple[float, float]]

ED_TAIL = 120.0  # an ED ending at most this many seconds before the end runs to the end


class SeasonFeatures:
    """File name -> features, via ``probe`` + ``episode_features``, memoised in memory.
    ``duration(name)`` gives the probed duration from the same probe.

    ``check``, if set, is called several times a second while a file is read, and may raise to
    stop. That must not be an ``Exception``, or ``scan`` takes it for an unreadable episode."""

    def __init__(self, tools: Tools, season: Season, cache_dir: Path | None):
        self._tools, self._cache_dir = tools, cache_dir
        self._paths = {ep.video.name: ep.video for ep in season.episodes}
        self._infos: dict[str, object] = {}
        self._memo: dict[str, np.ndarray] = {}
        self.check: Callable[[], None] | None = None

    def _info(self, name: str):
        if name not in self._infos:
            self._infos[name] = probe(self._tools, self._paths[name])
        return self._infos[name]

    def __call__(self, name: str) -> np.ndarray:
        if name not in self._memo:
            self._memo[name] = episode_features(self._tools, self._info(name), self._cache_dir,
                                                self.check)
        return self._memo[name]

    def duration(self, name: str) -> float:
        return float(self._info(name).duration)

    def fill_gap(self, name: str, start: float, end: float, kind: Kind) -> tuple[float, float]:
        return fill_gap(self._tools, self._info(name), start, end, kind, self.check)


def make_feature_source(tools: Tools, season: Season, cache_dir: Path | None) -> SeasonFeatures:
    return SeasonFeatures(tools, season, cache_dir)


def _overlap_fraction(a0: float, a1: float, b0: float, b1: float) -> float:
    inter = min(a1, b1) - max(a0, b0)
    shorter = min(a1 - a0, b1 - b0)
    return inter / shorter if inter > 0 and shorter > 0 else 0.0


def _reason(exc: Exception) -> str:
    return str(exc.args[0]) if isinstance(exc, KeyError) and exc.args else str(exc)


def variant_flag(label: str) -> str:
    return f"{label} match weak (different version)"


def _ed_end(name: str, end: float, duration: DurationSource | None) -> float:
    """``end``, or the end of the file if at most ``ED_TAIL`` seconds remain after it."""
    if duration is None:
        return end
    try:
        total = float(duration(name))
    except Exception:  # noqa: BLE001 - no duration: keep the match as found
        return end
    return total if end <= total <= end + ED_TAIL else end


def _filled(name: str, cut: Cut, kind: Kind, fill: Fill | None) -> Cut:
    if fill is not None:
        try:
            cut.start, cut.end = fill(name, cut.start, cut.end, kind)
        except Exception:  # noqa: BLE001 - the match is good without it
            pass
    return cut


def scan(project: Project, feats: FeatureSource,
         progress: Callable[[str, float], None] | None = None,
         duration: DurationSource | None = None,
         files: Collection[str] | None = None, fill: Fill | None = None) -> None:
    """Scan every episode, or only ``files``. A reference may be in an episode outside
    ``files``; that episode is read but not changed."""
    refs = [r for r in project.references if r.confirmed]
    kinds = {r.id: r.kind for r in refs}
    ref_cache: dict[str, np.ndarray | Exception] = {}
    feat_cache: dict[str, np.ndarray | Exception] = {}

    def episode_feats(name: str) -> np.ndarray:
        """Features of one episode, fetched at most once per scan (failures included)."""
        if name not in feat_cache:
            try:
                feat_cache[name] = np.asarray(feats(name))
            except Exception as exc:  # noqa: BLE001 - reported as a flag
                feat_cache[name] = exc
        got = feat_cache[name]
        if isinstance(got, Exception):
            raise got
        return got

    def reference_features(ref: Reference) -> np.ndarray:
        if ref.id not in ref_cache:
            try:
                if ref.episode not in project.episodes:
                    raise ValueError(f"reference episode {ref.episode} is not in the project")
                piece = episode_feats(ref.episode)[
                    slice(round(ref.start * FPS), round(ref.end * FPS))]
                if len(piece) == 0:
                    raise ValueError(f"{ref.label} reference is empty or beyond its episode")
                ref_cache[ref.id] = piece
            except Exception as exc:  # noqa: BLE001 - reported as a flag
                ref_cache[ref.id] = exc
        got = ref_cache[ref.id]
        if isinstance(got, Exception):
            raise got
        return got

    names = [n for n in project.episodes if files is None or n in files]
    for i, name in enumerate(names):
        state = project.episodes[name]
        flags: list[str] = []
        proposals: list[Cut] = []
        evaluated: set[str] = set()   # references whose stale proposals may be replaced
        for ref in refs:
            try:
                if ref.episode == name:
                    proposals.append(Cut(new_id(), ref.start, ref.end, "proposed", ref.id, None))
                else:
                    piece = reference_features(ref)
                    ep = episode_feats(name)
                    m = find_reference(piece, ep)
                    if m is None or m.confidence < WEAK:
                        v = find_variant(piece, ep, ref.kind)
                        # a re-edited version is assembled from pieces: at best weak
                        m = None if v is None else replace(v, confidence=min(v.confidence, WEAK))
                        if m is not None:
                            flags.append(variant_flag(ref.label))
                    elif m.confidence < HIGH:
                        flags.append(f"{ref.label} match weak")
                    if m is None:
                        flags.append(f"No {ref.label} found")
                    else:
                        m = grow(m, episode_feats(ref.episode), ref.start, ep)
                        end = _ed_end(name, m.end, duration) if ref.kind == "ED" else m.end
                        proposals.append(
                            Cut(new_id(), m.start, end, "proposed", ref.id, m.confidence))
            except Exception as exc:  # noqa: BLE001
                msg = f"Scan failed: {_reason(exc)}"
                if msg not in flags:
                    flags.append(msg)
                continue
            evaluated.add(ref.id)

        kept = [c for c in state.cuts
                if not (c.status == "proposed" and not c.edited and c.reference_id in evaluated)]
        for c in proposals:
            decided = (k for k in kept if k.reference_id == c.reference_id
                       and (k.status in ("approved", "rejected") or k.edited))
            if any(_overlap_fraction(c.start, c.end, k.start, k.end) > 0.5 for k in decided):
                continue
            kept.append(_filled(name, c, kinds[c.reference_id], fill))
        kept.sort(key=lambda c: (c.start, c.end))
        state.cuts = kept
        state.flags = flags
        state.scanned = True
        if progress is not None:
            progress(name, (i + 1) / len(names))


def reference_candidates(project: Project, feats: FeatureSource,
                         check: Callable[[], None] | None = None) -> list[tuple[Reference, int]]:
    """Unconfirmed references found by ``discover_references``, each with its support
    (how many episodes contain it). The project is not modified. ``check`` may raise to stop."""
    features = {name: feats(name) for name in project.episodes}
    return [(Reference(new_id(), c.kind, f"{c.kind}?", c.episode, c.start, c.end, confirmed=False),
             c.support)
            for c in discover_references(features, check=check)]


def propose_references(project: Project, feats: FeatureSource) -> list[Reference]:
    """Append unconfirmed references found by ``discover_references``; return the new ones."""
    new = [ref for ref, _support in reference_candidates(project, feats)]
    project.references.extend(new)
    return new
