import functools
from pathlib import Path

import numpy as np
import pytest

import oped.scan as scan_mod
from fixtures import episode, episode_with, make_color_video
from oped.discovery import discover
from oped.fingerprint import features_from_pcm
from oped.matching import Match
from oped.project import Cut, EpisodeState, Project, Reference, confidence_level
from oped.scan import ED_TAIL, make_feature_source, propose_references, scan

TOTAL = 200


@functools.lru_cache(maxsize=None)
def ep_feats(op_at=None, seed=0, **kw):
    return features_from_pcm(episode(op_at, total=TOTAL, seed=seed, **kw))


@functools.lru_cache(maxsize=None)
def ed_feats(op_at, ed_at, seed):
    return features_from_pcm(episode_with(op_at, ed_at, seed, total=400))


def project_with(names):
    return Project(Path("."), [], {n: EpisodeState(n) for n in names})


def test_scan_proposes_flags_and_respects_decisions():
    p = project_with(["E1.mkv", "E2.mkv", "E3.mkv"])
    fs = {"E1.mkv": ep_feats(None), "E2.mkv": ep_feats(90, 1), "E3.mkv": ep_feats(100, 2)}
    p.references.append(Reference("r", "OP", "OP 1", "E2.mkv", 90, 150))
    p.episodes["E3.mkv"].cuts.append(Cut("keep", 100, 160, "rejected", "r", 0.9))
    scan(p, fs.__getitem__)
    assert p.episodes["E1.mkv"].cuts == [] and "No OP 1 found" in p.episodes["E1.mkv"].flags
    (c2,) = p.episodes["E2.mkv"].cuts
    assert (c2.start, c2.end, c2.confidence, c2.status) == (90, 150, None, "proposed")
    assert [c.id for c in p.episodes["E3.mkv"].cuts] == ["keep"]
    assert all(s.scanned for s in p.episodes.values())


def test_unconfirmed_references_are_ignored():
    p = project_with(["E1.mkv"])
    p.references.append(Reference("r", "OP", "OP?", "E1.mkv", 0, 60, confirmed=False))
    scan(p, lambda f: ep_feats(0))
    assert p.episodes["E1.mkv"].cuts == []


def _three():
    p = project_with(["E1.mkv", "E2.mkv", "E3.mkv"])
    p.references.append(Reference("r", "OP", "OP 1", "E1.mkv", 90, 150))
    fs = {"E1.mkv": ep_feats(90, 1), "E2.mkv": ep_feats(40, 2), "E3.mkv": ep_feats(None, 3)}
    return p, fs


def _snapshot(p):
    return {n: ([(c.start, c.end, c.confidence) for c in s.cuts], list(s.flags))
            for n, s in p.episodes.items()}


def test_matched_episode_gets_proposed_cut_with_confidence():
    p, fs = _three()
    scan(p, fs.__getitem__)
    (c,) = p.episodes["E2.mkv"].cuts
    assert (c.status, c.reference_id) == ("proposed", "r")
    assert c.start == pytest.approx(40, abs=0.5) and c.end == pytest.approx(100, abs=0.5)
    assert c.confidence >= 0.85 and p.episodes["E2.mkv"].flags == []
    assert p.episodes["E3.mkv"].flags == ["No OP 1 found"]


def test_rescan_is_idempotent():
    p, fs = _three()
    scan(p, fs.__getitem__)
    first = _snapshot(p)
    scan(p, fs.__getitem__)
    assert _snapshot(p) == first


def test_hand_added_and_approved_cuts_survive_and_block_duplicates():
    p, fs = _three()
    p.episodes["E2.mkv"].cuts += [
        Cut("hand", 10, 20, "proposed", None, None),
        Cut("ok", 41, 101, "approved", "r", 0.9),
    ]
    scan(p, fs.__getitem__)
    assert [c.id for c in p.episodes["E2.mkv"].cuts] == ["hand", "ok"]


