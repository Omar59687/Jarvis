"""Trusted, allowlisted execution of validated M13-A intent proposals.

This module receives no raw model response. It builds catalogs from currently
authorized Jarvis records and delegates every read/preview to existing domain
services; it has no arbitrary command, arbitrary path, network, or apply
capability. Repository analysis may use the existing fixed, read-only Git
snapshot reader; it never runs repository code or user-selected commands.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import secrets

from .developer import DeveloperRepositoryService
from .intent_routing import IntentCatalog, IntentProposal, ToolName
from .mission_planning import MissionPlanningService
from .orchestration import TaskPlanningRequest
from .personal_assistant import PersonalAssistantService
from .personal_files import ApprovedFolderMutationAdapter
from .project_intelligence import ProjectIntelligenceService
from .repository_intelligence import RepositoryIntelligenceService
from .storage import AccessDenied, Database, Permission
from .voice import reply_language_guidance


@dataclass(frozen=True)
class IntentDispatchResult:
    reply: str
    payload: dict[str, object]


class IntentToolDispatcher:
    """Execute only current-workspace read tools and consequential previews."""

    def __init__(
        self,
        database: Database,
        projects: ProjectIntelligenceService,
        repositories: DeveloperRepositoryService,
        repository_intelligence: RepositoryIntelligenceService,
        personal_files: ApprovedFolderMutationAdapter,
        personal_assistant: PersonalAssistantService,
        planner: MissionPlanningService,
    ) -> None:
        self.db = database
        self.projects = projects
        self.repositories = repositories
        self.repository_intelligence = repository_intelligence
        self.personal_files = personal_files
        self.personal_assistant = personal_assistant
        self.planner = planner

    def catalog(self, actor_id: str | None, workspace_id: str | None) -> IntentCatalog:
        """Expose bounded names/opaque IDs only from the selected workspace."""
        if actor_id is None or workspace_id is None:
            return IntentCatalog({}, {}, {})
        self.db.require_access(actor_id, workspace_id, Permission.READ)
        projects = self.projects.list_projects(actor_id, workspace_id, limit=50)
        repositories = self.repositories.list_repositories(actor_id, workspace_id)
        folder_roots: dict[str, str] = {}
        try:
            self.db.require_access(actor_id, workspace_id, Permission.WRITE)
        except AccessDenied:
            pass
        else:
            folder_roots = {
                root.id: (Path(root.canonical_path).name or "Approved folder")[:120]
                for root in self.db.list_approved_roots(actor_id, workspace_id)
                if root.revoked_at is None
            }
        return IntentCatalog(
            projects={item.id: item.name[:120] for item in projects},
            repositories={item.id: item.name[:120] for item in repositories[:50]},
            folder_roots=dict(list(folder_roots.items())[:50]),
        )

    @staticmethod
    def _is_arabic(message: str) -> bool:
        guidance = reply_language_guidance(message)
        if "Reply language for this turn: Arabic." in guidance:
            return True
        if "Reply language for this turn: English." in guidance:
            return False
        return any("\u0600" <= char <= "\u06ff" for char in message)

    def dispatch(
        self,
        proposal: IntentProposal,
        *,
        actor_id: str,
        workspace_id: str,
        message: str,
        catalog: IntentCatalog,
    ) -> IntentDispatchResult:
        """Invoke a fixed existing service; never applies a consequential preview."""
        tool = proposal.tool
        if tool is None:
            raise ValueError("tool proposal is missing a tool")
        self.db.require_access(actor_id, workspace_id, Permission.READ)
        arabic = self._is_arabic(message)
        payload: dict[str, object] = {
            "workspace_id": workspace_id,
            "intent_proposal": proposal.to_dict(),
        }

        if tool is ToolName.WORKSPACE_CURRENT:
            workspace = self.db.get_workspace(actor_id, workspace_id)
            reply = (
                "تم جلب مساحة العمل الحالية."
                if arabic else "Retrieved the currently selected authorized workspace."
            )
            payload["tool_result"] = {
                "tool": tool.value,
                "workspace": {
                    "id": workspace.id, "name": workspace.name,
                    "kind": workspace.kind.value, "created_at": workspace.created_at,
                },
                "provenance": {
                    "source": "Database.get_workspace",
                    "workspace_id": workspace_id,
                },
            }
            return self._read_result(reply, payload, proposal)

        if tool is ToolName.PROJECT_LIST:
            projects = self.projects.list_projects(actor_id, workspace_id, limit=50)
            items = [
                {"id": item.id, "name": item.name, "slug": item.slug,
                 "status": item.status, "complexity": item.complexity}
                for item in projects
            ]
            reply = (
                f"تم العثور على {len(items)} من المشاريع المصرح بها."
                if arabic else f"Found {len(items)} authorized projects."
            )
            payload["tool_result"] = {
                "tool": tool.value, "projects": items,
                "provenance": {
                    "source": "ProjectIntelligenceService.list_projects",
                    "workspace_id": workspace_id,
                },
            }
            return self._read_result(reply, payload, proposal)

        if tool is ToolName.PROJECT_GET:
            project_id = proposal.arguments["project_id"]
            overview = self.projects.get_project_overview(
                actor_id, project_id, workspace_id=workspace_id,
            )
            project = overview["project"]
            bounded_tasks = [
                {"task_key": task["task_key"], "title": task["title"],
                 "status": task["status"]}
                for task in overview.get("tasks", [])[:30]
            ]
            payload["tool_result"] = {
                "tool": tool.value,
                "project": {
                    "id": project["id"], "name": project["name"],
                    "slug": project["slug"], "description": project["description"],
                    "status": project["status"], "complexity": project["complexity"],
                    "goals": list(project["goals"])[:20],
                },
                "progress": overview["progress"],
                "tasks": bounded_tasks,
                "pending_approvals": overview["pending_approvals"][:20],
                "provenance": {
                    "source": "ProjectIntelligenceService.get_project_overview",
                    "workspace_id": workspace_id, "project_id": project_id,
                },
            }
            progress = overview["progress"]
            reply = (
                f"{project['name']}: {progress['total_tasks']} tasks; "
                f"{progress['verified_completed_tasks']} verified complete."
            )
            if arabic:
                reply = (
                    f"{project['name']}: عدد المهام {progress['total_tasks']}؛ "
                    f"المكتمل والمتحقق منه {progress['verified_completed_tasks']}."
                )
            return self._read_result(reply, payload, proposal)

        if tool is ToolName.REPOSITORY_ANALYZE:
            repository_id = proposal.arguments["repository_id"]
            # Do not use M12-D's HTTP analyze route here: it persists a report
            # and requires WRITE. This path is deliberately read-only.
            report = self.repository_intelligence.analyze(
                actor_id, workspace_id, repository_id,
            )
            self.db.require_access(actor_id, workspace_id, Permission.READ)
            evidence = []
            for key in ("symbols", "api_candidates", "declared_dependencies"):
                for item in report.get(key, [])[:20]:
                    evidence.append(dict(item))
                    if len(evidence) >= 40:
                        break
                if len(evidence) >= 40:
                    break
            repository = next(
                (item for item in self.repositories.list_repositories(actor_id, workspace_id)
                 if item.id == repository_id),
                None,
            )
            if repository is None:
                raise AccessDenied("repository unavailable")
            architecture = report["architecture"]
            payload["tool_result"] = {
                "tool": tool.value,
                "repository_id": repository_id,
                "repository_name": repository.name,
                "commit_sha": report["commit_sha"],
                "snapshot_sha256": report["snapshot_sha256"],
                "architecture": architecture,
                "dependencies": report["dependencies"][:30],
                "evidence": evidence,
                "facts_and_inferences": report["facts_and_inferences"],
                "limitations": report["limitations"],
                "truncated": report["truncated"],
                "provenance": {
                    "source": "RepositoryIntelligenceService.analyze",
                    "workspace_id": workspace_id,
                    "repository_id": repository_id,
                    "commit_sha": report["commit_sha"],
                    "snapshot_sha256": report["snapshot_sha256"],
                },
            }
            reply = (
                f"Analyzed {repository.name} at {report['commit_sha'][:12]}: "
                f"{architecture['file_count']} indexed files."
            )
            if arabic:
                reply = (
                    f"تم تحليل {repository.name} عند الالتزام {report['commit_sha'][:12]}: "
                    f"{architecture['file_count']} ملفًا مفهرسًا."
                )
            return self._read_result(reply, payload, proposal)

        if tool is ToolName.MISSION_PLAN:
            request = TaskPlanningRequest(
                task_id=secrets.token_hex(16),
                workspace_id=workspace_id,
                repository_id=None,
                repository_commit=None,
                goal=proposal.arguments["goal"],
                requested_capabilities=(),
                currently_granted_capabilities=(),
            )
            plan = self.planner.plan(actor_id, request)
            steps = [
                {"id": step.id, "title": step.title, "goal": step.goal,
                 "dependencies": list(step.dependencies)}
                for step in plan.proposal.subtasks
            ]
            reply = (
                f"تم إعداد مقترح من {len(steps)} خطوات. لم تتم الموافقة عليه أو تنفيذه."
                if arabic else
                f"Prepared a {len(steps)}-step plan proposal. It is not approved or executed."
            )
            payload["tool_proposal"] = {**proposal.to_dict(), "status": "proposal_only"}
            payload["tool_result"] = {
                "tool": tool.value, "steps": steps,
                "provenance": plan.provenance(),
                "approved": False, "executed": False,
            }
            return IntentDispatchResult(reply, payload)

        if tool is ToolName.PERSONAL_FOLDER_CREATE_PREVIEW:
            try:
                self.db.require_access(actor_id, workspace_id, Permission.WRITE)
            except AccessDenied:
                raise PermissionError("workspace_write_required") from None
            file_request, file_preview = self.personal_files.prepare(
                actor_id, workspace_id,
                {
                    "root_id": proposal.arguments["root_id"],
                    "relative_path": proposal.arguments["relative_path"],
                    "operation": "mkdir",
                },
            )
            preview = self.personal_assistant.preview_action(
                actor_id, workspace_id, "file", file_request,
            )
            self.db.require_access(actor_id, workspace_id, Permission.READ)
            root_name = catalog.folder_roots[proposal.arguments["root_id"]]
            path = file_preview["relative_path"]
            reply = (
                f"إنشاء المجلد جاهز للمراجعة ضمن {root_name}: {path}. "
                "لم يتم إنشاء شيء؛ أكّد باستخدام زر التأكيد."
                if arabic else
                f"Folder creation is ready for review under {root_name}: {path}. "
                "Nothing has been created; confirm with the authenticated click control."
            )
            payload["tool_proposal"] = {**proposal.to_dict(), "status": "approval_required"}
            payload["action_preview"] = {
                "preview": preview, "file_preview": file_preview,
            }
            return IntentDispatchResult(reply, payload)

        raise ValueError("intent tool is not dispatchable")

    @staticmethod
    def _read_result(
        reply: str, payload: dict[str, object], proposal: IntentProposal,
    ) -> IntentDispatchResult:
        payload["tool_proposal"] = {**proposal.to_dict(), "status": "executed_read_only"}
        return IntentDispatchResult(reply, payload)


__all__ = ["IntentDispatchResult", "IntentToolDispatcher"]
