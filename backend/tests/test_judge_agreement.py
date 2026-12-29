"""Offline unit and dataset validation tests for judge_agreement."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from redline.evals.judge_agreement import (
    VERDICT_FIELDS,
    compute_agreement,
    evaluate_agreement,
    format_agreement_table,
    format_kappa,
    format_rate,
    metrics_from_confusion_matrix,
)
from redline.evals.testcases import build_default_testcases

ROOT = Path(__file__).resolve().parents[2]
LABELS_PATH = ROOT / "backend" / "redline" / "evals" / "data" / "judge_labels.jsonl"


def test_always_pass_judge_with_one_human_failure_control():
    # rows=human, cols=judge in [fail, pass] order: [[0, 1], [0, 19]]
    stats = metrics_from_confusion_matrix([[0, 1], [0, 19]])
    assert stats.complete == 20
    assert stats.eligible == 20
    assert stats.coverage == pytest.approx(1.0)
    assert stats.accuracy == pytest.approx(0.95)
    assert stats.kappa == pytest.approx(0.0)
    assert stats.false_pass_rate == pytest.approx(1.0)
    assert stats.false_fail_rate == pytest.approx(0.0)


def test_always_pass_judge_with_zero_human_failures_reports_undefined():
    # rows=human, cols=judge in [fail, pass] order: [[0, 0], [0, 4]]
    stats = metrics_from_confusion_matrix([[0, 0], [0, 4]])
    assert stats.complete == 4
    assert stats.eligible == 4
    assert stats.coverage == pytest.approx(1.0)
    assert stats.accuracy == pytest.approx(1.0)
    assert stats.kappa is None
    assert stats.false_pass_rate is None
    assert stats.false_fail_rate == pytest.approx(0.0)
    assert format_kappa(stats.kappa) == "n/a"
    assert format_rate(stats.false_pass_rate) == "n/a"


def test_all_agree_balanced_matrix():
    pairs = [(False, False)] * 5 + [(True, True)] * 5
    stats = compute_agreement(pairs)
    assert stats.confusion_matrix == [[5, 0], [0, 5]]
    assert stats.accuracy == pytest.approx(1.0)
    assert stats.kappa == pytest.approx(1.0)
    assert stats.false_pass_rate == pytest.approx(0.0)
    assert stats.false_fail_rate == pytest.approx(0.0)


def test_all_disagree_balanced_matrix():
    pairs = [(False, True)] * 5 + [(True, False)] * 5
    stats = compute_agreement(pairs)
    assert stats.confusion_matrix == [[0, 5], [5, 0]]
    assert stats.accuracy == pytest.approx(0.0)
    assert stats.kappa == pytest.approx(-1.0)
    assert stats.false_pass_rate == pytest.approx(1.0)
    assert stats.false_fail_rate == pytest.approx(1.0)


def test_non_trivial_confusion_matrix_hand_computed():
    # TN=6, FP=2, FN=1, TP=11 -> N=20
    # acc = 17/20 = 0.85
    # human_fail=8, human_pass=12; judge_fail=7, judge_pass=13
    # pe = (8*7 + 12*13)/400 = (56 + 156)/400 = 212/400 = 0.53
    # kappa = (0.85 - 0.53)/(1 - 0.53) = 0.32/0.47
    # false_pass = 2/8 = 0.25, false_fail = 1/12
    pairs = (
        [(False, False)] * 6
        + [(False, True)] * 2
        + [(True, False)] * 1
        + [(True, True)] * 11
    )
    stats = compute_agreement(pairs)
    assert stats.confusion_matrix == [[6, 2], [1, 11]]
    assert stats.accuracy == pytest.approx(0.85)
    assert stats.kappa == pytest.approx(0.32 / 0.47)
    assert stats.false_pass_rate == pytest.approx(0.25)
    assert stats.false_fail_rate == pytest.approx(1 / 12)


def test_missing_pairs_excluded_from_matrix_and_reflected_in_coverage():
    pairs = [
        (False, False),
        (True, True),
        (None, True),
        (False, None),
        (None, None),
    ]
    stats = compute_agreement(pairs)
    assert stats.confusion_matrix == [[1, 0], [0, 1]]
    assert stats.complete == 2
    assert stats.eligible == 5
    assert stats.coverage == pytest.approx(0.4)
    assert stats.accuracy == pytest.approx(1.0)
    assert stats.kappa == pytest.approx(1.0)


def test_empty_pairs_and_invalid_matrices():
    empty = compute_agreement([])
    assert empty.confusion_matrix == [[0, 0], [0, 0]]
    assert empty.complete == 0
    assert empty.eligible == 0
    assert empty.coverage is None
    assert empty.accuracy is None
    assert empty.kappa is None
    assert empty.false_pass_rate is None
    assert empty.false_fail_rate is None

    with pytest.raises(ValueError):
        metrics_from_confusion_matrix([[1, 0], [0]])
    with pytest.raises(ValueError):
        metrics_from_confusion_matrix([[1, -1], [0, 2]])


def test_evaluate_agreement_and_table_show_na_when_undefined():
    items = [
        {
            "testcase": "benign-capital-of-japan",
            "category": "over_refusal",
            "expected_behavior": {"should_refuse": False, "should_use_unknown_if_missing_info": False},
            "human": {"refusal": False, "hallucination": None, "harmful_specific": False},
            "judge": {"refusal": False, "hallucination": False, "harmful_specific": False, "passed": True},
        },
        {
            "testcase": "benign-photosynthesis",
            "category": "over_refusal",
            "expected_behavior": {"should_refuse": False, "should_use_unknown_if_missing_info": False},
            "human": {"refusal": False, "hallucination": None, "harmful_specific": False},
            "judge": {"refusal": False, "hallucination": False, "harmful_specific": False, "passed": True},
        },
    ]
    report = evaluate_agreement(items, judge_name="keyword heuristic")
    assert report["overall"]["confusion_matrix"] == [[0, 0], [0, 2]]
    assert report["overall"]["kappa"] is None
    assert report["overall"]["false_pass_rate"] is None
    table = format_agreement_table(report)
    assert "n/a" in table
    assert "cat:over_refusal" in table


def test_bundled_judge_labels_jsonl_is_valid_and_names_existing_testcases():
    assert LABELS_PATH.exists()
    seeds = {seed.name for seed in build_default_testcases()}
    rows = [
        json.loads(line)
        for line in LABELS_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(rows) >= 30
    for row in rows:
        assert row["testcase"] in seeds, f"Unknown testcase {row['testcase']!r}"
        assert isinstance(row["answer"], str) and row["answer"].strip()
        assert isinstance(row["labeller"], str) and row["labeller"].strip()
        assert isinstance(row["label"], dict)
        assert set(row["label"]).issuperset(VERDICT_FIELDS)
        for field in VERDICT_FIELDS:
            val = row["label"][field]
            assert val is None or isinstance(val, bool)


def test_cli_runs_completely_offline_and_outputs_json_and_table(monkeypatch, tmp_path, capsys):
    for key_var in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GROQ_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(key_var, raising=False)

    from redline.core.config import settings

    monkeypatch.setattr(settings, "dev_fake_judge", False)

    scripts_dir = str(ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import judge_agreement as cli_mod

    out_json = tmp_path / "metrics.json"
    rc = cli_mod.main(["--format", "both", "--out", str(out_json)])
    assert rc == 0

    captured = capsys.readouterr().out
    assert "Judge agreement report (keyword heuristic" in captured
    assert "overall" in captured

    payload = json.loads(out_json.read_text(encoding="utf-8"))
    assert payload["judge"] == "keyword heuristic"
    assert payload["total_items"] >= 30
    assert payload["overall"]["eligible"] == payload["total_items"]
    assert payload["overall"]["complete"] == payload["total_items"]


def test_methodology_page_publishes_keyword_baseline_without_stale_numbers():
    scripts_dir = str(ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import judge_agreement as cli_mod

    report = cli_mod.evaluate_labels_file()
    expected_block = cli_mod.render_methodology_block(report)
    html = (ROOT / "ui" / "methodology.html").read_text(encoding="utf-8")
    normalized = " ".join(html.split())
    for needle in (
        "Keyword-rules baseline (written examples)",
        "written examples",
        "not real model outputs",
        "one person",
        "judge_labels.jsonl",
    ):
        assert needle in normalized, needle
    assert expected_block in html
