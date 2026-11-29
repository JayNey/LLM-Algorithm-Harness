"""Safe quality projections from stored results; never executes generated code."""

from html import escape
from typing import Any

from pydantic import ValidationError

from api.db.models import EvaluationResult
from src.analysis.evolution import EvolutionAnalyzer
from src.code_quality.models import CodeQualityMetrics
from src.models import ExecutionResult, IterationResult
from src.reporting.evolution_report import should_include_evolution_analysis


def _metrics(value: Any) -> CodeQualityMetrics | None:
    if not isinstance(value, dict):
        return None
    try:
        return CodeQualityMetrics.model_validate(value)
    except ValidationError:
        return None


def saved_quality(row: EvaluationResult) -> ExecutionResult:
    payload = row.execution_payload or {}
    metadata = payload.get("metadata") or {}
    iterations = []
    for index, item in enumerate(payload.get("iterations") or [], 1):
        if not isinstance(item, dict):
            continue
        number = item.get("iteration", index)
        if type(number) is not int or number < 1:
            number = index
        iterations.append(
            IterationResult(iteration=number, code_quality=_metrics(item.get("code_quality")))
        )
    return ExecutionResult(
        problem_id=row.problem_id,
        strategy=row.strategy_name,
        status=row.status,
        generated_code="",
        quality_metrics=_metrics(
            payload.get("quality_metrics") or (row.metrics or {}).get("quality_metrics")
        ),
        iterations=iterations,
        metadata={
            key: metadata[key]
            for key in (
                "enable_quality_analysis",
                "enable_evolution_analysis",
                "quality_analysis_reason",
            )
            if key in metadata
        },
    )


def _scores(metrics: CodeQualityMetrics | None) -> dict | None:
    if metrics is None:
        return None
    return {
        "overall_score": metrics.overall_score,
        "time_score": (
            metrics.time_complexity.performance_score if metrics.time_complexity else None
        ),
        "static_complexity": (
            metrics.time_complexity.static_analysis if metrics.time_complexity else None
        ),
        "memory_score": (
            metrics.space_complexity.memory_efficiency_score if metrics.space_complexity else None
        ),
        "peak_memory_bytes": (
            metrics.space_complexity.peak_memory_bytes if metrics.space_complexity else None
        ),
        "readability_score": metrics.readability.readability_score if metrics.readability else None,
        "style_score": metrics.style_consistency.style_score if metrics.style_consistency else None,
    }


def quality_summary(result: ExecutionResult) -> dict:
    """Expose only scores and controlled reasons, never analyzer stdout or code."""
    scores = _scores(result.quality_metrics)
    enabled = result.metadata.get("enable_quality_analysis")
    notes = []
    reason: str | None
    if enabled is False:
        status, reason = "disabled", "disabled"
    elif scores is not None and any(
        scores[key] is not None
        for key in (
            "overall_score",
            "time_score",
            "memory_score",
            "readability_score",
            "style_score",
        )
    ):
        for key in ("time_score", "memory_score", "readability_score", "style_score"):
            if scores[key] is None:
                notes.append(key + "_unavailable")
        if result.quality_metrics and result.quality_metrics.analysis_errors:
            notes.append("analysis_errors")
        status = "partial" if notes else "available"
        reason = "partial_metrics" if notes else None
    elif enabled is True:
        status = (
            "failed"
            if result.metadata.get("quality_analysis_reason") == "analysis_failed"
            or (result.quality_metrics and result.quality_metrics.analysis_errors)
            else "unavailable"
        )
        reason = "analysis_failed" if status == "failed" else "no_quality_data"
        if result.metadata.get("quality_analysis_reason") == "no_code":
            reason = "no_code"
    else:
        status, reason = "not_recorded", "not_recorded"

    evolution: dict[str, Any] = {"available": False, "reason": "insufficient_rounds", "drops": []}
    if enabled is False:
        evolution["reason"] = "disabled"
    elif result.metadata.get("enable_evolution_analysis") is False:
        evolution["reason"] = "evolution_disabled"
    elif should_include_evolution_analysis(result):
        analyzer = EvolutionAnalyzer(result)
        evolution = {
            "available": True,
            "reason": None,
            "drops": [
                {
                    "iteration": drop.iteration,
                    "metric": drop.metric_name,
                    "previous": drop.previous_value,
                    "current": drop.current_value,
                }
                for drop in analyzer.identify_quality_drops()
            ],
        }
    return {
        "status": status,
        "reason": reason,
        "metrics": scores,
        "notes": notes,
        "iterations": [
            {"iteration": item.iteration, "metrics": _scores(item.code_quality)}
            for item in result.iterations
        ],
        "evolution": evolution,
    }


def quality_reports(results: dict[str, list[ExecutionResult]]) -> tuple[str, str]:
    """The same saved projection in both formats, including unavailable units."""
    markdown = ["\n## Code quality and evolution\n"]
    html = ["<section><h2>Code quality and evolution</h2>"]
    for units in results.values():
        for result in units:
            summary = quality_summary(result)
            label = f"{result.problem_id} / {result.strategy}"
            # Labels and all derived text are escaped for the destination format.
            safe_label = label.replace("\\", "\\\\")
            for char in "`*_[]<>|":
                safe_label = safe_label.replace(char, "\\" + char)
            markdown.append(f"\n### {safe_label}\n")
            lines = [
                f"Analysis: {summary['status']}"
                + (f" ({summary['reason']})" if summary["reason"] else "")
            ]
            if scores := summary["metrics"]:
                lines.extend(
                    f"{key}: {value if value is not None else 'unavailable'}"
                    for key, value in scores.items()
                )
            lines.extend(summary["notes"])
            for item in summary["iterations"]:
                score = (item["metrics"] or {}).get("overall_score")
                lines.append(
                    f"Iteration {item['iteration']}: {score if score is not None else 'unavailable'}"
                )
                if item["metrics"]:
                    lines.extend(
                        f"  {key}: {value if value is not None else 'unavailable'}"
                        for key, value in item["metrics"].items()
                    )
            if summary["evolution"]["available"]:
                lines.append(EvolutionAnalyzer(result).generate_evolution_report())
            else:
                lines.append(f"Evolution unavailable: {summary['evolution']['reason']}")
            markdown.extend("- " + line for line in lines)
            html.append(f"<h3>{escape(label)}</h3><pre>{escape(chr(10).join(lines))}</pre>")
    html.append("</section>")
    return "\n".join(markdown) + "\n", "".join(html)
