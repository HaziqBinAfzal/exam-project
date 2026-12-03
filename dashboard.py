import argparse
import io
import json
import zipfile
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Lock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from save_period_disclosure import REPORTS, save_disclosure, verify_export


def serve_dashboard(report_path):
    root = Path(__file__).resolve().parent
    page = root / "web" / "index.html"
    latest_report_path = report_path
    latest_bundle_path = None
    generation_lock = Lock()

    def load_disclosure(path):
        report = json.loads(path.read_text(encoding="utf-8"))
        try:
            esg_report = json.loads(
                path.with_name("ranked-esg.json").read_text(encoding="utf-8")
            )
        except FileNotFoundError:
            esg_report = None
        return {**report, "esg_report": esg_report}

    class DashboardHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.startswith("/api/credits/"):
                self.lookup_credit(self.path.removeprefix("/api/credits/"))
            elif self.path.startswith("/api/disclosures/"):
                self.download_period_draft(self.path.removeprefix("/api/disclosures/"))
            elif self.path == "/api/disclosure/download":
                self.download_disclosure()
            elif self.path == "/":
                self.respond(200, "text/html; charset=utf-8", page.read_bytes())
            elif self.path == "/api/disclosure":
                try:
                    report = load_disclosure(latest_report_path)
                except (OSError, ValueError):
                    self.respond(503, "application/json", b'{"error":"Disclosure unavailable"}')
                    return
                self.respond(200, "application/json", json.dumps(report).encode("utf-8"))
            else:
                self.send_error(404)

        def lookup_credit(self, credit_id):
            content_type = "application/json"
            if self.headers.get("Host") != "127.0.0.1:18088":
                self.respond(403, content_type, b'{"error":"Request not allowed"}')
                return
            if not re.fullmatch(r"CC-[A-Z0-9-]{1,40}", credit_id):
                self.respond(400, content_type, b'{"error":"Enter a valid credit ID such as CC-001"}')
                return

            network = Path.home() / "exam-tools/fabric/fabric-samples/test-network"
            request = json.dumps({"Args": ["ReadCredit", credit_id]})
            command = r"""
export PATH="$PWD/../bin:$PATH"
export FABRIC_CFG_PATH="$PWD/../config"
export CORE_PEER_TLS_ENABLED=true
VERBOSE=false
source scripts/envVar.sh || exit 1
setGlobals 2 >&2 || exit 1
exec peer chaincode query -C carboncredits -n carboncredits -c "$1"
"""
            try:
                result = subprocess.run(
                    ["bash", "-c", command, "fabric-credit-query", request],
                    cwd=network, capture_output=True, text=True, timeout=12, check=True,
                )
                credit = json.loads(result.stdout)
                if not isinstance(credit, dict) or credit.get("creditId") != credit_id:
                    raise ValueError("Fabric returned an unexpected credit")
            except subprocess.CalledProcessError as error:
                if f"Credit {credit_id} was not found" in error.stderr:
                    self.respond(404, content_type, b'{"error":"Credit not found"}')
                    return
                self.log_error("Fabric query failed: %s", error.stderr.strip())
                self.respond(503, content_type, b'{"error":"Fabric credit lookup is unavailable"}')
                return
            except (OSError, ValueError, subprocess.TimeoutExpired) as error:
                self.log_error("Fabric query failed: %s", error)
                self.respond(503, content_type, b'{"error":"Fabric credit lookup is unavailable"}')
                return

            self.respond(200, content_type, json.dumps(credit).encode("utf-8"))

        def download_disclosure(self):
            if self.headers.get("Host") != "127.0.0.1:18088":
                self.send_error(403)
                return

            bundle = latest_bundle_path
            if bundle is None:
                self.send_error(404, "Generate a demo disclosure first")
                return

            archive = io.BytesIO()
            try:
                with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as package:
                    for name, source in (
                        ("disclosure.md", "evidence.json"),
                        ("disclosure.sha256", "evidence.sha256"),
                        ("disclosure.sig", "evidence.sig"),
                    ):
                        package.writestr(name, (bundle / source).read_bytes())
            except OSError as error:
                self.log_error("Signed disclosure download failed: %s", error)
                self.send_error(503, "Signed disclosure is unavailable")
                return

            self.respond(
                200, "application/zip", archive.getvalue(),
                download_name="signed-disclosure.zip",
            )

        def import_readings(self, submit):
            self.close_connection = True
            content_type = "application/json"

            def reply(status, **result):
                self.respond(status, content_type, json.dumps(result).encode("utf-8"))

            if (
                self.headers.get("Host") != "127.0.0.1:18088"
                or self.headers.get("Origin") != "http://127.0.0.1:18088"
                or self.headers.get("X-Exam-Action") != "import-readings"
            ):
                reply(403, error="Request not allowed")
                return

            try:
                size = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                size = 0
            if not 0 < size <= 262_144 or self.headers.get_content_type() != "text/csv":
                reply(400, error="Upload a CSV file up to 256 KiB")
                return

            try:
                self.connection.settimeout(10)
                payload = self.rfile.read(size)
                if len(payload) != size:
                    reply(400, error="Incomplete CSV upload")
                    return
                with TemporaryDirectory() as directory:
                    upload = Path(directory) / "readings.csv"
                    upload.write_bytes(payload)
                    command = [sys.executable, "-B", str(root / "import_meter_csv.py"), str(upload)]
                    if submit:
                        command.append("--submit")
                    result = subprocess.run(
                        command, cwd=root, capture_output=True, text=True, timeout=90
                    )
            except subprocess.TimeoutExpired:
                reply(504, error="Import timed out. Check the worker before resubmitting.")
                return
            except OSError:
                reply(503, error="Could not process the CSV upload")
                return

            if result.returncode:
                reply(422, error=result.stderr.strip(), output=result.stdout.strip())
                return
            reply(200, output=result.stdout.strip())

        def download_period_draft(self, resource):
            if self.headers.get("Host") != "127.0.0.1:18088":
                self.send_error(403)
                return

            match = re.fullmatch(r"([a-f0-9]{64})/download", resource)
            if not match:
                self.send_error(404)
                return

            version = match.group(1)
            directory = REPORTS / version
            if not directory.is_dir():
                self.send_error(404)
                return

            try:
                verify_export(directory)
                archive = io.BytesIO()
                with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as package:
                    for name in ("disclosure.json", "disclosure.sha256", "disclosure.sig"):
                        package.writestr(name, (directory / name).read_bytes())
            except (OSError, subprocess.SubprocessError) as error:
                self.log_error("Period disclosure export failed: %s", error)
                self.send_error(503, "Signed period disclosure is unavailable")
                return

            self.respond(
                200, "application/zip", archive.getvalue(),
                download_name=f"disclosure-{version[:12]}.zip",
            )

        def generate_period_draft(self):
            self.close_connection = True

            def reply(status, data):
                self.respond(status, "application/json", json.dumps(data).encode("utf-8"))

            if (
                self.headers.get("Host") != "127.0.0.1:18088"
                or self.headers.get("Origin") != "http://127.0.0.1:18088"
                or self.headers.get("X-Exam-Action") != "generate-period"
            ):
                reply(403, {"error": "Request not allowed"})
                return

            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 4096 or self.headers.get_content_type() != "application/json":
                    raise ValueError("Expected a small JSON request")
                self.connection.settimeout(10)
                payload = json.loads(self.rfile.read(size))
                dates = [payload["start"], payload["end"]]
                reading_ids = payload.get("reading_ids", [])
                if any(not isinstance(date, str) or len(date) > 40 for date in dates):
                    raise ValueError("Expected two timezone-aware reporting dates")
                if not isinstance(reading_ids, list) or len(reading_ids) > 50 or any(
                    not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", value)
                    for value in reading_ids
                ):
                    raise ValueError("Invalid reading ID selection")
            except (KeyError, TypeError, ValueError, AttributeError, OSError) as error:
                reply(400, {"error": str(error)})
                return

            command = [sys.executable, "-B", str(root / "report_from_accepted_readings.py")]
            command.extend(f"--reading-id={value}" for value in reading_ids)
            command.extend(["--", *dates])
            try:
                result = subprocess.run(
                    command, cwd=root, capture_output=True, text=True, timeout=60
                )
                if result.returncode:
                    error = result.stderr.strip().splitlines()
                    reply(422, {"error": error[-1] if error else "Period draft could not be generated"})
                    return
                draft = json.loads(result.stdout)
                with TemporaryDirectory() as directory:
                    draft_path = Path(directory) / "disclosure.json"
                    draft_path.write_bytes(result.stdout.encode("utf-8"))
                    saved = save_disclosure(draft_path)
                reply(200, {
                    **draft,
                    "report_version": saved.name,
                    "download_url": f"/api/disclosures/{saved.name}/download",
                })
            except (OSError, ValueError, subprocess.SubprocessError):
                reply(503, {"error": "Period draft generation is unavailable"})

        def do_POST(self):
            if self.path == "/api/disclosure/generate-period":
                self.generate_period_draft()
                return

            if self.path in ("/api/readings/validate", "/api/readings/submit"):
                self.import_readings(submit=self.path.endswith("/submit"))
                return

            nonlocal latest_report_path, latest_bundle_path
            if self.path != "/api/disclosure/generate-demo":
                self.send_error(404)
                return

            if (
                self.headers.get("Host") != "127.0.0.1:18088"
                or self.headers.get("Origin") != "http://127.0.0.1:18088"
                or self.headers.get("X-Exam-Action") != "generate-demo"
            ):
                self.respond(403, "application/json", b'{"error":"Request not allowed"}')
                return

            if not generation_lock.acquire(blocking=False):
                self.respond(409, "application/json", b'{"error":"A demo run is already in progress"}')
                return

            try:
                completed = subprocess.run(
                    ["bash", "demo_exam.sh"], cwd=root, stdout=subprocess.PIPE,
                    stderr=None, text=True, timeout=90, check=True,
                )
                outputs = [
                    line.removeprefix("Output: ")
                    for line in completed.stdout.splitlines() if line.startswith("Output: ")
                ]
                if len(outputs) != 1 or "PASS: exam demo completed" not in completed.stdout:
                    raise ValueError("Demo did not report a completed output")
                candidate = Path(outputs[0]) / "disclosure.json"
                report = load_disclosure(candidate)
                bundles = [
                    line.removeprefix("Signed report bundle: ")
                    for line in completed.stdout.splitlines()
                    if line.startswith("Signed report bundle: ")
                ]
                if len(bundles) != 1:
                    raise ValueError("Demo did not report a signed bundle")
                latest_report_path = candidate
                latest_bundle_path = Path(bundles[0])
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                self.log_error("Demo generation failed: %s", error)
                self.respond(
                    503, "application/json",
                    b'{"error":"Demo failed. Check Mosquitto, InfluxDB, Fabric, and the dashboard terminal."}',
                )
                return
            finally:
                generation_lock.release()

            self.respond(200, "application/json", json.dumps(report).encode("utf-8"))

        def respond(self, status, content_type, body, download_name=None):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if download_name:
                self.send_header("Content-Disposition", f'attachment; filename="{download_name}"')
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 18088), DashboardHandler) as server:
        print("Dashboard: http://127.0.0.1:18088", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="View a generated Topic 175 disclosure")
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    serve_dashboard(args.report.resolve())
