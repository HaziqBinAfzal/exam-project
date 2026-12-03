import json
import os
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path


def timestamp(value):
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("Dates must include a timezone")
    return parsed


def select_factor(reading, fallback, rate_field):
    register = os.environ.get("EXAM_FACTOR_REGISTER")
    if not register:
        return fallback

    try:
        entries = json.loads(Path(register).read_text(encoding="utf-8"))
        start = timestamp(reading["period_start_utc"])
        end = timestamp(reading["period_end_utc"])
        if start >= end:
            raise ValueError("Reading end must be after its start")

        matches = [
            entry for entry in entries
            if entry["meter_id"] == reading["meter_id"]
            and entry.get("fuel") == reading.get("fuel")
            and rate_field in entry
            and timestamp(entry["valid_from"]) <= start
            and end <= timestamp(entry["valid_until"])
        ]
        if len(matches) != 1:
            raise ValueError(
                f"Expected exactly one applicable factor for {reading['meter_id']}, "
                f"found {len(matches)}"
            )

        factor = matches[0]
        if not factor["id"].strip() or not factor["source"].strip():
            raise ValueError("Factor ID and source are required")
        rate = Decimal(factor[rate_field])
        if not rate.is_finite() or rate < 0:
            raise ValueError("Factor rate must be finite and non-negative")
        return factor
    except (OSError, KeyError, TypeError, InvalidOperation) as error:
        raise ValueError(f"Invalid factor register: {error}") from error
