import json
import pytest

from tools.shop_demo import state


def test_planner_is_opt_in_and_has_no_business_network(checkout, options):
    source = checkout / "services/policy_planner/server.py"
    source.parent.mkdir()
    source.write_text("# test-only service")
    source.with_name(".env").write_text("must not be copied")
    off = checkout / ".local/off"
    state.init(checkout, off, {**options, "fixture": True})
    assert "policy-planner" not in state.load(checkout, off)[1]["services"]
    assert not (off / "planner-key").exists()
    assert not (off / "runtime/services/policy_planner").exists()

    path = checkout / ".local/with"
    state.init(checkout, path, {**options, "fixture": True, "a2a": True})
    _, layout = state.load(checkout, path)
    services = layout["services"]
    remote = services["policy-planner"]
    assert remote["networks"] == ["planning"] and layout["networks"]["planning"]["internal"]
    assert not remote.get("ports") and not remote.get("depends_on")
    assert "policy-planner" not in services["agent"]["depends_on"]
    assert {k for k,s in services.items() if "planning" in s.get("networks", [])} == {"policy-planner", "agent"}
    assert set(remote["environment"]) == {"SHOP_PLANNER_URL", "SHOP_PLANNER_KEY_FILE"}
    assert all(mount["read_only"] for mount in remote["volumes"])
    assert len((path / "planner-key").read_text()) == 64
    assert (path / "planner-key").read_text() not in json.dumps(layout)
    assert not (path / "runtime/services/policy_planner/.env").exists()
    assert (path / "runtime/services/policy_planner/server.py").is_file()
    (path / "planner-key").write_text("changed")
    with pytest.raises(ValueError, match="changed"):
        state.load(checkout, path)


@pytest.mark.parametrize("flags", [{"fixture": False, "a2a": True}, {"fixture": True, "a2a": "true"}])
def test_planner_requires_fixture_and_boolean(options, flags):
    with pytest.raises(ValueError):
        state.validate_options({**options, **flags})


def test_local_socket_scope_and_defaults(checkout,options):
    path=checkout/".local/m56"
    state.init(checkout,path,{**options,"fixture":True,"local_planner":True})
    _,spec=state.load(checkout,path)
    assert (path/"inference").is_dir()
    assert "model-egress" not in spec["networks"]
    assert spec["services"]["agent"]["environment"]["SHOP_AGENT_STACK_LOCAL_PLANNER"]=="true"
    mounts=[(n,v["read_only"]) for n,s in spec["services"].items() for v in s.get("volumes",[])
            if isinstance(v,dict) and v["target"]=="/run/shop-local"]
    assert mounts==[("agent",True)]
    with pytest.raises(ValueError):
        state.validate_options({**options,"local_planner":True,"model_network":True})


def test_semantic_shopping_needs_its_own_opt_in(checkout,options):
    with pytest.raises(ValueError):
        state.validate_options({**options,"fixture":True,"local_shopping":True})
    path=checkout/".local/shopping"
    state.init(checkout,path,{**options,"fixture":True,"local_planner":True,"local_shopping":True})
    _,spec=state.load(checkout,path)
    assert spec["services"]["agent"]["environment"]["SHOP_AGENT_STACK_LOCAL_SHOPPING"]=="true"


def test_product_recall_needs_explicit_local_shopping(checkout,options):
    flags={**options,"fixture":True,"local_planner":True,"product_recall":True}
    with pytest.raises(ValueError):
        state.validate_options(flags)
    path=checkout/".local/recall"
    state.init(checkout,path,{**flags,"local_shopping":True})
    _,spec=state.load(checkout,path)
    assert spec["services"]["agent"]["environment"]["SHOP_AGENT_STACK_PRODUCT_RECALL"]=="true"


def test_recall_snapshot_binds_only_public_catalog(checkout, options):
    path = checkout / ".local/review"
    catalog = checkout / "catalog/products.tsv"
    catalog.parent.mkdir(exist_ok=True)
    catalog.write_text("seed")
    state.init(checkout,path,{**options,"fixture":True,"local_planner":True,
                              "local_shopping":True,"product_recall":True})
    _, spec = state.load(checkout,path)
    mounts = spec["services"]["agent"]["volumes"]
    vol, = [v for v in mounts if isinstance(v,dict) and v.get("target")=="/app/catalog/products.tsv"]
    assert vol["read_only"] and vol["source"] == str(path/"runtime/catalog/products.tsv")
    (path/"runtime/catalog/products.tsv").write_text("modified")
    with pytest.raises(ValueError,match="snapshot changed"):
        state.load(checkout,path)


def test_deterministic_product_selection_is_explicit_and_local(checkout, options):
    flags = {**options, "fixture": True, "local_planner": True, "local_shopping": True}
    with pytest.raises(ValueError):
        state.validate_options({**flags, "deterministic_selection": True})
    flags["product_recall"] = True
    with pytest.raises(ValueError):
        state.validate_options({**flags, "deterministic_selection": "false"})
    for enabled in (False, True):
        path = checkout / ".local" / f"pick-{int(enabled)}"
        state.init(checkout, path, {**flags, "deterministic_selection": enabled})
        _, spec = state.load(checkout, path)
        agent = spec["services"]["agent"]
        assert agent["environment"].get("SHOP_AGENT_STACK_PRODUCT_SELECTOR") == (
            "deterministic" if enabled else None
        )
        assert "model-egress" not in spec["networks"]
