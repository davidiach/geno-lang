"""Regression checks for experiment comparisons and multiple testing."""

import json
from collections import Counter
from itertools import permutations
from math import erfc, exp, nextafter, sqrt

import pytest

pytest.importorskip("yaml", reason="pyyaml required for the benchmark corpus")

from analysis.analyzer import ResultsAnalyzer
from analysis.report_generator import ReportGenerator
from analysis.statistics import (
    PairedOutcomes,
    StatisticalTests,
    paired_problem_outcomes,
    problem_passes,
)
from benchmark.loader import load_all_problems
from benchmark.runner import EvaluationResult
from experiment.metrics import (
    ComparisonMetrics,
    MetricsSummary,
    compare_results,
    compute_difficulty_breakdown,
    format_metrics_report,
)
from experiment.runner import ExperimentConfig, ExperimentRunner


def _analyze(*conditions):
    """Analyze (model, language, [(problem_id, error_category), ...]) conditions."""
    generations, evaluations = [], []
    for model, language, outcomes in conditions:
        for problem_id, category in outcomes:
            generations.append(
                {
                    "model": model,
                    "language": language,
                    "problem_id": problem_id,
                    "trial": 0,
                }
            )
            evaluations.append(
                {"all_passed": category == "none", "error_category": category}
            )
    analyzer = ResultsAnalyzer({"generations": generations, "evaluations": evaluations})
    analyzer.run_all_analyses()
    return analyzer


def _outcomes(**counts):
    names = [name for name, count in counts.items() for _ in range(count)]
    return [(f"P{i}", name) for i, name in enumerate(names)]


def test_unevaluated_or_failed_program_is_not_a_passing_solution():
    result = EvaluationResult("P1", "geno", "")
    assert not result.all_passed
    result.parsed = result.type_checked = True
    assert not result.all_passed
    result.visible_passed = result.visible_total = 1
    assert result.all_passed
    result.type_checked = False
    assert not result.all_passed


def test_fdr_adjustment_is_invariant_to_input_order():
    stats = StatisticalTests()
    expected = {0.01: 0.03, 0.04: 0.06, 0.9: 0.9}
    for values in permutations(expected):
        results = stats.fdr_correction(list(values))
        assert [p for p, _ in results] == pytest.approx([expected[p] for p in values])
        assert [reject for _, reject in results] == [p == 0.01 for p in values]


def test_bonferroni_returns_adjusted_probabilities():
    result = StatisticalTests().bonferroni_correction([0.01, 0.04, 0.9])
    assert [p for p, _ in result] == pytest.approx([0.03, 0.12, 1.0])
    assert [reject for _, reject in result] == [True, False, False]


def test_bonferroni_preserves_strict_cutoff_despite_rounding():
    alpha = 0.05
    cutoff = alpha / 19
    values = [nextafter(cutoff, 0.0), cutoff, nextafter(cutoff, 1.0)] + [1.0] * 16
    result = StatisticalTests().bonferroni_correction(values, alpha=alpha)
    assert [reject for _, reject in result[:3]] == [True, False, False]
    assert [p for p, _ in result] == [min(1.0, p * 19) for p in values]


@pytest.mark.parametrize("method", ["bonferroni_correction", "fdr_correction"])
def test_multiple_testing_empty_and_explicit_zero_alpha(method):
    correction = getattr(StatisticalTests(), method)
    assert correction([]) == []
    assert correction([0.01], alpha=0.0) == [(0.01, False)]


def test_identical_conditions_do_not_report_significance():
    result = EvaluationResult("P1", "geno", "", visible_total=1)
    comparison = compare_results([result], [result])
    assert comparison.mcnemar_statistic == 0.0
    assert comparison.mcnemar_pvalue == 1.0


def test_empty_comparison_has_no_evidence_of_a_difference():
    comparison = compare_results([], [])
    assert comparison.pass_rate_a == comparison.pass_rate_b == 0.0
    assert comparison.mcnemar_pvalue == 1.0


def test_comparison_rejects_misaligned_problems():
    a = EvaluationResult("P1", "geno", "")
    b = EvaluationResult("P2", "python", "")
    with pytest.raises(ValueError, match="align"):
        compare_results([a], [b])
    with pytest.raises(ValueError, match="length"):
        compare_results([a], [])


def test_analysis_uses_only_complete_language_pairs():
    analyzer = ResultsAnalyzer(
        {
            "generation_results": [
                {"model": "m", "problem_id": "P1", "trial": 0, "language": "geno"},
                {"model": "m", "problem_id": "P1", "trial": 0, "language": "python"},
                {"model": "m", "problem_id": "P2", "trial": 0, "language": "geno"},
            ],
            "evaluation_results": [{"all_passed": True}] * 3,
        }
    )
    analyzer.load_data()
    analyzer._compute_primary_comparison()
    comparison = analyzer.analysis_results.primary_comparison["m"]
    assert comparison["n_problem_trials"] == comparison["unique_problems"] == 1
    assert comparison["geno_pass_rate"] == comparison["python_pass_rate"] == 1.0
    assert comparison["contingency"]["geno_only"] == 0


