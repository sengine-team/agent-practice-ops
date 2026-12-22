"""Report reuse must preserve current evidence and live review counts."""

import json

from agent_ops import briefs
from agent_ops import division_status_cli as cli
from agent_ops import review_backpressure as review
from agent_ops.division_status_cache import DisplayCache


def test_incremental_report(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    folder = tmp_path / "briefs"
    folder.mkdir()
    seen = []
    original = cli._brief_labels

    def tracked(path, evidence):
        seen.append(path.name)
        return original(path, evidence)

    monkeypatch.setattr(cli, "_brief_labels", tracked)

    def report():
        seen.clear()
        cache = DisplayCache(tmp_path)
        result = cli.collect_briefs(tmp_path, briefs.work_evidence(tmp_path), cache)
        cache.publish()
        return result["open"]

    for name in ("a", "b"):
        (folder / f"{name}.json").write_text(
            json.dumps(
                [
                    {
                        "id": name,
                        "title": name,
                        "division": name,
                        "summary": "private text",
                        "resolved": None,
                    }
                ]
            )
        )
    first = report()
    assert set(first) == {"a", "b"}
    assert report() == first
    assert not seen
    (folder / "a.json").write_text("[]")
    assert report() == {"b": first["b"]}
    assert seen == ["a.json"]
    cache = DisplayCache(tmp_path)
    assert "private text" not in cache.path.read_text()
    cache.path.write_text("{")
    assert report() == {"b": first["b"]}
    assert "b.json" in seen
    (folder / "b.json").unlink()
    assert report() == {}


def test_counts_match_individual_reads(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    names = ["a", "b"]
    (tmp_path / "briefs.json").write_text(
        json.dumps(
            [
                {"id": name, "division": name, "severity": "review", "resolved": None}
                for name in names
            ]
        )
    )
    assert review.review_snapshot(names, tmp_path, 123, []) == {
        name: review.count_pending_review(
            name, state_dir=tmp_path, now=123, live_agents=[]
        )
        for name in names
    }


def test_mirror_changes_with_handoff_queue(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setattr(cli.divisions, "load_divisions", dict)
    inbox = tmp_path / "handoffs/inbox"
    inbox.mkdir(parents=True)
    row = {"division": "a", "done": None, "id": "mirror", "message": "- h1: pending"}
    (inbox / "a.json").write_text(json.dumps([row]))

    def read():
        cache = DisplayCache(tmp_path)
        result = cli.collect_handoffs(tmp_path, cache)
        cache.publish()
        return result["a"]

    first = read()
    assert read() == first
    (tmp_path / "handoffs.json").write_text(json.dumps([{**row, "id": "h1"}]))
    assert len(read()) == 1
    assert "h1" in read()[0]
    (tmp_path / "handoffs.json").unlink()
    assert read() == first
