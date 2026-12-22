from subprocess import CompletedProcess

from tools.shop_demo import doctor


def test_doctor_only_probes_local_tools_and_reports_bad_inputs(monkeypatch, tmp_path):
    def fake(argv, **options):
        assert argv[:1] in (["mvn"], ["npm"], ["node"], ["javac"], ["docker"])
        assert not any(arg in ("pull", "build", "up", "run", "login") for arg in argv)
        assert "SHOP_AGENT_STACK_ENABLE_TEST_PROVIDER" not in options["env"]
        return CompletedProcess(argv, 0, "v24.0.0\njavac 17.0\nJava version: 17.0", "")

    monkeypatch.setenv("SHOP_AGENT_STACK_ENABLE_TEST_PROVIDER", "true")
    monkeypatch.setattr(doctor.subprocess, "run", fake)
    assert doctor.check()["checks"]["m3_manifest"]
    assert doctor.check()["checks"]["shopping_manifest"]
    monkeypatch.setattr(doctor, "ROOT", tmp_path)
    result = doctor.check()
    assert not result["ok"] and not result["checks"]["shopping_manifest"]
    assert not result["checks"]["m3_manifest"]
    assert list(tmp_path.iterdir()) == []


def test_wrong_version_and_missing_tool_are_unavailable(monkeypatch):
    monkeypatch.setattr(doctor.subprocess, "run", lambda *a, **kw: CompletedProcess([], 0, "v16.0", ""))
    assert not doctor.check()["checks"]["node24"]

    def missing(*args, **kwargs):
        raise FileNotFoundError
    monkeypatch.setattr(doctor.subprocess, "run", missing)
    assert not doctor.check()["checks"]["compose"]