@pytest.mark.parametrize("language", ["geno", "python"])
def test_analysis_omits_models_without_complete_pairs(language):
    analyzer = ResultsAnalyzer(
        {
            "generation_results": [
                {"model": "paired", "problem_id": "P1", "language": "geno"},
                {"model": "paired", "problem_id": "P1", "language": "python"},
                {"model": "unpaired", "problem_id": "P1", "language": language},
            ],
            "evaluation_results": [{"all_passed": True}] * 3,
        }
    )
    analyzer.load_data()
    analyzer._compute_primary_comparison()
    assert set(analyzer.analysis_results.primary_comparison) == {"paired"}


@pytest.mark.parametrize(
    ("observed", "statistic", "p_value", "cramers_v"),
    [
        # A 2x2 table has the closed form n(ad - bc)^2 / (product of the margins)
        # and p = erfc(sqrt(x / 2)).
        (
            [[10, 90], [22, 78]],
            200 * (10 * 78 - 90 * 22) ** 2 / (100 * 100 * 32 * 168),
            0.0206375582439722,
            sqrt(200 * 1200**2 / (100 * 100 * 32 * 168) / 200),
        ),
        (
            [[0, 10, 0, 90, 0], [0, 22, 0, 78, 0]],
            5.357142857142857,
            0.02063755824,
            None,
        ),
        ([[10, 90], [0, 0], [22, 78]], 5.357142857142857, 0.02063755824, None),
        # Two degrees of freedom: p = exp(-x / 2).
        ([[10, 20, 0, 30], [20, 20, 0, 20]], 16 / 3, exp(-8 / 3), sqrt(16 / 3 / 120)),
        ([[0, 5], [0, 7]], 0.0, 1.0, 0.0),
        ([[3, 5], [0, 0]], 0.0, 1.0, 0.0),
        ([[0, 0], [0, 0]], 0.0, 1.0, 0.0),
    ],
)
def test_chi_square_ignores_empty_rows_and_columns(
    observed, statistic, p_value, cramers_v
):
    result = StatisticalTests().chi_square_test(observed)
    assert result.statistic == pytest.approx(statistic)
    assert result.p_value == pytest.approx(p_value)
    assert result.significant == (p_value < 0.05)
    if cramers_v is not None:
        assert result.effect_size == pytest.approx(cramers_v)


@pytest.mark.parametrize("bad", ["wrong_answer", "timeout", "incomplete"])
def test_report_error_table_covers_every_category(bad):
    analyzer = _analyze(
        ("m", "geno", _outcomes(none=90, **{bad: 10})),
        ("m", "python", _outcomes(none=78, **{bad: 22})),
    )
    report = ReportGenerator(analyzer).generate_full_report()
    section = report[report.index("H0: Error distribution") :]
    assert erfc(sqrt(5.357142857142857 / 2)) == pytest.approx(0.0206, abs=5e-5)
    assert "Chi-square statistic: 5.3571\n  P-value: 0.0206" in section
    assert "Interpretation: Variables are dependent" in section
    reductions = analyzer.analysis_results.error_analysis["reductions"]["m"]
    assert reductions[bad] == pytest.approx(12 / 22)


def test_report_confidence_interval_uses_the_exact_pass_count():
    # 0.29 * 100 is 28.999999999999996 in binary floating point.
    analyzer = _analyze(("m", "geno", _outcomes(none=29, syntax=71)))
    z, n, p = 1.959963984540054, 100, 0.29
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    margin = z * sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    expected = f"m_geno: 29.0% (95% CI: {centre - margin:.1%} - {centre + margin:.1%})"
    assert expected == "m_geno: 29.0% (95% CI: 21.0% - 38.5%)"
    assert expected in ReportGenerator(analyzer).generate_full_report()


@pytest.mark.parametrize(
    ("a_only", "b_only", "g", "label"),
    [
        (600, 400, 0.6 - 0.5, "small"),
        (400, 600, 0.5 - 0.6, "small"),
        (6000, 4000, 0.1, "small"),
        (7000, 3000, 0.2, "medium"),
        (100, 0, 0.5, "large"),
        (52000, 48000, 0.02, "negligible"),
    ],
)
def test_cohens_g_is_the_distance_from_one_half(a_only, b_only, g, label):
    result = StatisticalTests().mcnemar_test(0, a_only, b_only, 0)
    assert result.effect_size == pytest.approx(g)
    assert f"({label} effect)" in result.interpretation


