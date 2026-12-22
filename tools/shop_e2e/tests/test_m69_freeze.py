"""Run fault orchestration against in-memory doubles only."""

import pytest


def options():
    return dict(
        fixture=True,
        seed_import=True,
        model_network=False,
        retrieval="hybrid",
        local_planner=True,
        local_shopping=True,
        product_recall=True,
        deterministic_selection=True,
        a2a=True,
    )


def test_replay_only_in_named_disposable_hybrid_study():
    from tools.shop_e2e.m54_refund import disposable

    flags = options()
    assert disposable("m63-demo", flags)
    assert not disposable("m63-demo-copy", flags)
    for flag in flags:
        assert not disposable("m63-demo", flags | {flag: not flags[flag]})
        assert not disposable("m63-demo", {k: v for k, v in flags.items() if k != flag})


@pytest.mark.parametrize(
    "failure", [None, "normal", "versions", "stop", "fallback", "start", "recover"]
)
def test_faults_are_serial_and_restore_after_failure(failure):
    from tools.shop_e2e.m69_hybrid import sequence

    actions = []

    def step(stage):
        actions.append(stage)
        if stage == failure:
            raise RuntimeError(stage)

    stages = ["normal", "versions", "stop", "fallback", "start", "recover"]
    if failure:
        with pytest.raises(RuntimeError, match=failure):
            sequence(step)
    else:
        sequence(step)
    if failure in ("normal", "versions"):
        assert actions == stages[: stages.index(failure) + 1]
    elif failure == "start":
        assert actions == stages[:-1]
    elif failure == "stop":
        assert actions == stages[:3] + stages[-2:]
    else:
        assert actions == stages


@pytest.mark.parametrize(
    "output",
    [
        "1 skipped in 1s",
        "0 passed",
        "2 passed in 1s",
        "1 passed, 2 skipped in 1s",
        "1 failed in 1s",
        "",
    ],
)
def test_no_credit_for_skips_or_empty_run(output):
    from tools.shop_e2e.m69_hybrid import check_one

    with pytest.raises(ValueError):
        check_one(output)
    check_one("1 passed in 61.00s (0:01:01)")
    check_one(".    [100%]\n1 passed in 2.01s\n")


def test_hybrid_requires_seeded_offline_fixture():
    from tools.shop_e2e.m69_hybrid import check_target

    check_target(options(), "ready")
    for change in [
        dict(fixture=False),
        dict(model_network=True),
        dict(retrieval="bm25"),
        dict(seed_import=False),
        dict(fixture=1),
    ]:
        with pytest.raises(ValueError):
            check_target(options() | change, "ready")
    with pytest.raises(ValueError):
        check_target(options(), "starting")


def test_cpu_transport_keeps_distinct_limits():
    from tools.shop_e2e.m69_cpu import validate

    body = dict(
        model="base",
        temperature=0,
        top_p=1,
        seed=5517,
        max_tokens=128,
        chat_template_kwargs={"enable_thinking": False},
        messages=[dict(role="system", content="Plan"), dict(role="user", content="{}")],
    )
    validate(body)
    validate(body | dict(seed=5801, max_tokens=16))
    for change in [
        dict(seed=5801),
        dict(max_tokens=129),
        dict(seed=123),
        dict(max_tokens=True),
        dict(model="other"),
        dict(top_p=0.1),
        dict(temperature=1),
        dict(messages=[]),
        dict(top_p=True),
        dict(temperature=False),
        dict(chat_template_kwargs={"enable_thinking": 0}),
        dict(chat_template_kwargs={"enable_thinking": True}),
    ]:
        with pytest.raises(ValueError):
            validate(body | change)


def test_temporary_start_failure_retries_without_losing_first_failure():
    from tools.shop_demo.runtime import DemoError
    from tools.shop_e2e.m69_hybrid import sequence

    steps = []

    def step(stage):
        steps.append(stage)
        if stage == "start" and steps.count(stage) == 1:
            raise DemoError("daemon timeout")

    with pytest.raises(DemoError, match="daemon timeout"):
        sequence(step)
    assert steps[-3:] == ["start", "start", "recover"]


def test_publication_probe_joins_only_existing_business_network():
    from tools.shop_e2e.m69_hybrid import publication_cli

    info = {
        "Image": "sha256:pinned",
        "NetworkSettings": {"Networks": {"demo_business": {}}},
    }
    args = publication_cli(info, "demo")
    assert args[args.index("--network") + 1] == "demo_business"
    assert "compose" not in args and "--read-only" in args and "--rm" in args
    assert args[-1] == "sha256:pinned"
    assert len([s for s in args if s.endswith(":ro")]) == 2
    with pytest.raises(ValueError):
        publication_cli(info, "other")
