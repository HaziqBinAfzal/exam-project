import argparse
import json
import re
import subprocess
from decimal import Decimal
from pathlib import Path

from check_esg_claim import check_claim
from check_signed_claim import load_verified_evidence


CHANGE = re.compile(
    r"We (reduced|increased) Scope 2 emissions by (\d+(?:\.\d+)?)%",
    re.IGNORECASE,
)
TOTAL = re.compile(
    r"Scope 2 emissions (?:were|totaled) (\d+(?:\.\d+)?) kg CO(?:₂|2)e",
    re.IGNORECASE,
)


def screen_report(text, baseline, current):
    # Reuse the existing checks for meter identity, scope, and comparable periods.
    comparison = check_claim("We reduced Scope 2 emissions by 0%.", baseline, current)
    previous = Decimal(comparison["baseline_kg_co2e"])
    latest = Decimal(comparison["current_kg_co2e"])
    observed_change = (latest - previous) / previous * 100
    findings = []

    for sentence in re.split(r"(?<=[.!?])\s+", text.strip()):
        claim = sentence.strip().removesuffix(".")
        if not re.search(r"\bscope\s*2\b", claim, re.IGNORECASE):
            continue

        change = CHANGE.fullmatch(claim)
        total = TOTAL.fullmatch(claim)
        if change:
            direction, amount = change.groups()
            claimed = Decimal(amount)
            if direction.lower() == "reduced":
                claimed = -claimed
            observed, tolerance, unit = observed_change, Decimal("0.5"), "%"
        elif total:
            claimed = Decimal(total.group(1))
            observed, tolerance, unit = latest, Decimal("0.01"), "kg CO₂e"
        else:
            findings.append({"claim": claim, "status": "manual_review"})
            continue

        findings.append({
            "claim": claim,
            "claimed": str(claimed),
            "observed": f"{observed:.2f}",
            "unit": unit,
            "status": "supported" if abs(claimed - observed) <= tolerance else "discrepancy",
        })

    return {
        "baseline_reading_id": comparison["baseline_reading_id"],
        "current_reading_id": comparison["current_reading_id"],
        "findings": findings,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Screen report text against signed Scope 2 evidence")
    for name in ("report", "baseline_bundle", "current_bundle", "trusted_public_key"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()

    try:
        baseline = load_verified_evidence(args.baseline_bundle, args.trusted_public_key)
        current = load_verified_evidence(args.current_bundle, args.trusted_public_key)
        findings = screen_report(args.report.read_text(encoding="utf-8"), baseline, current)
    except (OSError, subprocess.CalledProcessError, KeyError, TypeError, ValueError) as error:
        parser.exit(1, f"Report screening failed: {error}\n")
    print(json.dumps(findings, indent=2))