@pytest.mark.parametrize(
    ("geno_only", "python_only", "statistic", "g"),
    # (|b - c| - 1)^2 / (b + c), and no less than 0 when b and c are equal.
    [(5, 5, 0.0, 0.0), (6, 4, 0.1, 0.1), (9, 1, 4.9, 0.4), (0, 0, 0.0, 0.0)],
)
def test_analyzer_shares_the_mcnemar_and_effect_size_formulas(
    geno_only, python_only, statistic, g
):
    analyzer = _analyze(
        ("m", "geno", _outcomes(none=geno_only, syntax=python_only)),
        ("m", "python", _outcomes(syntax=geno_only, none=python_only)),
        ("m", "geno", [("PX", "none")]),
        ("m", "python", [("PX", "none")]),
    )
    comparison = analyzer.analysis_results.primary_comparison["m"]
    assert comparison["mcnemar_statistic"] == pytest.approx(statistic)
    assert comparison["cohens_g"] == pytest.approx(g)


def test_markdown_difficulty_table_has_every_condition_and_tier():
    by_tier = {p.difficulty.value: p.id for p in load_all_problems("all")}
    ids = [by_tier["easy"], by_tier["expert"], "NOT-A-PROBLEM"]
    analyzer = _analyze(
        *(
            (model, language, [(i, "none" if language == winner else "type")])
            for model, winner in (("m1", "geno"), ("m2", "python"))
            for language in ("geno", "python")
            for i in ids
        )
    )
    report = ReportGenerator(analyzer).generate_markdown_report()
    section = report[report.index("## Results by Difficulty") :]
    rates = "| 100.0% | 0.0% | 0.0% | 100.0% |"
    assert section.split("\n")[2:7] == [
        "| Difficulty | m1_geno | m1_python | m2_geno | m2_python |",
        "|------------|--------|--------|--------|--------|",
        f"| Easy {rates}",
        f"| Expert {rates}",
        f"| Unknown {rates}",
    ]
    assert "UNKNOWN" in ReportGenerator(analyzer).generate_full_report()
    assert "UNKNOWN" in analyzer.get_summary_table()


def test_reports_state_the_size_of_the_corpus():
    from scripts.analyze_results import generate_demo_report

    problems = load_all_problems()
    tiers = Counter(p.difficulty.value for p in problems)
    report = ReportGenerator(_analyze()).generate_full_report()
    assert f"consists of {len(problems)} problems" in report
    for tier, count in tiers.items():
        assert f"• {tier.capitalize()}: {count} problems" in report
    assert f"{len(problems)} benchmark problems" in generate_demo_report()


@pytest.mark.parametrize(
    ("passes_a", "passes_b", "value", "text"),
    [
        (2, 0, None, "Relative improvement: n/a (baseline is 0%)"),
        (0, 0, 0.0, "Relative improvement: +0.0%"),
        (2, 1, 1.0, "Relative improvement: +100.0%"),
    ],
)
def test_relative_improvement_is_valid_json(
    tmp_path, passes_a, passes_b, value, text, capsys
):
    def results(language, passes):
        return [
            EvaluationResult(
                f"P{i}",
                language,
                "",
                parsed=True,
                type_checked=True,
                visible_total=1,
                visible_passed=int(i < passes),
            )
            for i in range(2)
        ]

    comparison = compare_results(results("geno", passes_a), results("python", passes_b))
    summary = MetricsSummary().to_dict()
    runner = ExperimentRunner(
        ExperimentConfig(experiment_id="json", models=["m"], problems=[])
    )
    runner.run_data.metrics = {
        "m_geno": summary,
        "m_python": summary,
        "m_comparison": comparison.to_dict(),
    }
    runner.save_results(str(tmp_path))

    def reject(constant):
        raise AssertionError(f"{constant} is not JSON")

    saved = json.loads((tmp_path / "metrics.json").read_text(), parse_constant=reject)
    assert saved["m_comparison"]["relative_improvement"] == value
    assert text in (tmp_path / "report.txt").read_text(encoding="utf-8")

    analyzer = _analyze(
        *(
            (
                "m",
                language,
                [(f"P{i}", "none" if i < passes else "type") for i in range(2)],
            )
            for language, passes in (("geno", passes_a), ("python", passes_b))
        )
    )
    analysis = analyzer.analysis_results.primary_comparison["m"]
    assert analysis["relative_improvement"] == value
    assert text in analyzer.get_summary_table()
    assert text in ReportGenerator(analyzer).generate_full_report()