def test_stale_proposal_removed_when_reference_no_longer_found():
    p, fs = _three()
    p.episodes["E3.mkv"].cuts.append(Cut("stale", 5, 10, "proposed", "r", 0.9))
    scan(p, fs.__getitem__)
    assert p.episodes["E3.mkv"].cuts == []


def test_flags_not_accumulated():
    p, fs = _three()
    scan(p, fs.__getitem__)
    scan(p, fs.__getitem__)
    assert p.episodes["E3.mkv"].flags == ["No OP 1 found"]


def test_weak_match_flagged(monkeypatch):
    p, fs = _three()
    monkeypatch.setattr(scan_mod, "find_reference", lambda r, e: Match(40, 100, 0.7))
    scan(p, fs.__getitem__)
    (c,) = p.episodes["E2.mkv"].cuts
    assert c.confidence == 0.7 and "OP 1 match weak" in p.episodes["E2.mkv"].flags


def test_below_weak_is_no_match(monkeypatch):
    p, fs = _three()
    monkeypatch.setattr(scan_mod, "find_reference", lambda r, e: Match(40, 100, 0.5))
    monkeypatch.setattr(scan_mod, "find_variant", lambda r, e, kind: None)
    scan(p, fs.__getitem__)
    assert p.episodes["E2.mkv"].cuts == [] and "No OP 1 found" in p.episodes["E2.mkv"].flags


def test_reference_episode_not_in_project():
    p = project_with(["E2.mkv"])
    p.references.append(Reference("r", "OP", "OP 1", "gone.mkv", 90, 150))
    scan(p, {"E2.mkv": ep_feats(40, 2)}.__getitem__)
    st = p.episodes["E2.mkv"]
    assert st.cuts == [] and st.flags[0].startswith("Scan failed") and st.scanned


def test_feature_failure_flags_episode_and_continues():
    p, fs = _three()

    def src(f):
        if f == "E2.mkv":
            raise RuntimeError("boom")
        return fs[f]

    scan(p, src)
    assert p.episodes["E2.mkv"].flags == ["Scan failed: boom"]
    assert p.episodes["E2.mkv"].cuts == []
    assert p.episodes["E3.mkv"].flags == ["No OP 1 found"] and p.episodes["E3.mkv"].scanned


def test_reference_beyond_features_is_guarded():
    p, fs = _three()
    p.references[0].start, p.references[0].end = 5000, 5060
    scan(p, fs.__getitem__)
    assert p.episodes["E2.mkv"].flags[0].startswith("Scan failed")


def test_progress_callback():
    p, fs = _three()
    calls = []
    scan(p, fs.__getitem__, lambda f, x: calls.append((f, x)))
    assert [f for f, _ in calls] == ["E1.mkv", "E2.mkv", "E3.mkv"]
    assert calls[-1][1] == pytest.approx(1.0)
    assert all(0 <= x <= 1 for _, x in calls)


def test_propose_references_appends_unconfirmed():
    p = project_with(["E1.mkv", "E2.mkv", "E3.mkv"])
    fs = {"E1.mkv": ed_feats(30, 320, 1), "E2.mkv": ed_feats(50, 300, 2),
          "E3.mkv": ed_feats(40, 330, 3)}
    new = propose_references(p, fs.__getitem__)
    assert {r.kind for r in new} == {"OP", "ED"}
    assert p.references == new and all(not r.confirmed for r in new)
    assert all(r.label == f"{r.kind}?" for r in new)
    assert len({r.id for r in new}) == len(new)


def test_reference_candidates_report_support_without_mutating():
    from oped.scan import reference_candidates

    p = project_with(["E1.mkv", "E2.mkv", "E3.mkv"])
    fs = {"E1.mkv": ed_feats(30, 320, 1), "E2.mkv": ed_feats(50, 300, 2),
          "E3.mkv": ed_feats(40, 330, 3)}
    cands = reference_candidates(p, fs.__getitem__)
    assert {r.kind for r, _ in cands} == {"OP", "ED"}
    assert all(2 <= s <= 3 for _, s in cands) and all(not r.confirmed for r, _ in cands)
    assert p.references == []


