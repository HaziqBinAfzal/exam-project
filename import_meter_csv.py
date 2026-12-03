import argparse
import csv
import json
import os
import re
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent
METER_TYPES = {
    "electricity": ("ingest_electricity.py", "kwh"),
    "fuel": ("ingest_fuel.py", "litres"),
}
REQUIRED = {
    "type", "id", "meter_id", "period_start_utc", "period_end_utc",
    "quantity", "source",
}


def validate_csv(path):
    accepted = []
    errors = []
    seen = set()

    with path.open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        if not REQUIRED.issubset(reader.fieldnames or []):
            raise ValueError(f"Missing columns: {', '.join(sorted(REQUIRED - set(reader.fieldnames or [])))}")

        for row in reader:
            line = reader.line_num
            try:
                kind = row["type"].strip()
                if kind not in METER_TYPES:
                    raise ValueError("type must be electricity or fuel")
                script, quantity_field = METER_TYPES[kind]
                reading = {
                    field: row[field].strip()
                    for field in ("id", "meter_id", "period_start_utc", "period_end_utc", "source")
                }
                for field in ("id", "meter_id"):
                    if not re.fullmatch(r"[A-Za-z0-9_-]+", reading[field]):
                        raise ValueError(f"Invalid {field}")
                reading[quantity_field] = row["quantity"].strip()
                if kind == "fuel":
                    reading["fuel"] = (row.get("fuel") or "").strip().lower()
                    if not reading["fuel"]:
                        raise ValueError("The fuel column is required for a fuel reading")

                key = (kind, reading["meter_id"], reading["id"])
                if key in seen:
                    raise ValueError("Duplicate reading ID for this meter in the CSV")

                payload = json.dumps(reading)
                result = subprocess.run(
                    [sys.executable, "-B", str(ROOT / script)],
                    input=payload, capture_output=True, text=True, timeout=10,
                )
                if result.returncode:
                    raise ValueError(result.stderr.strip() or "Reading validation failed")

                evidence = json.loads(result.stdout)
                seen.add(key)
                accepted.append((kind, reading["id"], payload, evidence))
            except (AttributeError, ValueError, subprocess.TimeoutExpired) as error:
                errors.append(f"Line {line}: {error}")

    if errors:
        raise ValueError("\n".join(errors))
    if not accepted:
        raise ValueError("The CSV contains no readings")
    return accepted


def main():
    parser = argparse.ArgumentParser(description="Validate and submit meter readings from CSV")
    parser.add_argument("csv_file", type=Path)
    parser.add_argument("--submit", action="store_true", help="Publish validated readings to MQTT")
    args = parser.parse_args()

    register = os.environ.get("EXAM_FACTOR_REGISTER")
    if not register or not Path(register).is_file():
        parser.error("Set EXAM_FACTOR_REGISTER to your sourced emissions-factor JSON file")

    try:
        readings = validate_csv(args.csv_file)
        for kind, reading_id, payload, evidence in readings:
            result = evidence["result"]["kg_co2e"]
            factor = evidence["emissions_factor"]["id"]
            print(f"VALIDATED {reading_id}: {result} kg CO₂e · factor {factor}", flush=True)
            if args.submit:
                subprocess.run(
                    ["mosquitto_pub", "-h", "127.0.0.1", "-p", "18883", "-q", "1",
                     "-t", f"exam-project/meters/{kind}", "-s"],
                    input=payload, text=True, timeout=8, check=True,
                )
                print(f"BROKER ACKNOWLEDGED {reading_id}", flush=True)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"Import stopped: {error}\n")


if __name__ == "__main__":
    main()
