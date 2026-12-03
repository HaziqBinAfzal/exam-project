import argparse
import json
import sqlite3
import subprocess
from contextlib import closing
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from check_esg_claim import reporting_period
from check_signed_claim import load_verified_evidence
from scope3_freight import nonnegative_number


def build_report(database, start, end, public_key, reading_ids=None):
    totals = {1: Decimal("0"), 2: Decimal("0")}
    meter_keys = set()
    references = []
    reviews = []

    with closing(sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True)) as db:
        records = db.execute("""
            SELECT scope, meter_id, reading_id, bundle
            FROM processed ORDER BY scope, meter_id, reading_id
        """).fetchall()

    matched_ids = set()
    for scope, meter_id, reading_id, bundle_path in records:
        if reading_ids is not None and reading_id not in reading_ids:
            continue
        bundle = Path(bundle_path)
        candidate = json.loads((bundle / "evidence.json").read_text(encoding="utf-8"))
        if reporting_period(candidate) != (start, end):
            continue

        evidence = load_verified_evidence(bundle, public_key)
        reading = evidence["reading"]
        if (
            evidence["scope"] != scope
            or reading["meter_id"] != meter_id
            or reading["id"] != reading_id
            or reporting_period(evidence) != (start, end)
        ):
            raise ValueError(f"Evidence does not match the accepted record for {reading_id}")

        key = (scope, meter_id)
        if key in meter_keys:
            raise ValueError(f"Overlapping readings for {meter_id} in Scope {scope}")
        meter_keys.add(key)
        matched_ids.add(reading_id)

        totals[scope] += nonnegative_number(evidence["result"]["kg_co2e"])
        references.append({
            "scope": scope,
            "meter_id": meter_id,
            "reading_id": reading_id,
            "factor_id": evidence["emissions_factor"]["id"],
        })

        anomaly = evidence.get("anomaly_check", {})
        if anomaly.get("review_required") is not False:
            reviews.append({
                "scope": scope,
                "reading_id": reading_id,
                "reason": anomaly.get("status", "anomaly_check_missing"),
            })

    if reading_ids is not None:
        unmatched = reading_ids - matched_ids
        if unmatched:
            raise ValueError(
                "Selected readings are unavailable for this period: "
                + ", ".join(sorted(unmatched))
            )

    included_scopes = {scope for scope, _ in meter_keys}
    if not included_scopes:
        raise ValueError("No accepted readings match the selected reporting period")

    missing = sorted({1, 2} - included_scopes)
    return {
        "report_type": "emissions disclosure draft from accepted readings",
        "status": "provisional" if missing or reviews else "ready_for_review",
        "period_start": start.isoformat(),
        "period_end": end.isoformat(),
        "scope_1_kg_co2e": str(totals[1]) if 1 in included_scopes else None,
        "scope_2_kg_co2e": str(totals[2]) if 2 in included_scopes else None,
        "combined_scope_1_and_2_kg_co2e": str(sum(totals.values())) if not missing else None,
        "missing_scopes": missing,
        "evidence_references": references,
        "open_reviews": reviews,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Build a period draft from accepted meter evidence")
    parser.add_argument("period_start")
    parser.add_argument("period_end")
    parser.add_argument("--reading-id", action="append", help="Include a specific accepted reading")
    args = parser.parse_args()
    config = Path.home() / ".config/exam-project"
    database = Path.home() / ".local/share/exam-project/meter-worker/processed.sqlite3"

    try:
        start = datetime.fromisoformat(args.period_start)
        end = datetime.fromisoformat(args.period_end)
        if start.tzinfo is None or end.tzinfo is None or start >= end:
            raise ValueError("Enter a start and end with timezones, in chronological order")
        selected = set(args.reading_id) if args.reading_id else None
        report = build_report(
            database, start, end, config / "signing/issuer-public.pem", selected
        )
    except (OSError, KeyError, ValueError, TypeError, sqlite3.Error,
            subprocess.CalledProcessError) as error:
        parser.exit(1, f"Disclosure could not be generated: {error}\n")

    print(json.dumps(report, indent=2))
