"""Render an InteractionReport as a self-contained HTML page.

One card per enabled metric (composed from the registry via the report's
summaries), pass/fail against the metric's targets.yaml key when set, or a
default bar otherwise. Plain string assembly — no template engine, so the
report works with the base dependency set.
"""

from __future__ import annotations

from html import escape
from pathlib import Path

from evals.graders.metrics_registry import METRICS
from evals.models import InteractionReport, MetricSummary, Percentile, UsageSummary

DEFAULT_PASS_BAR = 0.8

_CSS = """
  body { font-family: system-ui, sans-serif; max-width: 900px; margin: 2rem auto; padding: 0 1rem; color: #1a1a1a; }
  h1 { font-size: 1.4rem; margin-bottom: 0.25rem; }
  .meta { color: #666; font-size: 0.85rem; margin-bottom: 1.5rem; }
  .verdict { font-size: 1.8rem; font-weight: 700; margin-bottom: 1.5rem; }
  .verdict.pass { color: #16a34a; }
  .verdict.fail { color: #dc2626; }
  .cards { display: grid; grid-template-columns: repeat(auto-fill, minmax(200px, 1fr)); gap: 1rem; }
  .card { border-radius: 8px; padding: 1rem; border: 1px solid #ddd; }
  .card.pass { border-color: #86efac; background: #f0fdf4; }
  .card.fail { border-color: #fca5a5; background: #fef2f2; }
  .card.na { border-color: #ddd; background: #fafafa; }
  .card .name { font-size: 0.8rem; font-weight: 600; color: #555; margin-bottom: 0.4rem; }
  .card .rate { font-size: 1.5rem; font-weight: 700; }
  .card .detail { font-size: 0.75rem; color: #888; margin-top: 0.2rem; }
  .card .desc { font-size: 0.75rem; color: #777; margin-top: 0.5rem; }
  .usage { margin-top: 2rem; }
  .usage h2 { font-size: 1.1rem; }
  .usage table { border-collapse: collapse; width: 100%; font-size: 0.8rem; }
  .usage th, .usage td { border-bottom: 1px solid #ddd; padding: 0.3rem 0.5rem; text-align: right; }
  .usage th:first-child, .usage td:first-child { text-align: left; }
  .usage .note { color: #777; font-size: 0.75rem; margin-top: 0.5rem; }
"""


def _effective_pass_rate(summary: MetricSummary) -> float | None:
    """Judge pass-rate when judges scored rows, heuristic pass-rate otherwise."""
    if summary.judge_pass_rate is not None:
        return summary.judge_pass_rate
    return summary.heuristic_pass_rate


def _metric_card(summary: MetricSummary, targets: dict[str, float]) -> str:
    definition = METRICS.get(summary.metric)
    bar = targets.get(definition.targets_key, DEFAULT_PASS_BAR) if definition else DEFAULT_PASS_BAR
    rate = _effective_pass_rate(summary)
    if rate is None:
        state, rate_text, detail = "na", "n/a", "no gradeable rows"
    else:
        state = "pass" if rate >= bar else "fail"
        rate_text = f"{rate * 100:.0f}%"
        source = "judge" if summary.judge_pass_rate is not None else "heuristic"
        detail = f"{source} pass-rate · bar {bar:.2f} · n={summary.n_judge or summary.n_heuristic}"
        if summary.judge_mean_score is not None:
            detail += f" · judge score {summary.judge_mean_score:.2f}"
    description = escape(definition.description) if definition else ""
    return (
        f'<div class="card {state}">'
        f'<div class="name">{escape(summary.metric)}</div>'
        f'<div class="rate">{rate_text}</div>'
        f'<div class="detail">{escape(detail)}</div>'
        f'<div class="desc">{description}</div>'
        f"</div>"
    )


def _num(value: float | int | None, fmt: str = "{:,}") -> str:
    return "n/a" if value is None else fmt.format(value)


def _dollars(value: float | None) -> str:
    return "no price" if value is None else f"${value:.4f}"


def _pct_text(p: Percentile, unit: str, fmt: str) -> str:
    if p.value is None:
        return "n/a"
    return f"{fmt.format(p.value)} {unit} ({p.n} of {p.of})".replace("  ", " ")