def test_make_feature_source_memoises(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(scan_mod, "probe", lambda tools, path: ("info", Path(path).name))
    monkeypatch.setattr(scan_mod, "episode_features",
                        lambda tools, info, cache, check=None: calls.append(info) or np.zeros((3, 12)))

    class Ep:
        def __init__(self, n):
            self.video = tmp_path / n

    class S:
        episodes = [Ep("a.mkv"), Ep("b.mkv")]

    src = make_feature_source("tools", S(), tmp_path / "cache")
    src("a.mkv")
    src("a.mkv")
    src("b.mkv")
    assert len(calls) == 2
    with pytest.raises(KeyError):
        src("nope.mkv")


def _two_refs():
    p, fs = _three()
    p.references.append(Reference("r2", "OP", "OP 2", "E1.mkv", 90, 150))
    return p, fs


def test_failed_episode_one_flag_and_one_fetch_with_two_references():
    p, fs = _two_refs()
    calls = []

    def src(f):
        calls.append(f)
        if f == "E2.mkv":
            raise RuntimeError("boom")
        return fs[f]

    scan(p, src)
    assert p.episodes["E2.mkv"].flags == ["Scan failed: boom"]
    assert calls.count("E2.mkv") == 1


def test_two_references_to_missing_episode_no_duplicate_flags():
    p, fs = _three()
    p.references[:] = [Reference("a", "OP", "OP 1", "gone.mkv", 0, 60),
                       Reference("b", "ED", "ED 1", "gone.mkv", 100, 160)]
    scan(p, fs.__getitem__)
    for n in ("E1.mkv", "E2.mkv", "E3.mkv"):
        assert len(p.episodes[n].flags) == len(set(p.episodes[n].flags)) == 1


def test_failed_reference_leaves_other_reference_and_old_proposals_alone():
    p, fs = _three()
    p.references.append(Reference("bad", "ED", "ED 1", "gone.mkv", 0, 60))
    p.episodes["E2.mkv"].cuts.append(Cut("old", 150, 190, "proposed", "bad", 0.9))
    scan(p, fs.__getitem__)
    ids = {c.id: c for c in p.episodes["E2.mkv"].cuts}
    assert "old" in ids
    (good,) = [c for c in ids.values() if c.reference_id == "r"]
    assert good.start == pytest.approx(40, abs=0.5)
    assert any(f.startswith("Scan failed") for f in p.episodes["E2.mkv"].flags)


def test_edited_proposal_survives_rescan_without_duplicate():
    """M2: an edge edit on a proposal is a user decision; a re-scan keeps it as is."""
    p, fs = _three()
    scan(p, fs.__getitem__)
    (c,) = p.episodes["E2.mkv"].cuts
    c.start, c.edited = c.start + 1.0, True
    edited = (c.id, c.start, c.end)
    scan(p, fs.__getitem__)
    assert [(k.id, k.start, k.end) for k in p.episodes["E2.mkv"].cuts] == [edited]
    assert p.episodes["E2.mkv"].cuts[0].status == "proposed"


def test_rescan_sorts_cuts_by_start():
    p, fs = _three()
    p.episodes["E2.mkv"].cuts.append(Cut("hand", 150, 160, "proposed"))
    scan(p, fs.__getitem__)
    starts = [c.start for c in p.episodes["E2.mkv"].cuts]
    assert len(starts) == 2 and starts == sorted(starts)


# ---- an ED that ends near the end of the file runs to the end ----
def _ed_project(kind="ED"):
    p, fs = _three()
    p.references[:] = [Reference("e", kind, kind, "E1.mkv", 90, 150)]
    return p, fs


@pytest.mark.parametrize("kind,duration,expected_end", [
    ("ED", 2736.3, 2736.3),             # 5 s of black after the ED: swallowed
    ("ED", 2731.3 + ED_TAIL, 2731.3 + ED_TAIL),  # exactly at the limit
    ("ED", 2731.4 + ED_TAIL, 2731.3),   # just past the limit: left as matched
    ("OP", 2736.3, 2731.3),             # only an ED is extended
])
def test_ed_near_file_end_extends_to_the_end(monkeypatch, kind, duration, expected_end):
    p, fs = _ed_project(kind)
    monkeypatch.setattr(scan_mod, "find_reference", lambda r, e: Match(2686.8, 2731.3, 0.95))
    scan(p, fs.__getitem__, duration={"E2.mkv": duration, "E3.mkv": duration}.__getitem__)
    (c,) = p.episodes["E2.mkv"].cuts
    assert (c.start, c.end) == pytest.approx((2686.8, expected_end))
    assert not c.edited


def test_ed_not_extended_without_durations(monkeypatch):
    p, fs = _ed_project()
    monkeypatch.setattr(scan_mod, "find_reference", lambda r, e: Match(2686.8, 2731.3, 0.95))
    scan(p, fs.__getitem__)
    assert p.episodes["E2.mkv"].cuts[0].end == pytest.approx(2731.3)


def test_reference_own_ed_cut_is_left_as_marked():
    p, fs = _ed_project()
    scan(p, fs.__getitem__, duration=lambda name: 152.0)
    (c,) = p.episodes["E1.mkv"].cuts
    assert (c.start, c.end) == (90, 150)


def test_make_feature_source_reports_probed_duration(monkeypatch, tmp_path):
    class Info:
        duration = 2736.321

    probes = []
    monkeypatch.setattr(scan_mod, "probe", lambda tools, path: probes.append(path) or Info())
    monkeypatch.setattr(scan_mod, "episode_features", lambda tools, info, cache, check=None: np.zeros((3, 12)))

    class Ep:
        video = tmp_path / "a.mkv"

    class S:
        episodes = [Ep()]

    src = make_feature_source("tools", S(), None)
    src("a.mkv")
    assert src.duration("a.mkv") == 2736.321
    assert len(probes) == 1  # one probe serves both


# ---- a different version (re-edited OP/ED) is proposed as weak and flagged ----
def test_variant_match_is_proposed_weak_and_flagged(monkeypatch):
    p, fs = _ed_project()
    monkeypatch.setattr(scan_mod, "find_reference", lambda r, e: Match(996.4, 1015.1, 0.64))
    monkeypatch.setattr(scan_mod, "find_variant", lambda r, e, kind: Match(5419.2, 5478.5, 0.90))
    scan(p, fs.__getitem__, duration=lambda name: 5482.9)
    (c,) = p.episodes["E2.mkv"].cuts
    assert (c.start, c.end) == pytest.approx((5419.2, 5482.9))  # and the ED runs to the end
    assert confidence_level(c.confidence) == "weak"
    assert p.episodes["E2.mkv"].flags == ["ED match weak (different version)"]


def test_variant_search_only_when_the_full_match_fails(monkeypatch):
    p, fs = _ed_project()
    calls = []
    monkeypatch.setattr(scan_mod, "find_reference", lambda r, e: Match(100, 160, 0.95))
    monkeypatch.setattr(scan_mod, "find_variant", lambda r, e, kind: calls.append(kind))
    scan(p, fs.__getitem__)
    assert calls == []


def test_no_variant_either_is_no_match(monkeypatch):
    p, fs = _ed_project()
    monkeypatch.setattr(scan_mod, "find_reference", lambda r, e: None)
    monkeypatch.setattr(scan_mod, "find_variant", lambda r, e, kind: None)
    scan(p, fs.__getitem__)
    assert p.episodes["E2.mkv"].cuts == [] and p.episodes["E2.mkv"].flags == ["No ED found"]


# ---- a match grows past the reference while it keeps matching the reference episode ----
def test_proposal_grows_past_a_short_reference():
    p = project_with(["E1.mkv", "E2.mkv"])
    fs = {"E1.mkv": ep_feats(90, 1), "E2.mkv": ep_feats(40, 2)}   # the 60 s OP in both
    p.references.append(Reference("r", "OP", "OP", "E1.mkv", 100, 130))  # 30 s of it
    scan(p, fs.__getitem__)
    (c,) = p.episodes["E2.mkv"].cuts
    assert (c.start, c.end) == pytest.approx((40, 100), abs=0.5)
    (own,) = p.episodes["E1.mkv"].cuts
    assert (own.start, own.end) == (100, 130)      # the reference's own cut stays as marked


def test_scan_limited_to_some_files_leaves_the_others_alone():
    p, fs = _three()
    p.episodes["E3.mkv"].cuts = [Cut("old", 1, 2, "proposed", "r", 0.9)]
    fetched, seen = [], []

    def feats(name):
        fetched.append(name)
        return fs[name]

    scan(p, feats, lambda n, x: seen.append((n, x)), files=["E2.mkv"])
    assert len(p.episodes["E2.mkv"].cuts) == 1 and p.episodes["E2.mkv"].scanned  # reference is in E1
    assert p.episodes["E1.mkv"].cuts == [] and not p.episodes["E1.mkv"].scanned
    assert [c.id for c in p.episodes["E3.mkv"].cuts] == ["old"]
    assert "E3.mkv" not in fetched and seen == [("E2.mkv", 1.0)]

def test_scan_fills_the_gaps_around_what_it_proposes():
    p, fs = _three()
    asked = []

    def fill(name, start, end, kind):
        asked.append((name, kind))
        return start - 4, end + 1

    scan(p, fs.__getitem__, fill=fill)
    (own,), (found,) = p.episodes["E1.mkv"].cuts, p.episodes["E2.mkv"].cuts
    assert (own.start, own.end) == (86, 151)
    assert (found.start, found.end) == pytest.approx((36, 101), abs=0.5)
    (ref,) = p.references
    assert (ref.start, ref.end) == (90, 150)  # still just the music, which is what is searched for
    assert asked == [("E1.mkv", "OP"), ("E2.mkv", "OP")]


def test_scan_fill_leaves_the_users_cuts_alone():
    p, fs = _three()
    p.episodes["E1.mkv"].cuts = [Cut("own", 90, 150, "proposed", "r", edited=True)]
    p.episodes["E2.mkv"].cuts = [Cut("yes", 40, 100, "approved", "r", 0.9)]
    scan(p, fs.__getitem__, fill=lambda name, start, end, kind: (start - 4, end + 1))
    assert [(c.id, c.start, c.end) for n in ("E1.mkv", "E2.mkv") for c in p.episodes[n].cuts] == [
        ("own", 90, 150), ("yes", 40, 100)]


def test_scan_keeps_the_match_when_the_gaps_cannot_be_read():
    p, fs = _three()

    def broken(*a):
        raise OSError("gone")

    scan(p, fs.__getitem__, fill=broken)
    assert len(p.episodes["E2.mkv"].cuts) == 1 and p.episodes["E2.mkv"].flags == []


class Stop(BaseException):
    """Like the GUI's ``Cancelled``: not an ``Exception``, which would become a flag."""


def test_a_stop_inside_an_episode_keeps_the_finished_ones():
    p = project_with(["E1.mkv", "E2.mkv", "E3.mkv"])
    p.references.append(Reference("r", "OP", "OP 1", "E1.mkv", 1, 5))

    def feats(name):
        if name == "E2.mkv":
            raise Stop
        return np.zeros((100, 12), np.float32)

    with pytest.raises(Stop):
        scan(p, feats)
    assert [st.scanned for st in p.episodes.values()] == [True, False, False]
    assert p.episodes["E2.mkv"].flags == [] and p.episodes["E2.mkv"].cuts == []


def test_season_features_can_be_stopped_while_decoding(tools, tmp_path):
    make_color_video(tools, tmp_path / "E1.mkv", [("red", 5)])
    feats = make_feature_source(tools, discover(tmp_path), None)

    def stop():
        raise Stop

    feats.check = stop
    with pytest.raises(Stop):
        feats("E1.mkv")
    feats.check = lambda: None
    assert len(feats("E1.mkv")) == pytest.approx(50, abs=2)  # nothing half-done was remembered
    feats.check = stop
    with pytest.raises(Stop):
        feats.fill_gap("E1.mkv", 1, 3, "OP")
