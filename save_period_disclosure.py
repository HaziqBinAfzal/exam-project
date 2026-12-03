import argparse
import hashlib
import json
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parent
CONFIG = Path.home() / ".config/exam-project/signing"
REPORTS = Path.home() / ".local/share/exam-project/disclosures"


def verify_export(directory):
    subprocess.run(
        ["bash", ROOT / "audit_evidence.sh",
         directory / "disclosure.json", directory / "disclosure.sha256",
         directory / "disclosure.sig", CONFIG / "issuer-public.pem"],
        stdout=__import__("sys").stderr,
        check=True,
    )


def save_disclosure(report_path):
    content = report_path.read_bytes()
    draft = json.loads(content)
    if (
        not isinstance(draft, dict)
        or draft.get("report_type") != "emissions disclosure draft from accepted readings"
        or draft.get("status") not in {"provisional", "ready_for_review"}
        or not draft.get("evidence_references")
    ):
        raise ValueError("Expected an accepted-readings disclosure draft with evidence references")

    fingerprint = hashlib.sha256(content).hexdigest()
    REPORTS.mkdir(parents=True, exist_ok=True, mode=0o700)
    destination = REPORTS / fingerprint

    if not destination.exists():
        with TemporaryDirectory(dir=REPORTS) as temporary:
            staging = Path(temporary) / "report"
            staging.mkdir(mode=0o700)
            (staging / "disclosure.json").write_bytes(content)
            digest_path = staging / "disclosure.sha256"
            digest_path.write_text(fingerprint + "\n", encoding="ascii")

            subprocess.run(
                ["openssl", "dgst", "-sha256", "-sign", CONFIG / "issuer-private.pem",
                 "-out", staging / "disclosure.sig", digest_path],
                check=True,
            )
            verify_export(staging)
            try:
                staging.rename(destination)
            except OSError:
                if not destination.is_dir():
                    raise

    if (destination / "disclosure.json").read_bytes() != content:
        raise ValueError("Saved report does not match the requested version")
    verify_export(destination)
    return destination


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Save and sign a period disclosure draft")
    parser.add_argument("draft", type=Path)
    args = parser.parse_args()
    os.umask(0o077)

    try:
        print(save_disclosure(args.draft))
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Disclosure could not be saved: {error}\n")
