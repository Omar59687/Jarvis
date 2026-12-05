"""Evidence-grounded, snapshot-bound summaries over the existing repository index."""
from __future__ import annotations

import hashlib
import json
import re
import re
from collections import Counter

from jarvis_core.developer import DeveloperRepositoryService
from jarvis_core.storage import AccessDenied, Database, Permission

MAX_ANALYSIS_FILES = 5000
MAX_REPORT_EVIDENCE = 500
_ROUTE = re.compile(
    r"""(?m)^\s*@(?:[A-Za-z_]\w*\.)?(?:route|get|post|put|patch|delete|api_route)\s*\(\s*['"]([^'"]{1,300})['"]"""
)
_API_CALL = re.compile(r"""(?m)\b(?:app|router|api)\.(get|post|put|patch|delete)\(\s*['"]([^'"]{1,300})['"]""")


class RepositoryIntelligenceError(ValueError):
    pass


class RepositoryIntelligenceService:
    """Read-only derived analysis; it never parses or executes repository code."""

    def __init__(self, database: Database, repositories: DeveloperRepositoryService):
        self.db = database
        self.repositories = repositories

    def analyze(self, actor_id: str, workspace_id: str, repository_id: str) -> dict[str, object]:
        repo = self.repositories._repository(actor_id, workspace_id, repository_id)
        self.repositories._ensure_current(actor_id, workspace_id, repo)
        with self.db._connection() as connection:
            Database._require_access(connection, actor_id, workspace_id, Permission.READ)
            rows = connection.execute(
                "SELECT id,relative_path,language,commit_sha,content_sha256,content,symbols_json,imports_json,analysis_status "
                "FROM developer_files WHERE workspace_id=? AND repository_id=? AND commit_sha=? "
                "ORDER BY relative_path LIMIT ?",
                (workspace_id, repository_id, repo.head_commit, MAX_ANALYSIS_FILES + 1),
            ).fetchall()
        if len(rows) > MAX_ANALYSIS_FILES:
            rows = rows[:MAX_ANALYSIS_FILES]
            truncated = True
        else:
            truncated = False
        # Recheck after collecting content to fence a concurrent permission/repository change.
        self.repositories._recheck_snapshot(actor_id, workspace_id, repo)
        files = []
        for row in rows:
            try:
                symbols = json.loads(row[6])
                imports = json.loads(row[7])
            except (TypeError, json.JSONDecodeError):
                symbols, imports = [], []
            files.append({
                "id": row[0], "path": row[1], "language": row[2], "commit": row[3],
                "digest": row[4], "content": row[5], "symbols": symbols if isinstance(symbols, list) else [],
                "imports": imports if isinstance(imports, list) else [], "status": row[8],
            })
        by_dir = Counter((item["path"].split("/", 1)[0] if "/" in item["path"] else ".") for item in files)
        language_counts = Counter(item["language"] for item in files)
        dependency_evidence = []
        declared_dependencies = []
        framework_evidence = []
        api_evidence = []
        symbol_evidence = []
        imports = Counter()
        for item in files:
            path = item["path"]
            content = item["content"]
            if path.endswith(("requirements.txt", "pyproject.toml", "Pipfile", "package.json",
                              "Cargo.toml", "go.mod", "pom.xml", "build.gradle", "pubspec.yaml")):
                for line_number, line in enumerate(content.splitlines()[:2000], 1):
                    stripped = line.strip()
                    if stripped and not stripped.startswith(("#", "//")):
                        dependency_evidence.append(_evidence(item, line_number, line_number, "dependency_manifest"))
                    for framework in ("django", "flask", "fastapi", "starlette", "react", "next",
                                      "vue", "svelte", "express", "fastify", "angular", "vite"):
                        if framework in stripped.lower():
                            framework_evidence.append({
                                **_evidence(item, line_number, line_number, "framework_marker"),
                                "candidate": framework,
                            })
                declared_dependencies.extend(_manifest_dependencies(item))
            for imported in item["imports"]:
                name = imported.get("module") or imported.get("name") if isinstance(imported, dict) else None
                if isinstance(name, str) and name:
                    imports[name] += 1
            for symbol in item["symbols"][:100]:
                if isinstance(symbol, dict):
                    symbol_evidence.append({
                        **_evidence(item, int(symbol.get("start_line", 1)), int(symbol.get("end_line", symbol.get("start_line", 1))), "indexed_symbol"),
                        "name": str(symbol.get("qualified_name") or symbol.get("name") or "")[:240],
                        "symbol_kind": str(symbol.get("kind") or "unknown")[:80],
                    })
            for line_number, line in enumerate(content.splitlines()[:5000], 1):
                for match in _ROUTE.finditer(line):
                    api_evidence.append({**_evidence(item, line_number, line_number, "route_decorator"),
                                         "route": match.group(1), "certainty": "static_candidate"})
                for match in _API_CALL.finditer(line):
                    api_evidence.append({**_evidence(item, line_number, line_number, "route_call"),
                                         "method": match.group(1).upper(), "route": match.group(2),
                                         "certainty": "static_candidate"})
        imports = imports.most_common(300)
        report = {
            "kind": "repository",
            "repository_id": repo.id,
            "workspace_id": workspace_id,
            "commit_sha": repo.head_commit,
            "snapshot_sha256": _snapshot_digest(files, repo.head_commit),
            "architecture": {
                "top_level_components": [
                    {"name": name, "indexed_file_count": count, "evidence_paths": sorted(
                        item["path"] for item in files if (item["path"].split("/", 1)[0] if "/" in item["path"] else ".") == name
                    )[:20]}
                    for name, count in sorted(by_dir.items())
                ],
                "file_count": len(files),
                "language_counts": dict(sorted(language_counts.items())),
            },
            "dependencies": [{"module": name, "indexed_import_count": count, "certainty": "import_metadata"}
                             for name, count in imports],
            "declared_dependencies": _dedupe_evidence(declared_dependencies, MAX_REPORT_EVIDENCE),
            "framework_candidates": _dedupe_evidence(framework_evidence, 200),
            "symbols": _dedupe_evidence(symbol_evidence, MAX_REPORT_EVIDENCE),
            "api_candidates": _dedupe_evidence(api_evidence, MAX_REPORT_EVIDENCE),
            "evidence": {
                "dependency_manifests": _dedupe_evidence(dependency_evidence, MAX_REPORT_EVIDENCE),
                "graph": self.repositories.graph(actor_id, workspace_id, repository_id, limit=300),
            },
            "facts_and_inferences": {
                "facts": ["Repository files and symbols are from the authorized commit-pinned index."],
                "inferences": ["Directory groupings and API/framework matches are static candidates, not runtime behavior."],
            },
            "truncated": truncated,
            "limitations": ["no_repository_code_execution", "language_extraction_is_partial",
                            "framework_and_api_detection_is_heuristic"],
        }
        return report


