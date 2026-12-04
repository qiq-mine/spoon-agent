"""Rule filter and profile tool allowlists."""

from spoon_agent.config.profiles import DEFAULT_PROFILES, visible_tools
from spoon_agent.gateway.triggers import InboundEvent, TriggerFilter
from spoon_agent.models.domain import Step, Task
from spoon_agent.state.sqlite import SqliteStateStore
from spoon_agent.worker.harness_adapter import HarnessWorkerAdapter


def test_trigger_filter_drops_unknown_unauthorized_and_duplicates() -> None:
    filt = TriggerFilter()
    unknown = filt.evaluate(InboundEvent("noise", {"n": 1}))
    assert unknown.accept is False and "not routed" in unknown.reason

    denied = filt.evaluate(InboundEvent("issue.opened", {"n": 1}, authorized=False))
    assert denied.accept is False and "not permitted" in denied.reason

    first = filt.evaluate(InboundEvent("issue.opened", {"n": 1}, dedupe_key="k"))
    second = filt.evaluate(InboundEvent("issue.opened", {"n": 2}, dedupe_key="k"))
    assert first.accept is True
    assert second.accept is False and "duplicate" in second.reason


def test_critic_hides_write_and_execute_tools(tmp_path) -> None:
    available = ["read_file", "write_file", "execute", "ls", "bash", "surprise_tool"]
    visible = visible_tools(DEFAULT_PROFILES["critic"], available)
    assert visible == ["read_file", "ls"]

    store = SqliteStateStore(tmp_path / "db.sqlite")
    adapter = HarnessWorkerAdapter(store)
    config = adapter.build_agent_config(
        Task(goal="g", workspace_dir=str(tmp_path)),
        Step(title="t", goal="g"),
        DEFAULT_PROFILES["critic"],
    )
    disabled = set(config["tools_disabled"])
    assert {"execute", "write_file", "edit_file", "bash"} <= disabled
    assert "read_file" not in disabled
    request = adapter.build_request(
        Task(goal="g", workspace_dir=str(tmp_path)),
        Step(title="t", goal="g"),
        DEFAULT_PROFILES["critic"],
    )
    assert request["conversation_mode"] == "ask"


def test_synthesizer_can_write_but_not_execute() -> None:
    visible = visible_tools(
        DEFAULT_PROFILES["synthesizer"],
        ["read_file", "write_file", "execute", "bash"],
    )
    assert visible == ["read_file", "write_file"]
