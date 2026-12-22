import pytest
from experiments.m61.audit import catalog
from experiments.m62.snapshot import project
from experiments.m62 import protocol as base
from experiments.m62.test_slate import ranking
from . import study, protocol


@pytest.fixture
def trial(tmp_path):
    base.write(
        tmp_path / "catalog.json", list(project(list(catalog().values())).values())
    )
    return tmp_path


def test_frozen(trial):
    cfg = dict(folder=trial)
    with pytest.raises(ValueError):
        protocol.freeze_trial(dict(cfg, delta_pp=0))
    m = protocol.freeze_trial(cfg)
    assert "experiments/m62r/grade.py" in m["files"]
    assert m["protocol"]["delta_pp"] == 5
    m["protocol"]["delta_pp"] = 4
    base.write(trial / "manifest.json", m)
    with pytest.raises(ValueError):
        protocol.verify(trial)


@pytest.mark.asyncio
async def test_round_trip(trial, monkeypatch):
    async def lookup(q):
        return dict(ranking(), version=base.VERSION)

    async def respond(*args):
        return dict(content="A"), dict(
            finish_reason="stop", prompt_tokens=101, completion_tokens=1
        )

    monkeypatch.setattr(study.pr, "lookup", lookup)
    monkeypatch.setattr(study.selector.shop, "complete", respond)
    lock = protocol.freeze_trial(dict(folder=trial))
    with base.environment():
        await study.collect(trial, "pilot", lock)
        report = await study.audit(trial, "pilot", lock)
        assert report["tasks"] == 10
        log = trial / "pilot" / "runs.jsonl"
        rows = log.read_text().splitlines()
        row = base.decode(rows[0])
        for bad in (
            rows[1:],
            rows + [rows[0]],
            rows[:1] + rows[:-1],
            [base.encode(dict(row, manifest="0" * 64))] + rows[1:],
        ):
            log.write_text("\n".join(bad) + "\n")
            with pytest.raises(ValueError):
                await study.audit(trial, "pilot", lock)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "reply", "expected"),
    [
        ("stop", "A,B", "blocked"),
        ("stop", "", "blocked"),
        ("stop", "Z", "blocked"),
        ("length", "A", "length"),
        ("unavailable", None, "unavailable"),
        ("timeout", None, "timeout"),
    ],
)
async def test_invoked_model_never_falls_back(status, reply, expected, monkeypatch):
    f = dict(
        eligible=True,
        ambiguous=True,
        groups=[dict(hints=["外套"], allowed=[10001, 10002])],
    )

    def forbidden(*args):
        pytest.fail("invalid response reached the business host")

    monkeypatch.setattr(study.worker, "host", forbidden)
    model = dict(
        status=status,
        reply=reply,
        prompt=100 if reply is not None else None,
        completion=1 if reply is not None else None,
        ms=1,
    )
    result = await study.resolve("买外套", (), f, {}, "B", model)
    assert result == study.worker.empty(expected)
    with pytest.raises(ValueError, match="routing"):
        await study.resolve("买外套", (), f, {}, "B", None)


@pytest.mark.asyncio
async def test_lookup_requires_matching_question_and_frozen_index():
    with base.environment():
        q = "在家喝热可可"
        raw = [dict(query=q, ranking=ranking())]
        with pytest.raises(ValueError, match="wrong product index"):
            await study.prepare(q, (), raw=raw)
        raw[0].update(query="另一项用途", ranking=dict(ranking(), version=base.VERSION))
        with pytest.raises(ValueError, match="query drift"):
            await study.prepare(q, (), raw=raw)
