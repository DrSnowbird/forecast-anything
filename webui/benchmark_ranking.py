"""Compare complete local scorecards with frozen official leaderboard snapshots."""

import math
from statistics import fmean, geometric_mean

from .benchmark_tasks import full_manifest


def leaderboard_comparison(suite, runs, snapshot, models):
    manifest = full_manifest(suite)
    reference = manifest["reference"]
    expected = manifest["tasks"]
    fev = suite == "fev-bench"
    published = snapshot["views"]["SQL"] if fev else snapshot["rows"]
    metrics = {"SQL": "skill_score"} if fev else {
        "MASE[0.5]" if suite == "gift-eval" else "MASE": "mase",
        "mean_weighted_sum_quantile_loss" if suite == "gift-eval" else "CRPS": "crps",
    }
    rows = []
    for model, run in zip(models, runs, strict=True):
        results = {task["key"]: task["metrics"] for task in run["tasks"]}
        scores = {}
        for key, name in metrics.items():
            ratios = {}
            for task_key, spec in expected.items():
                task = spec["name"]
                baseline = reference["baseline"].get(task)
                if not fev and baseline:
                    baseline = baseline.get(name)
                score = results.get(task_key, {}).get(key)
                if baseline and score is not None and math.isfinite(score) and score >= 0:
                    ratio = score / baseline
                    ratios[task] = min(100, max(.01, ratio)) if fev else ratio
            if len(ratios) != len(expected):
                scores[name] = {"score": None, "position": None, "coverage": len(ratios)}
                if fev:
                    scores["win_rate"] = scores[name].copy()
                continue
            value = geometric_mean(ratios.values()) if all(ratios.values()) else 0.0
            scores[name] = position(name, 100 * (1 - value) if fev else value, published, len(ratios), fev)
            if fev:
                comparisons = [
                    (1 if value < peer else .5 if value == peer else 0)
                    for task, value in ratios.items() for peer in reference["peer_sql"][task]
                ]
                scores["win_rate"] = position("win_rate", 100 * fmean(comparisons), published, len(ratios), True)
        rows.append({"model": run["model_name"], "model_key": model, "scores": scores})
    return {"rows": rows, "task_count": len(expected), "snapshot_revision": snapshot["source_revision"],
            "reference_revision": reference["revision"], "snapshot_date": snapshot["retrieved_on"]}


def position(metric, score, rows, coverage, higher):
    values = [row[metric] for row in rows if row.get(metric) is not None]
    display_score = score if higher else round(score, 3)
    ahead = sum(value > display_score if higher else value < display_score for value in values)
    return {"score": score, "position": ahead + 1 if values else None, "peers": len(values),
            "ties": values.count(display_score), "coverage": coverage}
