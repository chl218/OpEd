"""Scan real episodes against hand-checked OP/ED times (local only, opt-in).

The episodes are copyrighted, so they live in the git-ignored ``samples/`` folder (or the
folder named by ``OPED_SAMPLES``) and never in the repo or CI. Each subfolder is one
season and holds the videos plus ``expected_cuts.txt``, one line per episode::

    <video stem>    - OP: 0:04:10-0:05:51, ED: 0:44:44-0:45:32

The season's second episode (natural order) is the confirmed reference: a first episode is
often an atypical pilot. Run with ``uv run pytest -m samples``; without the files these
tests skip.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from oped.discovery import discover, natural_key
from oped.project import EpisodeState, Project, Reference
from oped.scan import ED_TAIL, make_feature_source, reference_candidates, scan

pytestmark = pytest.mark.samples

SAMPLES = Path(os.environ.get("OPED_SAMPLES", Path(__file__).resolve().parents[1] / "samples"))
TOL = 1.5  # expected times are whole seconds

_SPAN = r"(\d+):(\d\d):(\d\d)-(\d+):(\d\d):(\d\d)"
_LINE = re.compile(rf"^(?P<stem>.+?)\s+-\s+OP:\s*{_SPAN},\s*ED:\s*{_SPAN}\s*$")


def _seconds(h, m, s) -> float:
    return int(h) * 3600 + int(m) * 60 + int(s)


def _expected(folder: Path) -> dict[str, dict[str, tuple[float, float]]]:
    out = {}
    for line in (folder / "expected_cuts.txt").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        m = _LINE.match(line)
        assert m, f"unreadable line in {folder.name}/expected_cuts.txt: {line!r}"
        g = m.groups()[1:]
        out[m["stem"].strip() + ".mkv"] = {
            "OP": (_seconds(*g[0:3]), _seconds(*g[3:6])),
            "ED": (_seconds(*g[6:9]), _seconds(*g[9:12])),
        }
    return dict(sorted(out.items(), key=lambda kv: natural_key(kv[0])))


SEASONS = {d.name: _expected(d) for d in sorted(SAMPLES.glob("*/"))
           if (d / "expected_cuts.txt").is_file()} if SAMPLES.is_dir() else {}


def _reference(season: str) -> str:
    names = list(SEASONS[season])
    return names[1] if len(names) > 1 else names[0]


# Cuts no other episode's reference can find: music that occurs only once in the season
# (checked: no 6 s piece of it matches anywhere, in any key or tempo). Mark them by hand.
UNIQUE = {
    ("samples2", "Numb3rs.S01E01.", "OP"): "the pilot's opening music is unique to it",
}


def _unique(season: str, name: str, kind: str) -> str | None:
    return next((why for (s, prefix, k), why in UNIQUE.items()
                 if s == season and k == kind and name.startswith(prefix)), None)


_SEASON_IDS = list(SEASONS) or ["none"]
_TARGETS = [pytest.param(s, n, k, marks=[pytest.mark.xfail(reason=why, strict=True)]
                         if (why := _unique(s, n, k)) else [])
            for s, exp in SEASONS.items() for n in exp if n != _reference(s)
            for k in ("OP", "ED")] or [("none", "none", "OP")]


class _Season:
    def __init__(self, tools, name: str, cache: Path):
        if name not in SEASONS:
            pytest.skip(f"no sample seasons in {SAMPLES}")
        self.folder = SAMPLES / name
        self.expected = SEASONS[name]
        missing = [n for n in self.expected if not (self.folder / n).is_file()]
        if missing:
            pytest.skip(f"{name}: sample episodes missing: {missing}")
        self.reference = _reference(name)
        self.feats = make_feature_source(tools, discover(self.folder), cache)
        self._scanned: Project | None = None

    def project(self) -> Project:
        return Project(self.folder, [], {n: EpisodeState(n) for n in self.expected})

    def scanned(self) -> Project:
        if self._scanned is None:
            p = self.project()
            for kind in ("OP", "ED"):
                start, end = self.expected[self.reference][kind]
                p.references.append(
                    Reference(kind.lower(), kind, kind, self.reference, start, end, True))
            scan(p, self.feats, duration=self.feats.duration)
            self._scanned = p
        return self._scanned

    def expected_span(self, name: str, kind: str) -> tuple[float, float]:
        start, end = self.expected[name][kind]
        if kind == "ED" and name != self.reference and self.feats.duration(name) - end <= ED_TAIL:
            end = self.feats.duration(name)  # the scan runs an ED near the end to the end
        return start, end


@pytest.fixture(scope="session")
def seasons(tools, request):
    cache = request.config.cache.mkdir("oped-fingerprints")
    made: dict[str, _Season] = {}

    def get(name: str) -> _Season:
        if name not in made:
            made[name] = _Season(tools, name, cache)
        return made[name]

    return get


@pytest.mark.parametrize("season,name,kind", _TARGETS)
def test_scan_finds_op_and_ed(seasons, season, name, kind):
    s = seasons(season)
    state = s.scanned().episodes[name]
    cuts = [c for c in state.cuts if c.reference_id == kind.lower()]
    assert len(cuts) == 1, f"{kind}: cuts {cuts}, flags {state.flags}"
    (c,) = cuts
    want = s.expected_span(name, kind)
    assert (c.start, c.end) == pytest.approx(want, abs=TOL), \
        f"{kind} found {c.start:.1f}-{c.end:.1f}, expected {want[0]:.1f}-{want[1]:.1f}"
    assert c.status == "proposed" and c.confidence is not None


@pytest.mark.parametrize("season", _SEASON_IDS)
def test_reference_episode_keeps_its_marked_spans(seasons, season):
    s = seasons(season)
    state = s.scanned().episodes[s.reference]
    assert sorted((c.start, c.end) for c in state.cuts) == sorted(s.expected[s.reference].values())
    assert state.flags == []


@pytest.mark.parametrize("kind", ["OP", "ED"])
@pytest.mark.parametrize("season", _SEASON_IDS)
def test_discovery_without_references_finds_op_and_ed(seasons, season, kind):
    s = seasons(season)
    cands = [ref for ref, _support in reference_candidates(s.project(), s.feats) if ref.kind == kind]
    hits = [r for r in cands
            if r.start == pytest.approx(s.expected[r.episode][kind][0], abs=TOL * 2)
            and r.end == pytest.approx(s.expected[r.episode][kind][1], abs=TOL * 2)]
    assert hits, f"{kind} candidates: {[(r.episode, round(r.start, 1), round(r.end, 1)) for r in cands]}"