def _usage_panel(usage: UsageSummary | None) -> str:
    if usage is None:
        return '<div class="usage"><h2>Cost and latency</h2><p>no usage recorded</p></div>\n'
    rate = "n/a" if usage.hit_rate is None else f"{usage.hit_rate * 100:.0f}%"
    total = _dollars(usage.cost_usd_total)
    if usage.cost_usd_total is not None and usage.n_unpriced:
        total += " (partial)"
    priced = usage.n_with_usage - usage.n_unpriced
    body = "\n".join(
        "<tr>"
        f"<td>{escape(r.id)}</td><td>{escape(r.model or 'n/a')}</td>"
        f"<td>{_num(r.input_tokens)}</td><td>{_num(r.output_tokens)}</td>"
        f"<td>{_num(r.cache_read_tokens)}</td><td>{_num(r.cache_creation_tokens)}</td>"
        f"<td>{'n/a' if r.hit_rate is None else f'{r.hit_rate * 100:.0f}%'}</td>"
        f"<td>{_num(r.ttft_ms, '{:.0f}')}</td><td>{_num(r.tokens_per_second, '{:.1f}')}</td>"
        f"<td>{_dollars(r.cost_usd)}</td></tr>"
        for r in usage.rows
    )
    if usage.prices_as_of:
        footer = f"Prices as of {escape(usage.prices_as_of)}; "
    else:
        footer = "No price table (pricing module not rendered); "
    footer += (
        "cache writes priced as 5-minute; percentiles nearest-rank (at small n, p95 is the max)"
    )
    return (
        '<div class="usage"><h2>Cost and latency</h2>\n'
        f"<p>Tokens: input {usage.input_tokens:,} · output {usage.output_tokens:,} · "
        f"cache read {usage.cache_read_tokens:,} · cache creation {usage.cache_creation_tokens:,} · "
        f"cache-hit rate {rate} · total {total} · {priced} of {usage.n_with_usage} rows priced</p>\n"
        f"<p>{usage.n_with_usage} of {usage.n_interactions} interactions carry usage; "
        "totals and percentiles cover only those.</p>\n"
        f"<p>TTFT p50 {_pct_text(usage.ttft_p50, 'ms', '{:.0f}')} · "
        f"p95 {_pct_text(usage.ttft_p95, 'ms', '{:.0f}')} · "
        f"tokens/s p50 {_pct_text(usage.tps_p50, '', '{:.1f}')} · "
        f"p95 {_pct_text(usage.tps_p95, '', '{:.1f}')}</p>\n"
        "<table><tr><th>id</th><th>model</th><th>input</th><th>output</th><th>cache read</th>"
        "<th>cache creation</th><th>hit rate</th><th>TTFT ms</th><th>tokens/s</th>"
        f"<th>dollars</th></tr>\n{body}\n</table>\n"
        f'<div class="note">{footer}</div></div>\n'
    )


def render_html(report: InteractionReport, targets: dict[str, float] | None = None) -> str:
    targets = targets or {}
    measured = [s for s in report.summaries if _effective_pass_rate(s) is not None]
    overall_pass = bool(measured) and all(
        rate >= targets.get(METRICS[s.metric].targets_key, DEFAULT_PASS_BAR)
        for s in measured
        if (rate := _effective_pass_rate(s)) is not None
    )
    verdict_class = "pass" if overall_pass else "fail"
    verdict_text = "PASS" if overall_pass else "FAIL"
    grading_mode = "heuristics + LLM judges" if report.judges_ran else "heuristics only"
    abstained_note = (
        f" · {report.judge_abstained} judge call(s) returned no verdict"
        if report.judge_abstained
        else ""
    )
    cards = "\n".join(_metric_card(summary, targets) for summary in report.summaries)
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        "<title>Interaction eval report</title>\n"
        f"<style>{_CSS}</style>\n</head>\n<body>\n"
        "<h1>Interaction eval report</h1>\n"
        f'<div class="meta">Generated: {escape(report.generated_at)} · '
        f"{report.n_interactions} interactions · {grading_mode}"
        f"{abstained_note}"
        f"{' · PII redacted' if report.redaction_applied else ''}</div>\n"
        f'<div class="verdict {verdict_class}">{verdict_text}</div>\n'
        f'<div class="cards">\n{cards}\n</div>\n'
        f"{_usage_panel(report.usage)}"
        "</body>\n</html>\n"
    )


def write_report(
    report: InteractionReport,
    output_path: Path,
    targets: dict[str, float] | None = None,
) -> Path:
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(render_html(report, targets), encoding="utf-8")
    return output_path
