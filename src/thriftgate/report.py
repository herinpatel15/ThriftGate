"""Turns replay results into numbers and a Markdown report. No models and no network here."""

import math
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from typing import Any

SETUPS = ("local", "hosted", "auto")
TITLES = {"local": "Local only", "hosted": "Hosted only", "auto": "Routed"}


@dataclass(frozen=True)
class Result:
    """One task, answered once by one setup."""

    setup: str
    task_id: str
    task_type: str
    repeat: int
    seconds: float  # what the caller waited, including checks and any second try
    check_passed: bool  # the check that the gateway uses to decide
    correct: bool  # the stricter grade, which the gateway never sees
    escalated: bool
    simulated: bool  # a simulated model took part
    prompt_tokens: int | None
    completion_tokens: int | None
    cost_usd: float | None  # None means unknown
    models: tuple[str, ...]
    error: str | None
    answer: str | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Summary:
    runs: int
    correct: int
    check_passed: int
    missed: int  # the check said yes, but the answer was wrong
    escalated: int
    errors: int
    cost_usd: float  # the costs that we know
    unknown_costs: int  # runs with an unknown cost, so the real total can be higher
    median_seconds: float
    p95_seconds: float
    simulated: bool


def percentile(values: Sequence[float], percent: float) -> float:
    """Nearest rank: the smallest value that at least `percent` of the values do not pass."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(len(ordered) * percent / 100) - 1)]


def summarise(results: Sequence[Result]) -> Summary:
    costs = [r.cost_usd for r in results]
    seconds = [r.seconds for r in results]
    return Summary(
        runs=len(results),
        correct=sum(r.correct for r in results),
        check_passed=sum(r.check_passed for r in results),
        missed=sum(r.check_passed and not r.correct for r in results),
        escalated=sum(r.escalated for r in results),
        errors=sum(r.error is not None for r in results),
        cost_usd=math.fsum(c for c in costs if c is not None),
        unknown_costs=costs.count(None),
        median_seconds=percentile(seconds, 50),
        p95_seconds=percentile(seconds, 95),
        simulated=any(r.simulated for r in results),
    )


def _share(part: int, whole: int) -> str:
    return f"{part}/{whole} ({100 * part / whole:.0f}%)"


def _money(s: Summary) -> str:
    if s.simulated or s.unknown_costs == s.runs:
        return "unknown"
    if s.unknown_costs:
        return f"at least ${s.cost_usd:.6f} ({s.unknown_costs} unknown)"
    return f"${s.cost_usd:.6f}"


def _comparison(hosted: Summary, routed: Summary) -> list[str]:
    """Routed against hosted only. Always show the saving together with the quality."""
    points = 100 * (routed.correct / routed.runs - hosted.correct / hosted.runs)
    lines = [f"- **Quality:** {points:+.1f} points in the correct rate."]
    if hosted.cost_usd and not hosted.unknown_costs and not routed.unknown_costs:
        change = 100 * (routed.cost_usd / hosted.cost_usd - 1)
        lines.append(f"- **Cost:** {change:+.1f}%.")
    else:
        lines.append("- **Cost:** cannot be compared, because a cost is unknown or zero.")
    slower = routed.p95_seconds - hosted.p95_seconds
    lines.append(f"- **Slow requests:** {slower:+.2f} s at the slowest 5%.")
    return lines


def build_report(results: Sequence[Result], facts: dict[str, str]) -> str:
    groups = {s: [r for r in results if r.setup == s] for s in SETUPS}
    summaries = {s: summarise(group) for s, group in groups.items() if group}
    simulated = any(s.simulated for s in summaries.values())

    lines = ["# ThriftGate replay report", ""]
    if simulated:
        lines += [
            "> **This is a test run, not a result.** The hosted model was simulated, so every",
            "> number marked with * is meaningless. Only the local numbers are real. Connect a",
            "> real hosted model and run the replay again before you share anything.",
            "",
        ]
    lines += [
        "| Setup | Correct | Provider cost | Slowest 5% | Median | Moved up | Errors |",
        "|---|---|---|---|---|---|---|",
    ]
    for setup, s in summaries.items():
        star = "*" if s.simulated else ""
        moved = _share(s.escalated, s.runs) if setup == "auto" else "-"
        lines.append(
            f"| {TITLES[setup]}{star} | {_share(s.correct, s.runs)}{star} "
            f"| {_money(s)}{star} | {s.p95_seconds:.2f} s{star} "
            f"| {s.median_seconds:.2f} s{star} | {moved} | {s.errors} |"
        )

    if "hosted" in summaries and "auto" in summaries and not simulated:
        lines += ["", "## Routed compared with hosted only", ""]
        lines += _comparison(summaries["hosted"], summaries["auto"])

    lines += [
        "",
        "## Can we trust the checks?",
        "",
        "The gateway sees only its own check. Afterwards, a stricter grade looks for the right",
        'answer. "Missed" counts wrong answers that the check let through.',
        "",
        "| Setup | Check passed | Correct | Missed |",
        "|---|---|---|---|",
    ]
    for setup, s in summaries.items():
        star = "*" if s.simulated else ""
        lines.append(
            f"| {TITLES[setup]}{star} | {_share(s.check_passed, s.runs)}{star} "
            f"| {_share(s.correct, s.runs)}{star} | {s.missed}{star} |"
        )

    types = sorted({r.task_type for r in results})
    lines += ["", "## Correct answers by task type", ""]
    lines.append("| Setup | " + " | ".join(types) + " |")
    lines.append("|---" * (len(types) + 1) + "|")
    for setup, s in summaries.items():
        cells = []
        for task_type in types:
            part = [r for r in groups[setup] if r.task_type == task_type]
            cells.append(_share(sum(r.correct for r in part), len(part)) if part else "-")
        star = "*" if s.simulated else ""
        lines.append(f"| {TITLES[setup]}{star} | " + " | ".join(cells) + " |")

    lines += ["", "## How this was measured", ""]
    lines += [f"- {name}: {value}" for name, value in facts.items()]
    lines += [
        "- Time is what the caller waited: the model, the check and any second try.",
        '- "Slowest 5%" is the 95th percentile: 95% of the requests were at least this fast.',
        "- Provider cost leaves out electricity and hardware. Local answers count as $0.",
        "- Requests ran one at a time. Errors count as not correct.",
        "- The tasks were written for this project and are few, so small differences between",
        "  setups can be luck. The numbers hold only for these tasks, models and this computer.",
        "",
    ]
    return "\n".join(lines)
