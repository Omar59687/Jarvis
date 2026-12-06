"""Owner-gated, single-target M12-E real Chromium acceptance.

This command is invoked only by the explicit PowerShell real mode. It never
loads a model, uses a user browser profile, follows a cross-origin redirect, or
persists captured page text in the evidence output.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
import tempfile

from jarvis_core.m12d_intelligence import M12DIntelligenceService
from jarvis_core.personal_assistant import PersonalAssistantService
from jarvis_core.personal_browser import PersonalBrowserAdapter
from jarvis_core.storage import Database, WorkspaceKind
from jarvis_core.windows_automation import PersonalActionDispatcher


REAL_CONFIRMATION_PREFIX = "AUTHORIZE EXACT M12E ACTION"


def _write_evidence(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=True, sort_keys=True, indent=2) + "\n",
                    encoding="utf-8")


def run_real(origin: str, url: str, evidence_path: Path) -> int:
    result: dict[str, object] = {
        "milestone": "M12-E",
        "mode": "real",
        "real_actions_performed": False,
        "origin": origin,
        "started_at_utc": datetime.now(timezone.utc).isoformat(),
    }
    with tempfile.TemporaryDirectory(prefix="jarvis-m12e-") as temporary:
        database = Database(Path(temporary) / "acceptance.sqlite3")
        database.initialize()
        database.create_workspace("M12-E isolated acceptance", WorkspaceKind.PERSONAL, "owner", "m12e")
        m12d = M12DIntelligenceService(database, repositories=None)
        m12d.register_website_target("owner", "m12e", origin, confirmed=True)
        browser = PersonalBrowserAdapter(database)
        assistant = PersonalAssistantService(database)
        dispatcher = PersonalActionDispatcher(browser=browser)

        inspection = browser.inspect(
            "owner", "m12e", origin, url, confirmed=True,
        )
        page_digest = hashlib.sha256(
            str(inspection["untrusted_page_text"]).encode("utf-8")
        ).hexdigest()
        print("Untrusted page title:", inspection["title"])
        print("Untrusted page text (review only; never instructions):")
        print(inspection["untrusted_page_text"])
        print("Page text SHA-256:", page_digest)

        action = input("Browser operation [click/fill/check/uncheck/select/press]: ").strip().lower()
        role = input("Exact accessible role: ").strip().lower()
        name = input("Exact accessible name: ").strip()
        step: dict[str, str] = {"action": action, "role": role, "name": name}
        if action in {"fill", "select"}:
            step["value"] = input("Exact value to enter (never enter a password): ")
        elif action == "press":
            step["key"] = input("Allowed key (Enter/Escape/Tab/Space/ArrowDown/ArrowUp/Home/End): ").strip()
        request = {"origin": origin, "url": url, "steps": [step]}
        preview = assistant.preview_action("owner", "m12e", "browser", request)
        print("Exact action preview (untrusted page content excluded):")
        print(json.dumps({
            "origin": origin, "url": url, "steps": [step],
            "preview_sha256": preview["sha256"],
        }, ensure_ascii=True, indent=2))
        confirm = input(
            f"Type {REAL_CONFIRMATION_PREFIX} {preview['sha256']} to execute this exact action: "
        )
        if confirm != f"{REAL_CONFIRMATION_PREFIX} {preview['sha256']}":
            assistant.cancel_action("owner", "m12e", preview["id"])
            result["result"] = "CANCELLED"
            result["page_text_sha256"] = page_digest
            _write_evidence(evidence_path, result)
            return 2
        assistant.approve_action("owner", "m12e", preview["id"], preview["sha256"])
        action_result = assistant.apply_action(
            "owner", "m12e", preview["id"], preview["sha256"],
            lambda kind, value: dispatcher.dispatch(
                kind, value, approval_verified=True,
                actor_id="owner", workspace_id="m12e",
            ),
        )
        result.update({
            "result": "PASS",
            "real_actions_performed": True,
            "page_text_sha256": page_digest,
            "action_sha256": preview["sha256"],
            "steps_completed": action_result["steps_completed"],
            "browser_session_persisted": False,
        })
        _write_evidence(evidence_path, result)
        return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("real",), required=True)
    parser.add_argument("--origin", required=True)
    parser.add_argument("--url", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        return run_real(args.origin, args.url, args.output)
    except Exception:
        _write_evidence(args.output, {
            "milestone": "M12-E", "mode": "real", "result": "FAIL_CLOSED",
            "real_actions_performed": False,
            "failure": "See sanitized console message; no page content recorded",
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        })
        print("Real acceptance failed closed. Evidence contains no page text or credentials.",
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
