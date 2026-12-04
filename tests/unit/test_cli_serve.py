"""Unit tests: the `serve` entrypoint and what it claims to run."""

from __future__ import annotations

import contextlib
import importlib
import io

import pytest

# `spoon_agent.cli` rebinds `main` to the function, so resolve the module explicitly.
cli_main = importlib.import_module("spoon_agent.cli.main")


def test_serve_cli_builds_create_app_with_no_injected_dependencies(monkeypatch) -> None:
    recorded: dict = {}

    def fake_run(target, **kwargs):
        recorded["target"] = target
        recorded["kwargs"] = kwargs

    monkeypatch.setattr(cli_main.uvicorn, "run", fake_run)
    assert cli_main.main(["serve"]) == 0

    assert recorded["target"] == "spoon_agent.gateway.app:create_app"
    assert recorded["kwargs"]["factory"] is True
    # uvicorn calls the factory with no arguments, so create_app() runs on its
    # defaults: no planner, no verifier. A capability report claiming otherwise
    # would describe a process nobody starts.
    assert "args" not in recorded["kwargs"]


def test_serve_help_states_that_execution_is_linear() -> None:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), pytest.raises(SystemExit) as exc:
        cli_main.main(["serve", "--help"])
    assert exc.value.code == 0

    help_text = " ".join(buf.getvalue().split())
    assert "one linear worker step" in help_text
    assert "No LLM planner backend ships" in help_text
    assert "/health" in help_text

    top = io.StringIO()
    with contextlib.redirect_stdout(top), pytest.raises(SystemExit):
        cli_main.main(["--help"])
    assert "single-step linear execution" in " ".join(top.getvalue().split())
