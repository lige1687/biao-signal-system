"""The question must work even if there are NO answer files."""

import hashlib
import json

import pytest

from lei_signal.research import monthly_replay_practice as module


def put(path, js):
    raw = json.dumps(js).encode()
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def setup_exercise(root, monkeypatch, *, key="CN-2020-04", with_forecasts=True):
    def record(stage, data):
        return put(root / stage / (key + ".json"), dict(stage=stage, key=key, body=data))

    hashes = {}
    hashes["facts"] = record(
        "facts",
        dict(
            as_of="2020-04-01",
            gap=-0.1,
            change20=0.0123,
            downside_percentile=0.9,
            quotes=[0, 1, 1],
            economy=None,
            bulletin=None,
        ),
    )
    if with_forecasts:
        projected = {k: dict(market=0.23, news=None, both=None) for k in module.QUESTIONS}
        projected["loss3"].update(n=40, events=11, comparable=None)
        hashes["forecast"] = record("forecast", projected)
        repeat = record("repeat", dict(repeat=None, equivalent=None))
        monkeypatch.setitem(
            module.INDEXES, "sensitivity", put(root / "sensitivity.json", {key: repeat})
        )
        hashes["outcome"] = record("outcome", {k: None for k in module.QUESTIONS})
    index = put(root / "index.json", dict(study=module.STUDY, cases={key: hashes}))
    monkeypatch.setitem(module.INDEXES, "index", index)


def test_no_identity_or_other_records_needed(tmp_path, monkeypatch):
    setup_exercise(tmp_path, monkeypatch, with_forecasts=False)
    hidden = module.exercise(tmp_path, "CN", "2020-04")
    assert all(x not in hidden for x in ("沪深", "2020", "1.23", "只看行情", "对照随后行情"))
    named = module.exercise(tmp_path, "CN", "2020-04", "facts")
    assert "1.23%" in named and "缺少" in named and "23%" not in named.split("缺少")[-1]
    assert "只看行情" not in named


def test_materials_cannot_touch_forecasts_or_endpoints(tmp_path, monkeypatch):
    setup_exercise(tmp_path, monkeypatch)
    old = module.Path.read_bytes
    reads = []

    def traced(path):
        reads.append(path.relative_to(tmp_path).parts[0])
        return old(path)

    monkeypatch.setattr(module.Path, "read_bytes", traced)
    for name in ("facts", "blind", "forecast", "outcome"):
        reads.clear()
        text = module.exercise(tmp_path, "CN", "2020-04", name)
        if name in ("facts", "blind"):
            assert reads == ["index.json", "facts"]
        else:
            assert ("outcome" in reads) == (name == "outcome")
            assert "合看判断" in text and "合看 未知" in text
            assert ("尚不足期" in text) == (name == "outcome")


def test_changed_future_does_not_affect_current_materials(tmp_path, monkeypatch):
    setup_exercise(tmp_path, monkeypatch)
    before = module.exercise(tmp_path, "CN", "2020-04", "forecast")
    (tmp_path / "outcome" / "CN-2020-04.json").write_text("not a result")
    assert before == module.exercise(tmp_path, "CN", "2020-04", "forecast")
    with pytest.raises(ValueError, match="内容已有变化"):
        module.exercise(tmp_path, "CN", "2020-04", "outcome")
    (tmp_path / "index.json").write_text("{}")
    with pytest.raises(ValueError, match="目录有变化"):
        module.exercise(tmp_path, "CN", "2020-04")


@pytest.mark.parametrize(
    "market,month,stage",
    [
        ("../US", "2019-09", "blind"),
        ("CN", "2022-1", "facts"),
        ("US", "2022-01", "all"),
        ("CN", "2020-13", "blind"),
        ("CN", "2020-04/../../", "blind"),
        ("US", "2025-01", "outcome"),
    ],
)
def test_fail_closed(tmp_path, monkeypatch, market, month, stage):
    setup_exercise(tmp_path, monkeypatch)
    with pytest.raises(ValueError):
        module.exercise(tmp_path, market, month, stage)