def _evidence(item: dict[str, object], start: int, end: int, kind: str) -> dict[str, object]:
    return {
        "kind": kind, "path": item["path"], "commit_sha": item["commit"],
        "content_sha256": item["digest"], "start_line": max(1, start),
        "end_line": max(1, end),
    }


def _dedupe_evidence(items: list[dict[str, object]], limit: int) -> list[dict[str, object]]:
    seen = set()
    result = []
    for item in items:
        key = tuple(sorted((str(k), str(v)) for k, v in item.items()))
        if key not in seen:
            seen.add(key)
            result.append(item)
        if len(result) >= limit:
            break
    return result


def _snapshot_digest(files: list[dict[str, object]], commit: str | None) -> str:
    material = "\n".join(f"{item['path']}\0{item['digest']}" for item in files)
    return hashlib.sha256(f"{commit or ''}\n{material}".encode("utf-8")).hexdigest()


def _manifest_dependencies(item: dict[str, object]) -> list[dict[str, object]]:
    path = str(item["path"])
    content = str(item["content"])
    declarations: list[tuple[str, str]] = []
    if path.endswith("package.json"):
        try:
            manifest = json.loads(content)
        except json.JSONDecodeError:
            manifest = {}
        if isinstance(manifest, dict):
            for section in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
                values = manifest.get(section, {})
                if isinstance(values, dict):
                    declarations.extend((str(name), str(version)) for name, version in values.items())
    elif path.endswith("requirements.txt"):
        for line in content.splitlines():
            match = re.match(r"^\s*([A-Za-z0-9][A-Za-z0-9_.-]{0,100})(?:\[[^\]]{1,100}\])?\s*(.*)$", line)
            if match and not line.lstrip().startswith(("#", "-")):
                declarations.append((match.group(1), match.group(2).strip()[:100]))
    elif path.endswith("go.mod"):
        declarations.extend((m.group(1), m.group(2)) for m in re.finditer(
            r"(?m)^\s*([A-Za-z0-9._~/-]{2,180})\s+(v[0-9][A-Za-z0-9.+-]{0,80})\s*$", content
        ))
    elif path.endswith("pom.xml"):
        declarations.extend((m.group(1), "") for m in re.finditer(
            r"(?is)<artifactId>\s*([A-Za-z0-9_.-]{1,120})\s*</artifactId>", content
        ))
    elif path.endswith((".toml", "Pipfile")):
        try:
            import tomllib
            parsed = tomllib.loads(content)
        except (ImportError, ValueError):
            parsed = {}
        sections = [parsed.get("project", {}).get("dependencies", [])]
        for section in ("dependencies", "dev-dependencies", "optional-dependencies"):
            value = parsed.get("tool", {}).get("poetry", {}).get(section, {})
            if isinstance(value, dict):
                sections.append(list(value))
        for section in ("dependencies", "dev-packages"):
            value = parsed.get(section, {})
            if isinstance(value, dict):
                sections.append(list(value))
        for section in sections:
            if isinstance(section, list):
                for value in section:
                    if isinstance(value, str):
                        match = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9_.-]{0,100})", value)
                        if match:
                            declarations.append((match.group(1), value[match.end():].strip()[:100]))
            elif isinstance(section, dict):
                declarations.extend((str(name), str(version)[:100]) for name, version in section.items())
    elif path.endswith("package.json"):
        pass
    else:
        declarations.extend((m.group(1), m.group(2).strip()[:100]) for m in re.finditer(
            r"""(?m)^\s*['"]?([A-Za-z0-9][A-Za-z0-9_.-]{0,100})['"]?\s*(?:=|:)\s*['"]?([^'",\]\s#]{0,100})""",
            content,
        ))
    result = []
    for name, constraint in declarations[:500]:
        line_number = next((n for n, line in enumerate(content.splitlines(), 1)
                            if name.casefold() in line.casefold()), 1)
        result.append({
            **_evidence(item, line_number, line_number, "declared_dependency"),
            "name": name[:120], "constraint": constraint,
            "resolution": "declared_not_installed_or_transitive",
        })
    return result
