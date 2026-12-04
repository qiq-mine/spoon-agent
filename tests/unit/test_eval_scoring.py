"""Unit tests: code-case scoring must not infer verification from a terminal status."""

from __future__ import annotations

import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "run_evals", Path(__file__).resolve().parents[1] / "evals" / "run_evals.py"
)
run_evals = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(run_evals)

CASE = {"id": "code-1"}
COMPLETED = {"status": "completed"}
VERIFIED_CAPS = {"execution_mode": "dag", "task_verification": True}
DEFAULT_SERVE_CAPS = {"status": "ok", "execution_mode": "linear", "task_verification": False}


def test_passes_only_when_gateway_reports_active_verification() -> None:
    score = run_evals.score_code(CASE, COMPLETED, VERIFIED_CAPS)
    assert score["passed"] is True
    assert score["reasons"] == []


def test_fails_against_default_serve_gateway() -> None:
    score = run_evals.score_code(CASE, COMPLETED, DEFAULT_SERVE_CAPS)
    assert score["passed"] is False
    assert any("execution_mode" in r for r in score["reasons"])
    assert any("task_verification" in r for r in score["reasons"])


def test_fails_when_capabilities_are_unknown() -> None:
    score = run_evals.score_code(CASE, COMPLETED, {})
    assert score["passed"] is False
    assert score["reasons"]


def test_fails_when_health_probe_failed(monkeypatch) -> None:
    def boom(*_args, **_kwargs):
        raise OSError("connection refused")

    monkeypatch.setattr(run_evals, "_http", boom)
    caps = run_evals.fetch_capabilities("http://127.0.0.1:1")
    assert "error" in caps

    score = run_evals.score_code(CASE, COMPLETED, caps)
    assert score["passed"] is False
    assert any("health probe failed" in r for r in score["reasons"])


def test_fails_on_non_terminal_status_even_with_active_verification() -> None:
    score = run_evals.score_code(CASE, {"status": "failed"}, VERIFIED_CAPS)
    assert score["passed"] is False
    assert any("task status failed" in r for r in score["reasons"])


def test_fetch_capabilities_returns_health_payload(monkeypatch) -> None:
    monkeypatch.setattr(run_evals, "_http", lambda *_a, **_k: dict(DEFAULT_SERVE_CAPS))
    assert run_evals.fetch_capabilities("http://x")["execution_mode"] == "linear"
