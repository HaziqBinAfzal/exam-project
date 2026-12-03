import argparse
import hashlib
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4


def record_review(report_path, reviewer, decision, reason, signing_key, history_dir):
    report_bytes = report_path.read_bytes()
    report = json.loads(report_bytes)
    if not isinstance(report, dict) or not isinstance(report.get("open_reviews"), list):
        raise ValueError("Expected a disclosure report with an open_reviews list")
    if not reviewer.strip() or not reason.strip():
        raise ValueError("Reviewer ID and reason are required")
    if decision == "approved" and (
        report.get("status") != "ready_for_review" or report["open_reviews"]
    ):
        raise ValueError("Approval blocked: report must be ready for review with no open items")

    event_id = uuid4().hex
    event = {
        "review_id": event_id,
        "reviewed_at_utc": datetime.now(timezone.utc).isoformat(),
        "reviewer": reviewer.strip(),
        "decision": decision,
        "reason": reason.strip(),
        "report_sha256": hashlib.sha256(report_bytes).hexdigest(),
        "report_status_at_review": report["status"],
        "open_review_ids": [item["reading_id"] for item in report["open_reviews"]],
    }

    history_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    with TemporaryDirectory(dir=history_dir) as temporary:
        entry = Path(temporary) / event_id
        entry.mkdir(mode=0o700)
        record = entry / "review.json"
        record.write_text(json.dumps(event, indent=2) + "\n", encoding="utf-8")
        subprocess.run(
            ["openssl", "dgst", "-sha256", "-sign", signing_key,
             "-out", entry / "review.sig", record],
            check=True,
        )
        return entry.rename(history_dir / event_id)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Record a signed disclosure review")
    parser.add_argument("report", type=Path)
    parser.add_argument("decision", choices=("changes_requested", "approved"))
    parser.add_argument("--reviewer", required=True)
    parser.add_argument("--reason", required=True)
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--history", type=Path, required=True)
    args = parser.parse_args()

    try:
        print(record_review(
            args.report, args.reviewer, args.decision, args.reason, args.key, args.history
        ))
    except (OSError, KeyError, TypeError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Review could not be recorded: {error}\n")
