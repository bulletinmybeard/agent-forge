"""Write-side Docker tools build an argv and do not shell out for real."""

from agentforge.tools import docker


class _Result:
    def __init__(self, stdout: str = "", stderr: str = "", returncode: int = 0) -> None:
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode


def _patch(monkeypatch, stdout: str = "ok", returncode: int = 0, stderr: str = ""):
    seen: dict[str, object] = {}

    def fake_run(cmd, **kwargs):
        seen["cmd"] = cmd
        seen["cwd"] = kwargs.get("cwd")
        seen["timeout"] = kwargs.get("timeout")
        return _Result(stdout=stdout, stderr=stderr, returncode=returncode)

    monkeypatch.setattr(docker.subprocess, "run", fake_run)
    return seen


def test_docker_stop_passes_grace(monkeypatch):
    seen = _patch(monkeypatch, stdout="gitlab")
    out = docker.docker_stop("gitlab", timeout=90)
    assert seen["cmd"] == ["docker", "stop", "-t", "90", "gitlab"]
    assert seen["timeout"] == 110
    assert "Stopped 'gitlab' (grace 90s)." in out


def test_docker_stop_rejects_a_flag_name():
    assert docker.docker_stop("-t").startswith("Error:")


def test_docker_network_create_with_subnet(monkeypatch):
    seen = _patch(monkeypatch, stdout="abc123")
    out = docker.docker_network_create("lab", subnet="172.32.0.0/16")
    assert seen["cmd"] == [
        "docker",
        "network",
        "create",
        "--driver",
        "bridge",
        "--subnet",
        "172.32.0.0/16",
        "lab",
    ]
    assert "Created network 'lab'" in out


def test_docker_network_create_rejects_a_bad_subnet():
    assert "subnet" in docker.docker_network_create("lab", subnet="everywhere")


def test_docker_network_rm_refuses_builtins():
    assert "built-in" in docker.docker_network_rm("bridge")


def test_compose_up_uses_the_named_file(monkeypatch, tmp_path):
    compose = tmp_path / "docker-compose.gitlab.yml"
    compose.write_text("services: {}\n")
    seen = _patch(monkeypatch, stdout="started")
    out = docker.docker_compose_up(str(tmp_path), file="docker-compose.gitlab.yml")
    assert seen["cmd"] == ["docker", "compose", "-f", str(compose), "up", "-d"]
    assert seen["cwd"] == str(tmp_path)
    assert "Compose up" in out


def test_compose_down_keeps_volumes_unless_asked(monkeypatch, tmp_path):
    compose = tmp_path / "docker-compose.yml"
    compose.write_text("services: {}\n")
    seen = _patch(monkeypatch, stdout="down")
    docker.docker_compose_down(str(compose))
    assert seen["cmd"] == ["docker", "compose", "-f", str(compose), "down"]
    docker.docker_compose_down(str(tmp_path), volumes=True)
    assert seen["cmd"][-1] == "--volumes"


def test_write_tools_ask_before_they_run():
    assert docker.docker_stop._confirm_template
    assert docker.docker_network_create._confirm_template
    assert docker.docker_compose_down._confirm_template
