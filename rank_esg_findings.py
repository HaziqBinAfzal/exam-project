import argparse
import json
from decimal import Decimal
from pathlib import Path


# Synthetic reviewer labels for this demonstration, separate from the holdout.
TRAINING = [
    (0.02, 0, "routine"),
    (0.05, 0, "routine"),
    (0.10, 0, "routine"),
    (0.30, 0, "priority"),
    (0.45, 0, "priority"),
    (0.60, 0, "priority"),
    (0.20, 1, "priority"),
    (0.45, 1, "priority"),
    (0.70, 1, "priority"),
]
HOLDOUT = [
    (0.04, 0, "routine"),
    (0.22, 0, "priority"),
    (0.07, 1, "priority"),
    (0.08, 0, "routine"),
]


def predict(gap, reversed_direction):
    neighbors = sorted(
        TRAINING,
        key=lambda row: (row[0] - gap) ** 2 + (row[1] - reversed_direction) ** 2,
    )[:3]
    return "priority" if sum(label == "priority" for _, _, label in neighbors) >= 2 else "routine"


def rank_findings(report):
    for finding in report["findings"]:
        if finding["status"] != "discrepancy":
            continue

        claimed = Decimal(finding["claimed"])
        observed = Decimal(finding["observed"])
        is_percentage = finding["unit"] == "%"
        if is_percentage:
            gap = abs(claimed - observed) / 100
        else:
            gap = abs(claimed - observed) / max(abs(observed), Decimal("1"))

        reversed_direction = int(is_percentage and claimed * observed < 0)
        finding["review_priority"] = predict(float(gap), reversed_direction)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Rank ESG discrepancies for review")
    parser.add_argument("screened_report", nargs="?", type=Path)
    args = parser.parse_args()

    if args.screened_report is None:
        outcomes = [
            {"expected": label, "predicted": predict(gap, direction)}
            for gap, direction, label in HOLDOUT
        ]
        correct = sum(row["expected"] == row["predicted"] for row in outcomes)
        print(json.dumps({"correct": correct, "total": len(outcomes), "cases": outcomes}, indent=2))
    else:
        report = json.loads(args.screened_report.read_text(encoding="utf-8"))
        print(json.dumps(rank_findings(report), indent=2, ensure_ascii=False))