def test_metrics_report_prints_the_difference_of_each_rate():
    rates = {
        "parse_success_rate": (1.0, 0.25, "+75.0%"),
        "typecheck_success_rate": (0.5, 0.75, "-25.0%"),
        "visible_pass_rate": (0.5, 0.5, "+0.0%"),
        "hidden_pass_rate": (0.4, 0.1, "+30.0%"),
        "overall_pass_rate": (0.3, 0.2, "+10.0%"),
    }
    report = format_metrics_report(
        MetricsSummary(**{name: geno for name, (geno, _, _) in rates.items()}),
        MetricsSummary(**{name: python for name, (_, python, _) in rates.items()}),
        ComparisonMetrics(),
    )
    rows = [line.split() for line in report.split("\n") if " Rate " in line]
    assert [row[-1] for row in rows] == [diff for _, _, diff in rates.values()]


def _trials(problems, trials):
    """(problem id, passed) results of *trials* runs of every problem."""
    return [
        EvaluationResult(
            problem_id,
            "",
            "",
            parsed=True,
            type_checked=True,
            visible_total=1,
            visible_passed=int(passed),
        )
        for problem_id, passed in problems
        for _ in range(trials)
    ]


# McNemar's chi-square with continuity correction for b discordant problems of
# one kind and none of the other is (b - 1)^2 / b with one degree of freedom:
# 25/6 for 6 problems gives p = 0.0412, and 81/10 for 10 gives p = 0.00443.
@pytest.mark.parametrize("trials", [1, 3, 5])
@pytest.mark.parametrize(
    ("geno_only", "both", "statistic", "pvalue"),
    [(6, 0, 25 / 6, 0.04122683), (10, 20, 81 / 10, 0.00442653)],
)
def test_repeated_trials_add_no_evidence(trials, geno_only, both, statistic, pvalue):
    names = [f"P{i}" for i in range(geno_only + both)]
    geno = _trials([(name, True) for name in names], trials)
    python = _trials([(name, i >= geno_only) for i, name in enumerate(names)], trials)

    comparison = compare_results(geno, python)

    assert comparison.n_problems == len(names)
    assert comparison.n_trials == len(names) * trials
    assert (comparison.n_a_only, comparison.n_both_pass) == (geno_only, both)
    assert comparison.mcnemar_statistic == pytest.approx(statistic)
    assert comparison.mcnemar_pvalue == pytest.approx(pvalue, rel=1e-6)
    assert comparison.pass_rate_b == pytest.approx(both / len(names))

    difficulty = dict.fromkeys(names, "easy")
    (row,) = compute_difficulty_breakdown(python, difficulty)
    assert (row.n_problems, row.n_evaluations) == (len(names), len(python))
    assert row.pass_rate == pytest.approx(both / len(names))


def test_a_problem_passes_when_most_of_its_trials_pass():
    assert problem_passes([True, True, False])
    assert not problem_passes([True, False])
    assert not problem_passes([False, True, False])
    table = paired_problem_outcomes(
        [("P1", True, False), ("P1", True, True), ("P1", False, False)]
        + [("P2", True, True), ("P2", False, True)]
    )
    assert table == PairedOutcomes(a_only=1, b_only=1)
    assert table.problems == 2


@pytest.mark.parametrize("trials", [1, 5])
def test_analysis_and_report_use_the_problem_as_the_unit(trials):
    def condition(language, passing, failing):
        return (
            "m",
            language,
            [
                outcome
                for outcome in _outcomes(none=passing, type=failing)
                for _ in range(trials)
            ],
        )

    analyzer = _analyze(condition("geno", 8, 2), condition("python", 2, 8))
    for index, generation in enumerate(analyzer.generations):
        generation["trial"] = index % trials
    results = analyzer.run_all_analyses()

    comparison = results.primary_comparison["m"]
    assert comparison["n_problems"] == 10
    assert comparison["n_problem_trials"] == 10 * trials
    assert comparison["contingency"]["geno_only"] == 6
    assert comparison["mcnemar_pvalue"] == pytest.approx(0.04122683, rel=1e-6)
    assert results.summary_stats["m_geno"]["n_problems"] == 10
    assert results.domain_analysis["unknown"]["m_geno"]["n"] == 10
    assert results.error_analysis["counts"]["m_geno"]["type"] == 2 * trials
    assert results.error_analysis["problem_counts"]["m_geno"]["type"] == 2
    assert results.problem_results[0]["m_python"]["passed"] is True
    assert results.problem_results[2]["m_python"] == {
        "passed": False,
        "pass_rate": 0,
        "error": "type",
    }

    report = ReportGenerator(analyzer)._generate_statistical_analysis()
    # Chi-square of [[8, 2], [2, 8]] is 7.2, p = 0.0073. The Wilson interval of
    # 8 of 10 is 49.0% to 94.3%.
    assert "P-value: 0.0412" in report
    assert "Chi-square statistic: 7.2000\n  P-value: 0.0073" in report
    assert "m_geno: 80.0% (95% CI: 49.0% - 94.3%)" in report
