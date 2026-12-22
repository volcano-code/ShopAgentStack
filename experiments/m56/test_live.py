def test_gpu_service_has_no_network_listener_adapter_or_external_keys():
    from experiments.m56.serve import args_for, environment

    args = args_for("/test/model")
    assert args[args.index("--uds") + 1] == "vllm.sock"
    assert not {
        "--host",
        "--port",
        "--enable-lora",
        "--lora-modules",
        "--trust-remote-code",
    } & set(args)
    env = environment(
        {
            "PATH": "local",
            "SHOP_AGENT_STACK_DEEPSEEK_API_KEY": "PRIVATE",
            "HF_TOKEN": "PRIVATE",
            "HTTP_PROXY": "PRIVATE",
        }
    )
    assert "PRIVATE" not in str(env)
    assert env["HF_HUB_OFFLINE"] == "1"


def test_full_matrix_and_incomplete_evidence():
    import pytest
    from .cases import schedule
    from .audit import audit

    assert len(list(schedule("dev"))) == 72
    assert len(list(schedule("frozen"))) == 36
    with pytest.raises(ValueError):
        audit([], "dev")


def test_completed_is_insufficient_and_raw_text_is_not_exported():
    from .audit import measure, failures

    row = measure(
        [
            dict(kind="assistant", data=dict(text="PRIVATE")),
            dict(kind="state", data=dict(status="COMPLETED")),
        ],
        1,
        True,
        99,
    )
    assert "PRIVATE" not in str(row)
    assert {"model", "tools", "facts", "delegation"} <= set(
        failures(row, "both", "react", False)
    )
