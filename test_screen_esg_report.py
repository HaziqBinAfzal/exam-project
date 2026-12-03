import copy
import json
import subprocess
import sys
import unittest
from pathlib import Path

from screen_esg_report import screen_report


class ESGReportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(__file__).resolve().parent
        cls.baseline = json.loads(subprocess.check_output(
            [sys.executable, "-B", str(root / "scope2_evidence.py")]
        ))
        cls.current = copy.deepcopy(cls.baseline)
        cls.current["reading"].update({
            "id": "TEST-CURRENT",
            "kwh": "125",
            "period_start_utc": "2026-11-02T00:00:00Z",
            "period_end_utc": "2026-11-03T00:00:00Z",
        })
        cls.current["result"]["kg_co2e"] = "50.00"

    def test_labeled_claims_in_one_report(self):
        cases = [
            ("We reduced Scope 2 emissions by 20%.", "discrepancy"),
            ("We increased Scope 2 emissions by 25%.", "supported"),
            ("We increased Scope 2 emissions by 25.5%.", "supported"),
            ("We increased Scope 2 emissions by 25.51%.", "discrepancy"),
            ("Scope 2 emissions totaled 50.00 kg CO₂e.", "supported"),
            ("Scope 2 emissions were 49.00 kg CO2e.", "discrepancy"),
            ("Scope 2 performance improved substantially.", "manual_review"),
        ]
        report = "The company operates a warehouse.\n" + "\n".join(
            claim for claim, _ in cases
        )
        result = screen_report(report, self.baseline, self.current)
        self.assertEqual(
            [item["status"] for item in result["findings"]],
            [expected for _, expected in cases],
        )
        self.assertEqual(result["current_reading_id"], "TEST-CURRENT")

    def test_rejects_evidence_from_a_different_meter(self):
        other_meter = copy.deepcopy(self.current)
        other_meter["reading"]["meter_id"] = "OTHER-METER"
        with self.assertRaises(ValueError):
            screen_report(
                "We increased Scope 2 emissions by 25%.", self.baseline, other_meter
            )
