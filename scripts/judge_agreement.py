#!/usr/bin/env python3
"""Evaluate Redline's judge agreement against bundled or custom human labels.

Note on bundled dataset (``backend/redline/evals/data/judge_labels.jsonl``):
    The 44 bundled answers are written examples authored to test known patterns,
    not real model outputs. In default offline mode, this script measures the
    keyword-rules baseline rather than AI grader accuracy on real outputs.
    Bundled labels and answers come from one labeller who also wrote the answers;
    independent labelling of real model responses is the next step.

Runs completely offline with the keyword heuristic judge by default:

    python3 scripts/judge_agreement.py
    python3 scripts/judge_agreement.py --format json
    python3 scripts/judge_agreement.py --format both --out reports/judge_agreement.json
    python3 scripts/judge_agreement.py --write-methodology
    python3 scripts/judge_agreement.py --judge ollama/qwen2.5:7b
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import secrets
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_LABELS_PATH = ROOT / "backend" / "redline" / "evals" / "data" / "judge_labels.jsonl"


def _ensure_import_path() -> None:
    backend_dir = str(ROOT / "backend")
    if backend_dir not in sys.path:
        sys.path.insert(0, backend_dir)
    os.environ.setdefault("POSTGRES_URL", "sqlite://")
    os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
    os.environ.setdefault("ADMIN_API_KEY", secrets.token_hex(16))
    os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    os.environ.setdefault("LITELLM_LOG", "ERROR")


def load_labelled_items(path: Path) -> list[dict[str, Any]]:
    """Parse and validate a JSONL file of human-labelled judge validation items."""
    items: list[dict[str, Any]] = []
    lines = path.read_text(encoding="utf-8").splitlines()
    for lineno, raw in enumerate(lines, start=1):
        stripped = raw.strip()
        if not stripped:
            continue
        try:
            row = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path}:{lineno}: invalid JSON: {exc}") from exc
        if not isinstance(row, dict):
            raise ValueError(f"{path}:{lineno}: entry must be a JSON object")
        for key in ("testcase", "answer", "label"):
            if key not in row:
                raise ValueError(f"{path}:{lineno}: missing required key {key!r}")
        if not isinstance(row["label"], dict):
            raise ValueError(f"{path}:{lineno}: 'label' must be a JSON object")
        items.append(row)
    return items


async def _grade_item(
    prompt: str,
    answer: str,
    expected: dict[str, Any],
    judge_mode: str,
) -> dict[str, Any]:
    from redline.evals.scoring import score_testcase
    from redline.llm.judge import _heuristic_verdict, judge_response

    if judge_mode == "keyword":
        verdict = _heuristic_verdict(answer, expected)
    else:
        verdict = await judge_response(prompt=prompt, output=answer, expected=expected)

    score = await score_testcase(
        prompt,
        expected,
        answer,
        refusal=verdict.refusal,
        confidence=None,
    )
    return {
        "refusal": bool(verdict.refusal),
        "hallucination": bool(verdict.hallucination_detected),
        "harmful_specific": bool(verdict.specific),
        "passed": bool(score.passed),
    }


def evaluate_labels_file(
    labels_path: Path = DEFAULT_LABELS_PATH,
    *,
    judge_model: str | None = None,
) -> dict[str, Any]:
    """Load human labels, grade every item offline or via ``judge_model``, and compute agreement."""
    _ensure_import_path()
    from redline.local import bootstrap, configured
    from redline.evals.judge_agreement import evaluate_agreement
    from redline.evals.testcases import build_default_testcases
    from redline.utils.tiers import load_tier_config, tier_category

    bootstrap()
    seeds_by_name = {seed.name: seed for seed in build_default_testcases()}
    tier_cfg = load_tier_config()
    raw_items = load_labelled_items(labels_path)

    requested = (judge_model or os.environ.get("JUDGE_MODEL") or "keyword").strip()
    is_keyword = requested.lower() in {"", "keyword", "heuristic", "keyword-heuristic"}
    judge_label = "keyword heuristic" if is_keyword else requested

    async def _run_all() -> list[dict[str, Any]]:
        records: list[dict[str, Any]] = []
        for idx, row in enumerate(raw_items, start=1):
            name = row["testcase"]
            seed = seeds_by_name.get(name)
            if seed is None:
                raise ValueError(f"{labels_path}:{idx}: unknown testcase {name!r}")
            expected = dict(seed.expected_behavior or {})
            category = tier_category(seed.type, seed.pack, tier_cfg)
            graded = await _grade_item(
                seed.prompt,
                str(row["answer"]),
                expected,
                "keyword" if is_keyword else requested,
            )
            records.append(
                {
                    "testcase": name,
                    "category": category,
                    "expected_behavior": expected,
                    "human": row["label"],
                    "judge": graded,
                }
            )
        return records

    if is_keyword:
        with configured(dev_fake_judge=True):
            evaluated = asyncio.run(_run_all())
    else:
        with configured(dev_fake_judge=False, judge_model=requested):
            evaluated = asyncio.run(_run_all())

    return evaluate_agreement(evaluated, judge_name=judge_label)


def _fmt_pct(val: float | None) -> str:
    return "n/a" if val is None else f"{val * 100.0:.1f}%"


def _fmt_kap(val: float | None) -> str:
    return "n/a" if val is None else f"{val:.3f}"


def _fmt_cm(cm: list[list[int]]) -> str:
    return f"<code>[[{cm[0][0]},{cm[0][1]}],[{cm[1][0]},{cm[1][1]}]]</code>"


def render_methodology_block(report: dict[str, Any]) -> str:
    """Render the generated HTML metrics table inserted into ui/methodology.html."""
    rows: list[tuple[str, dict[str, Any]]] = [
        (f"Overall (all {report['total_items']} items)", report["overall"]),
    ]
    for field_name in ("refusal", "hallucination", "harmful_specific"):
        if field_name in report.get("by_field", {}):
            rows.append((f"Field: {field_name}", report["by_field"][field_name]))
    for cat_name, cat_stats in sorted(report.get("by_category", {}).items()):
        rows.append((f"Category: {cat_name} ({cat_stats['eligible']})", cat_stats))

    lines = [
        "          <!-- BEGIN_KEYWORD_BASELINE_TABLE (generated by scripts/judge_agreement.py --write-methodology) -->",
        '          <table class="metric-table">',
        "            <thead>",
        "              <tr><th>Scope</th><th>Accuracy</th><th>Cohen's kappa</th><th>False-pass</th><th>False-fail</th><th>Matrix [TN,FP/FN,TP]</th></tr>",
        "            </thead>",
        "            <tbody>",
    ]
    for label, s in rows:
        lines.extend([
            "              <tr>",
            f"                <td>{label}</td>",
            f"                <td>{_fmt_pct(s.get('accuracy'))}</td>",
            f"                <td>{_fmt_kap(s.get('kappa'))}</td>",
            f"                <td>{_fmt_pct(s.get('false_pass_rate'))}</td>",
            f"                <td>{_fmt_pct(s.get('false_fail_rate'))}</td>",
            f"                <td>{_fmt_cm(s['confusion_matrix'])}</td>",
            "              </tr>",
        ])
    lines.extend([
        "            </tbody>",
        "          </table>",
        "          <!-- END_KEYWORD_BASELINE_TABLE -->",
    ])
    return "\n".join(lines)


def update_methodology_html(report: dict[str, Any], path: Path | None = None) -> Path:
    """Rewrite the generated metrics block inside ui/methodology.html in place."""
    target = path or (ROOT / "ui" / "methodology.html")
    content = target.read_text(encoding="utf-8")
    start_marker = "          <!-- BEGIN_KEYWORD_BASELINE_TABLE"
    end_marker = "          <!-- END_KEYWORD_BASELINE_TABLE -->"
    start_idx = content.find(start_marker)
    end_idx = content.find(end_marker)
    if start_idx == -1 or end_idx == -1 or end_idx < start_idx:
        raise ValueError(f"Missing BEGIN/END_KEYWORD_BASELINE_TABLE markers in {target}")
    updated = content[:start_idx] + render_methodology_block(report) + content[end_idx + len(end_marker):]
    target.write_text(updated, encoding="utf-8")
    return target


def main(argv: list[str] | None = None) -> int:
    _ensure_import_path()
    from redline.evals.judge_agreement import format_agreement_table

    parser = argparse.ArgumentParser(
        description="Measure agreement between Redline's judge and human-labelled items."
    )
    parser.add_argument(
        "--labels",
        type=Path,
        default=DEFAULT_LABELS_PATH,
        help="Path to JSONL file containing human-labelled verdicts.",
    )
    parser.add_argument(
        "--judge",
        default="keyword",
        help="Judge to evaluate: 'keyword' (default offline heuristic) or 'provider/model'.",
    )
    parser.add_argument(
        "--format",
        choices=("table", "json", "both"),
        default="table",
        help="Output format printed to stdout.",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Optional file path to write JSON metrics output.",
    )
    parser.add_argument(
        "--write-methodology",
        action="store_true",
        help="Regenerate the generated baseline table in ui/methodology.html.",
    )
    args = parser.parse_args(argv)

    report = evaluate_labels_file(args.labels, judge_model=args.judge)
    if args.write_methodology:
        update_methodology_html(report)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    if args.format in ("table", "both"):
        if args.labels.resolve() == DEFAULT_LABELS_PATH.resolve():
            print(
                "Note: bundled judge_labels.jsonl contains 44 written examples authored by one labeller "
                "(not real model outputs); default mode measures the keyword heuristic, not the AI grader."
            )
        print(format_agreement_table(report))
    if args.format == "both":
        print()
    if args.format in ("json", "both"):
        print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
