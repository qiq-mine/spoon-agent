"""Unit tests: the `serve` entrypoint and the runtime it wires up."""

from __future__ import annotations

import contextlib
import importlib
import io
from pathlib import Path

import pytest

from spoon_agent.config import Settings

# `spoon_agent.cli` rebinds `main` to the function, so resolve the module explicitly.
cli_main = importlib.import_module("spoon_agent.cli.main")

MODEL_ENV = ("BASE_URL", "API_KEY", "MODEL_ID", "SPOON_MODEL_BASE_URL",
             "SPOON_MODEL_API_KEY", "SPOON_MODEL_ID")


@pytest.fixture(autouse=True)
def _clean_model_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Never inherit a developer's real .env: tests state their own config."""
    for name in MODEL_ENV:
        monkeypatch.delenv(name, raising=False)


def _capture_uvicorn(monkeypatch: pytest.MonkeyPatch) -> dict:
    recorded: dict = {}

    def fake_run(target, **kwargs):
        recorded["target"] = target
        recorded["kwargs"] = kwargs

    monkeypatch.setattr(cli_main.uvicorn, "run", fake_run)
    return recorded


def test_build_runtime_is_empty_without_a_model_endpoint() -> None:
    """No endpoint means nothing can plan; the gateway must stay linear and say so."""
    assert cli_main.build_runtime(Settings()) == {}


def test_build_runtime_wires_planner_and_sandbox_verifier() -> None:
    from spoon_agent.orchestrator import LLMPlanner, SandboxCommandRunner, ScenarioVerifier

    settings = Settings(
        model_base_url="https://llm.test/v1", model_api_key="k", model_id="m1"
    )
    runtime = cli_main.build_runtime(settings)

    assert isinstance(runtime["planner"], LLMPlanner)
    assert isinstance(runtime["verifier"], ScenarioVerifier)
    runner = runtime["verifier"]._code._runner
    assert isinstance(runner, SandboxCommandRunner)


async def test_configured_verify_commands_are_the_ones_executed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression: SPOON_VERIFY_COMMANDS used to be parsed and then ignored."""
    from spoon_agent.models.domain import PlanGraph, Task
    from spoon_agent.orchestrator import SandboxCommandRunner
    from spoon_agent.orchestrator.verifier import CommandResult

    executed: list[str] = []

    async def fake_run(self, command: str, cwd: str) -> CommandResult:
        executed.append(command)
        return CommandResult(exit_code=0, output="")

    monkeypatch.setattr(SandboxCommandRunner, "run", fake_run)
    settings = Settings(
        model_base_url="https://llm.test/v1", model_api_key="k", model_id="m1",
        verify_commands=["python -V"],
    )
    verifier = cli_main.build_runtime(settings)["verifier"]
    task = Task(goal="g", scenario="code_engineering", workspace_dir="/tmp/ws")

    assert await verifier.verify_task(task, PlanGraph(task_id=task.id, steps=[]), []) is True
    assert executed == ["python -V"]


def test_serve_without_model_config_builds_an_app(tmp_path: Path, monkeypatch) -> None:
    recorded = _capture_uvicorn(monkeypatch)
    missing = tmp_path / "absent.env"

    assert cli_main.main(["serve", "--env-file", str(missing)]) == 0
    assert recorded["kwargs"]["factory"] is True

    app = recorded["target"]()
    assert app.title == "spoon-agent"


def test_serve_reads_model_config_from_env_file(tmp_path: Path, monkeypatch) -> None:
    recorded = _capture_uvicorn(monkeypatch)
    env_file = tmp_path / ".env"
    env_file.write_text(
        '# comment\nBASE_URL="https://llm.test/v1"\nAPI_KEY=fake-key\nMODEL_ID=m1\n',
        encoding="utf-8",
    )

    assert cli_main.main(["serve", "--env-file", str(env_file)]) == 0

    settings = Settings.from_env()
    assert settings.model_base_url == "https://llm.test/v1"
    assert settings.model_id == "m1"
    assert cli_main.build_runtime(settings).keys() == {"planner", "verifier"}
    assert recorded["target"]() is not None


def test_serve_help_describes_both_execution_modes() -> None:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), pytest.raises(SystemExit) as exc:
        cli_main.main(["serve", "--help"])
    assert exc.value.code == 0

    help_text = " ".join(buf.getvalue().split())
    assert "planned into a DAG by the LLM" in help_text
    assert "one linear worker step" in help_text
    assert "/health" in help_text
    assert "--env-file" in help_text

    top = io.StringIO()
    with contextlib.redirect_stdout(top), pytest.raises(SystemExit):
        cli_main.main(["--help"])
    assert "DAG planning when a model is configured" in " ".join(top.getvalue().split())
