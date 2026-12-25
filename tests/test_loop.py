"""Loop tests: terminal states, budgets, retries, and grounding integration."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cairn.config import DEFAULT_TOOLS, Settings
from cairn.loop import run
from cairn.providers import (
    MockProvider,
    ProviderError,
    final_response,
    tool_call_response,
)
from cairn.types import Budget, LLMResponse

ROOT = Path(__file__).resolve().parents[1]


def valid_report(**overrides) -> dict:
    data = {
        "severity": "SEV2",
        "summary": "Checkout error rate rose to 35% after the 13:58 deploy of v2.4.1.",
        "root_cause": "The deploy regressed the checkout error rate.",
        "confidence": 0.82,
        "evidence": [
            {
                "source": "list_deploys",
                "detail": "v2.4.1 was deployed before onset",
                "quote": "v2.4.1",
            },
            {
                "source": "get_metric",
                "detail": "error_rate_pct reached 35.0 at 14:05",
                "quote": "14:05  35.0",
            },
        ],
        "suggested_fix": "Roll back to v2.4.0 and investigate the change.",
        "causal_change": None,
        "past_context": None,
    }
    data.update(overrides)
    return data


@pytest.fixture
def settings(repo_root: Path, telemetry_dir: Path, tmp_path: Path) -> Settings:
    return Settings(
        provider="mock",
        model="mock-model",
        repo_root=str(repo_root),
        fixture_path=str(telemetry_dir / "bad_deploy.json"),
        memory_dir=str(tmp_path / "no-memory"),
        allowed_tools=DEFAULT_TOOLS,
    )


def happy_script() -> list[LLMResponse]:
    return [
        tool_call_response("list_deploys", {"limit": 5}, "c1"),
        tool_call_response("get_metric", {"name": "error_rate_pct"}, "c2"),
        final_response(json.dumps(valid_report())),
    ]


def test_happy_path_produces_grounded_report(settings: Settings) -> None:
    result = run(
        "Investigate the incident.", provider=MockProvider(happy_script()), settings=settings
    )
    assert result.status == "ok"
    assert result.report is not None
    assert result.report.severity == "SEV2"
    assert result.budget is not None and result.budget.steps_used == 3
    assert [e.kind for e in result.trace.events].count("tool_call") == 2


def test_step_budget_exhaustion_is_graceful(settings: Settings) -> None:
    provider = MockProvider([tool_call_response("list_deploys", {}, f"c{i}") for i in range(50)])
    result = run(
        "Investigate.",
        provider=provider,
        settings=settings,
        budget=Budget(max_steps=4),
    )
    assert result.status == "budget_exhausted"
    assert "step limit" in (result.reason or "")
    assert result.budget is not None and result.budget.steps_used == 4


def test_cost_budget_exhaustion(settings: Settings) -> None:
    provider = MockProvider([tool_call_response("list_deploys", {}, f"c{i}") for i in range(50)])
    result = run(
        "Investigate.",
        provider=provider,
        settings=settings,
        budget=Budget(max_steps=100, max_cost_usd=0.0),
    )
    assert result.status == "budget_exhausted"
    assert "cost limit" in (result.reason or "")


def test_invalid_output_is_retried_with_feedback(settings: Settings) -> None:
    provider = MockProvider(
        [
            *happy_script()[:2],  # gather grounded tool outputs first
            final_response("I think it was the deploy, probably."),
            final_response(json.dumps(valid_report())),
        ]
    )
    result = run("Investigate.", provider=provider, settings=settings)
    assert result.status == "ok"
    assert any(
        m.role == "user" and m.content and "Required shape" in m.content
        for m in result.messages
    )
    assert any(
        e.kind == "output_retry" and e.data["stage"] == "schema" for e in result.trace.events
    )


def test_invalid_output_gives_up_after_bounded_retries(settings: Settings) -> None:
    provider = MockProvider([final_response("still not json") for _ in range(6)])
    result = run("Investigate.", provider=provider, settings=settings)
    assert result.status == "invalid_output"
    # one initial attempt plus two bounded retries
    assert len([e for e in result.trace.events if e.kind == "output_retry"]) == 3


def test_ungrounded_output_is_retried_then_accepted_when_fixed(settings: Settings) -> None:
    provider = MockProvider([*happy_script()[:2], final_response(json.dumps(valid_report(
        evidence=[
            {"source": "list_deploys", "detail": "made up", "quote": "not in the tool output"}
        ]
    ))), final_response(json.dumps(valid_report()))])
    result = run("Investigate.", provider=provider, settings=settings)
    assert result.status == "ok"
    assert any(
        m.role == "user" and m.content and "grounding verification failed" in m.content
        for m in result.messages
    )
    assert any(
        e.kind == "output_retry" and e.data["stage"] == "grounding" for e in result.trace.events
    )


def test_ungrounded_output_ends_as_ungrounded(settings: Settings) -> None:
    bad = json.dumps(valid_report(
        evidence=[{"source": "get_metric", "detail": "not called", "quote": "14:05  35.0"}]
    ))
    provider = MockProvider([final_response(bad) for _ in range(4)])
    result = run("Investigate.", provider=provider, settings=settings)
    assert result.status == "ungrounded"
    assert result.report is None
    assert result.reason and "not called successfully" in result.reason


def test_tool_error_does_not_abort_run(settings: Settings) -> None:
    """A typo'd file path must be recoverable, not fatal."""
    provider = MockProvider(
        [
            tool_call_response("read_file", {"path": "does/not/exist"}, "c1"),
            tool_call_response("list_deploys", {"limit": 5}, "c2"),
            tool_call_response("get_metric", {"name": "error_rate_pct"}, "c3"),
            final_response(json.dumps(valid_report())),
        ]
    )
    result = run("Investigate.", provider=provider, settings=settings)
    assert result.status == "ok"
    assert any(e.kind == "tool_call" and not e.data["ok"] for e in result.trace.events)


