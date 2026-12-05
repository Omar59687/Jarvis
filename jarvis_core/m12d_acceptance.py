"""M12-D deterministic and owner-authorized real acceptance entry point."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from jarvis_core.developer import DeveloperRepositoryService
from jarvis_core.m12d_intelligence import M12DIntelligenceService
from jarvis_core.storage import AccessDenied, Database, WorkspaceKind
from jarvis_core.website_intelligence import WebsiteAnalysisError, canonical_origin, normalize_https_url


DETERMINISTIC_SUITES = (
    "tests.test_m12d_intelligence",
    "tests.test_m12d_http",
    "tests.test_m12c_autonomous_engineering",
)


class _Result(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.tests_run = 0
        self.tests_passed = 0

    def startTest(self, test):
        super().startTest(test)
        self.tests_run += 1

    def addSuccess(self, test):
        super().addSuccess(test)
        self.tests_passed += 1

    def as_json(self) -> dict[str, object]:
        return {
            "tests_run": self.tests_run,
            "tests_passed": self.tests_passed,
            "failures": len(self.failures),
            "errors": len(self.errors),
            "skipped": len(self.skipped),
            "successful": self.wasSuccessful(),
        }


def deterministic(output_path: Path) -> int:
    suite = unittest.TestSuite()
    loader = unittest.TestLoader()
    for name in DETERMINISTIC_SUITES:
        suite.addTests(loader.loadTestsFromName(name))
    with output_path.with_suffix(".log").open("w", encoding="utf-8") as stream:
        runner = unittest.TextTestRunner(stream=stream, verbosity=2, resultclass=_Result)
        result = runner.run(suite)
    payload = {
        "mode": "deterministic",
        "started_at": datetime.now(timezone.utc).isoformat(),
        "suites": list(DETERMINISTIC_SUITES),
        "result": result.as_json(),
        "fixtures": "temporary directories and independent synthetic repository; auto-cleaned",
        "sealed_holdout_access": False,
        "model_received_protected_verification_fixtures": False,
        "live_inference": False,
        "live_website_access": False,
        "external_delegation": False,
        "evidence_log": output_path.with_suffix(".log").name,
    }
    output_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(payload, indent=2))
    return 0 if result.wasSuccessful() else 1


def real(start_url: str, output_path: Path) -> int:
    canonical = normalize_https_url(start_url)
    # Every real run gets a fresh throwaway database and synthetic principal.
    with tempfile.TemporaryDirectory(prefix="jarvis-m12d-real-") as temp:
        database = Database(Path(temp) / "acceptance.sqlite3")
        database.initialize()
        workspace = database.create_workspace("M12-D real acceptance", WorkspaceKind.PROJECT, "owner")
        service = M12DIntelligenceService(database, DeveloperRepositoryService(database))
        try:
            target = service.register_website_target(
                "owner", workspace.id, canonical_origin(canonical), confirmed=True
            )
            report = service.crawl_website(
                "owner", workspace.id, canonical, confirmed=True, max_pages=3
            )
            payload = {
                "mode": "real",
                "started_at": datetime.now(timezone.utc).isoformat(),
                "status": "PASS",
                "authorized_origin": target["origin"],
                "start_url_sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
                "pages_observed": report["page_count"],
                "report_id": report["report_id"],
                "snapshot_sha256": report["snapshot_sha256"],
                "live_inference": False,
                "external_delegation": False,
                "javascript_execution": False,
                "redirects_followed": False,
                "page_limit": 3,
                "database": "temporary synthetic database; removed on exit",
                "limitations": report["limitations"],
            }
        except (WebsiteAnalysisError, AccessDenied, ValueError) as exc:
            code = getattr(exc, "code", str(exc))
            payload = {
                "mode": "real",
                "started_at": datetime.now(timezone.utc).isoformat(),
                "status": "FAIL",
                "error": str(code)[:100],
                "authorized_origin": canonical_origin(canonical),
                "start_url_sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
                "database": "temporary synthetic database; removed on exit",
                "live_inference": False,
                "external_delegation": False,
            }
    output_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(payload, indent=2))
    return 0 if payload["status"] == "PASS" else 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("deterministic", "real"), required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--start-url")
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    if args.mode == "deterministic":
        return deterministic(args.output)
    if not args.start_url:
        parser.error("real mode requires the owner-authorized start URL")
    return real(args.start_url, args.output)


if __name__ == "__main__":
    raise SystemExit(main())