def test_provider_error_is_reported(settings: Settings) -> None:
    class Boom(MockProvider):
        def complete(self, *args, **kwargs) -> LLMResponse:
            raise ProviderError("429 rate limited")

    result = run(
        "Investigate.",
        provider=Boom(),
        settings=settings,
        budget=Budget(llm_retries=0),
    )
    assert result.status == "provider_error"
    assert result.reason is not None and "429" in result.reason


def test_retry_backoff_recovers(settings: Settings, monkeypatch) -> None:
    monkeypatch.setattr("cairn.providers.time.sleep", lambda *_: None)

    # Use a real tool calls so the final report is actually grounded.
    class FlakyWithTools(MockProvider):
        def __init__(self) -> None:
            super().__init__(
                [
                    tool_call_response("list_deploys", {"limit": 5}, "c1"),
                    tool_call_response("get_metric", {"name": "error_rate_pct"}, "c2"),
                    final_response(json.dumps(valid_report())),
                ]
            )
            self.failed_once = False

        def complete(self, *args, **kwargs) -> LLMResponse:
            if not self.failed_once:
                self.failed_once = True
                raise ProviderError("timeout")
            return super().complete(*args, **kwargs)

    result = run("Investigate.", provider=FlakyWithTools(), settings=settings)
    assert result.status == "ok"
    assert result.budget is not None and result.budget.steps_used == 3


def test_source_dir_settings_drive_telemetry_tools(repo_root: Path, tmp_path: Path) -> None:
    source = tmp_path / "telemetry"
    source.mkdir()
    (source / "logs.txt").write_text(
        "2026-10-17T14:05:00Z ERROR custom files source marker\n", encoding="utf-8"
    )
    (source / "metrics.json").write_text(
        '{"error_rate_pct": [["14:05", 35.0]]}', encoding="utf-8"
    )
    settings = Settings(
        provider="mock",
        model="mock-model",
        repo_root=str(repo_root),
        fixture_path=str(ROOT / "fixtures" / "telemetry" / "bad_deploy.json"),
        source_dir=str(source),
        memory_dir=str(tmp_path / "no-memory"),
        allowed_tools=DEFAULT_TOOLS,
    )
    report = valid_report(
        evidence=[
            {
                "source": "query_logs",
                "detail": "custom marker line came from the files connector",
                "quote": "custom files source marker",
            },
            {
                "source": "get_metric",
                "detail": "error_rate_pct reached 35.0",
                "quote": "14:05  35.0",
            },
        ]
    )
    provider = MockProvider(
        [
            tool_call_response("query_logs", {"level": "ERROR"}, "c1"),
            tool_call_response("get_metric", {"name": "error_rate_pct"}, "c2"),
            final_response(json.dumps(report)),
        ]
    )
    result = run("Investigate.", provider=provider, settings=settings)
    assert result.status == "ok", result.reason


def test_trace_records_cost_and_tokens(settings: Settings) -> None:
    provider = MockProvider(
        [
            tool_call_response("list_deploys", {"limit": 5}, "c1"),
            final_response(json.dumps(valid_report(
                evidence=[{"source": "list_deploys", "detail": "v2.4.1 deploy", "quote": "v2.4.1"}]
            ))),
        ]
    )
    result = run("Investigate.", provider=provider, settings=settings)
    assert result.status == "ok"
    summary = result.trace.summary()
    assert summary["steps"] == 2
    assert summary["input_tokens"] == 300
    assert summary["output_tokens"] == 100
    assert summary["cost_usd"] == 0.0  # unknown/mock model priced at zero


def test_causal_change_is_verified_against_code_tool_output(
    settings: Settings, repo_shas: dict[str, str]
) -> None:
    commit = repo_shas["bad_deploy"]
    report = valid_report(
        evidence=[
            {
                "source": "show_change",
                "detail": "should_retry now always returns true",
                "quote": "+        return True  # retry until upstream recovers",
            }
        ],
        causal_change={
            "commit": commit,
            "path": "src/payments/client.py",
            "symbol": "should_retry",
            "summary": "RetryPolicy.should_retry always returns True.",
        },
    )
    provider = MockProvider(
        [
            tool_call_response(
                "show_change", {"commit": commit, "path": "src/payments/client.py"}, "c1"
            ),
            final_response(json.dumps(report)),
        ]
    )
    result = run("Investigate.", provider=provider, settings=settings)
    assert result.status == "ok"
    assert result.report is not None and result.report.causal_change is not None
    assert result.report.causal_change.commit == commit


def test_agent_result_exposes_successful_transcript_for_saved_verify(
    settings: Settings,
) -> None:
    report = valid_report(
        evidence=[
            {
                "source": "list_deploys",
                "detail": "v2.4.1 was deployed before onset",
                "quote": "v2.4.1",
            }
        ]
    )
    provider = MockProvider(
        [
            tool_call_response("read_file", {"path": "does/not/exist"}, "c1"),
            tool_call_response("list_deploys", {"limit": 5}, "c2"),
            final_response(json.dumps(report)),
        ]
    )
    result = run("Investigate.", provider=provider, settings=settings)
    assert result.status == "ok"
    assert result.task == "Investigate."
    assert "read_file" not in result.tool_outputs
    assert list(result.tool_outputs) == ["list_deploys"]
    assert all(output for output in result.tool_outputs["list_deploys"])
    assert result.known_memories == ()
