# Curated Engineering Skills Toolkit V1

**Status: Implemented as project-scoped skill files.** The ten selected upstream skill directories and their referenced local support files are installed under `.agents/skills/`. This document pins the sources and records known dependencies. Installation is not proof of live discovery by every agent; compatibility is separated below.

## Installed skills

| Skill | Purpose / selection trigger | Upstream and pinned commit | Installed path |
|---|---|---|---|
| `systematic-debugging` | Root-cause investigation for bugs, failing tests, CI, and unexpected behavior. | [obra/superpowers](https://github.com/obra/superpowers/tree/22f0b463e7a5e579904dd6211a520321035526f7) — `22f0b463e7a5e579904dd6211a520321035526f7` | `.agents/skills/systematic-debugging/` |
| `verification-before-completion` | Fresh evidence before completion, fix, test, commit, or PR claims. | [obra/superpowers](https://github.com/obra/superpowers/tree/22f0b463e7a5e579904dd6211a520321035526f7) — `22f0b463e7a5e579904dd6211a520321035526f7` | `.agents/skills/verification-before-completion/` |
| `writing-plans` | Turn approved multi-step requirements into implementation plans before code changes. | [obra/superpowers](https://github.com/obra/superpowers/tree/22f0b463e7a5e579904dd6211a520321035526f7) — `22f0b463e7a5e579904dd6211a520321035526f7` | `.agents/skills/writing-plans/` |
| `tdd` | Regression prevention and behavior-focused red/green tests. | [mattpocock/skills](https://github.com/mattpocock/skills/tree/4536c43243015826ff5a107fa6379f3f2419ae6c) — `4536c43243015826ff5a107fa6379f3f2419ae6c` | `.agents/skills/tdd/` |
| `grill-with-docs` | Clarify requirements and architectural decisions and record them in project docs. | [mattpocock/skills](https://github.com/mattpocock/skills/tree/4536c43243015826ff5a107fa6379f3f2419ae6c) — `4536c43243015826ff5a107fa6379f3f2419ae6c` | `.agents/skills/grill-with-docs/` |
| `improve-codebase-architecture` | Identify evidence-backed architecture complexity and simplification opportunities. | [mattpocock/skills](https://github.com/mattpocock/skills/tree/4536c43243015826ff5a107fa6379f3f2419ae6c) — `4536c43243015826ff5a107fa6379f3f2419ae6c` | `.agents/skills/improve-codebase-architecture/` |
| `setup-matt-pocock-skills` | Configure use of Matt Pocock skills for this repository. | [mattpocock/skills](https://github.com/mattpocock/skills/tree/4536c43243015826ff5a107fa6379f3f2419ae6c) — `4536c43243015826ff5a107fa6379f3f2419ae6c` | `.agents/skills/setup-matt-pocock-skills/` |
| `differential-review` | Security-focused review of a diff, including risk, tests, and blast radius. | [trailofbits/skills](https://github.com/trailofbits/skills/tree/149d7b21f4067765b82e67029730b42d228ef4b4) — `149d7b21f4067765b82e67029730b42d228ef4b4` | `.agents/skills/differential-review/` |
| `playwright` | Terminal-driven real-browser navigation, interaction, and UI-flow verification. | [openai/skills](https://github.com/openai/skills/tree/49f948faa9258a0c61caceaf225e179651397431/skills/.curated/playwright) — `49f948faa9258a0c61caceaf225e179651397431` | `.agents/skills/playwright/` |
| `impeccable` | Frontend UX/design direction, critique, and polish. | [pbakaus/impeccable](https://github.com/pbakaus/impeccable/tree/fd00b34ef636a3b69b82e500b18370664dc9274e/.agents/skills/impeccable) — `fd00b34ef636a3b69b82e500b18370664dc9274e` | `.agents/skills/impeccable/` |

All imports are pinned to the repository commit shown. Their local references, templates, metadata, assets, and scripts that ship inside the selected skill directory are retained. No whole collection, companion skill, global install, or runtime package was installed. Upstream skills with disabled implicit-invocation metadata were locally enabled for automatic selection; descriptions for those three were narrowed to the Jarvis use case. See `AGENTS.md` for the policy that governs all imported instructions.

## Licensing and provenance

| Source | License recorded upstream | Preserved notice |
|---|---|---|
| `obra/superpowers` | MIT | `docs/third_party/engineering-skills/licenses/superpowers-LICENSE` |
| `mattpocock/skills` | MIT | `docs/third_party/engineering-skills/licenses/matt-pocock-LICENSE` |
| `trailofbits/skills` | CC BY-SA 4.0 | `docs/third_party/engineering-skills/licenses/trailofbits-LICENSE` |
| OpenAI Playwright skill | Apache-2.0, with Microsoft Playwright CLI attribution | `.agents/skills/playwright/LICENSE.txt` and `NOTICE.txt` |
| `pbakaus/impeccable` | Apache-2.0 | `docs/third_party/engineering-skills/licenses/impeccable-LICENSE` |

This records the upstream license metadata and notices; it is not a legal review.

## Agent discovery and compatibility

The shared project location is `.agents/skills/<skill-id>/SKILL.md`.

- **Codex:** The official [skill documentation](https://developers.openai.com/codex/skills/) documents repository `.agents/skills` discovery and the `SKILL.md` format. This layout is compatible by documented path. Codex can discover `agents/openai.yaml` metadata as present.
- **OpenCode V2:** The official [skills documentation](https://opencode.ai/docs/skills) documents `.agents/skills` as a project compatibility source. The `SKILL.md` format is compatible; OpenCode may use directory names as IDs and its own skill tool/permissions. Three manually invoked upstream skills had their implicit-discovery opt-outs removed so the requested routing can apply.
- **T3 Code:** After opening this project worktree, the current T3 Code runtime exposed all ten skill IDs and descriptions in its skill catalog. **Runtime discovery is confirmed for this session/host.** This does not guarantee discovery by other T3 Code versions or configurations; if missing there, use the host's supported project-skill import/reload flow rather than duplicating or installing globally.

The two M11 evaluation skills under `eval/skills/m11/` are evaluation materials, not installed toolkit skills. They were not changed. The active project toolkit contains exactly these ten directories.

## Dependencies and limits

No external runtime dependency was installed. These selected skills reference capabilities outside the ten-skill allowlist:

| Skill | Referenced dependency or limitation | Works without it? |
|---|---|---|
| `systematic-debugging` | Its optional `find-polluter.sh` helper calls `npm test`; root-cause references are bundled. | Core investigation works without Node/npm. Do not run the helper without inspecting its behavior and the requested test scope. |
| `verification-before-completion` | Requires the relevant verification command and fresh output. | Yes; it is instruction-only. It cannot make an unavailable or prohibited test available. |
| `writing-plans` | Its execution handoff references `subagent-driven-development` and `executing-plans`, neither selected. | Planning works; those optional execution modes do not. Follow the owner-approved execution method and do not delegate unless authorized. |
| `tdd` | References `codebase-design` when test seams/interfaces are unclear; that skill is not selected. | The red/green workflow works; use Jarvis's existing tests and ask the owner where a genuinely new test seam needs approval. |
| `grill-with-docs` | Its body calls separate `grilling` and `domain-modeling` skills, neither selected. | **Not fully as authored.** It can be used only as a manual, adapted discussion; no missing skill is silently added. |
| `improve-codebase-architecture` | References `codebase-design` and expects a sub-agent/HTML report flow. | Partial/manual analysis is possible; its exact guided workflow is limited by those missing capabilities and owner authorization for delegation or visuals. |
| `setup-matt-pocock-skills` | Its templates assume a tracker, triage vocabulary, `GLOSSARY.md`, and `docs/adr/`. The repository instead uses `docs/ROADMAP.md`, `docs/DECISIONS.md`, milestone docs, and `AGENTS.md`; no `triage` skill is installed. | Use only to configure the selected skills, adapting to the existing conventions in `AGENTS.md`. Do not create tracker issues or scaffolding by default. |
| `differential-review` | Full flow references `audit-context-building`, `issue-writer`, and a separate `adversarial-modeler` agent; none are selected. | The included quick review and bundled methodology work; these optional integrations do not. |
| `playwright` | Wrapper runs `npx --yes --package @playwright/cli playwright-cli`; this requires Node/npm, network access, and downloads a package at invocation. | Not via that wrapper without the CLI/package. No global dependency was installed; ask before allowing a package download. Prefer an already-approved host browser workflow when suitable. |
| `impeccable` | Its CLI can fetch an engine binary on first use into a user cache, verified against its bundled checksum manifest. Some workflows also need a running local web app or image/browser capability. | Design instructions can be read without the CLI; command-backed workflows need the engine. Do not auto-download, enable hooks, alter project settings, or launch it without task-specific review and permission. |

The Playwright wrapper and Impeccable launchers were inspected but not run. No imported script/command is pre-authorized. Impeccable's launcher can download and execute a version-pinned binary; Playwright's wrapper can invoke `npx` package installation. Both require explicit task authorization before use. The included Impeccable browser scripts manipulate a page DOM and browser storage; use them only in an owner-approved target session. Three bundled shell launchers are marked `-text` in `.gitattributes` to preserve LF for Windows Git Bash.

## Invocation

Automatic selection follows the routing table in `AGENTS.md`; load only the skill relevant to the current task. Codex documents implicit selection by skill description and manual `$skill-name`/`/skills` invocation. OpenCode documents implicit selection by description and explicit `@skill-name` or its `skill` tool. T3 Code's supported explicit invocation depends on its active skill catalog; confirm the skill is actually listed before claiming it loaded.

Manual name-based invocations are the directory IDs in the table above. Do not invoke every skill together. Skills are advisory only: `AGENTS.md`, owner instructions, authorization checks, protected-evaluation boundaries, and security policy always take precedence.

## Final security review

**Review method:** The pinned `differential-review` and `verification-before-completion` copies were inspected manually because this host session no longer exposed those skill IDs to its skill loader. Their checklists were applied to the current change set; the skills were not falsely reported as runtime-loaded.

- **Selection is not authorization.** Automatic discovery only exposes skill descriptions and loads instructions. `AGENTS.md` explicitly denies that selecting/loading a skill authorizes any command, script, network access, download, hook, delegation, or project modification. Trusted Jarvis services remain the enforcement boundary.
- **Bundled execution surfaces remain gated.** The Playwright wrapper uses `npx --yes --package @playwright/cli`; Impeccable can download and execute its version-pinned engine; the debugging helper calls `npm test`. These were inspected, not run. Their dependencies are not installed, and task-specific authorization remains required.
- **Implicit-selection changes are intentionally limited to three skills.** Upstream `grill-with-docs`, `improve-codebase-architecture`, and `setup-matt-pocock-skills` each opted out of implicit selection in their frontmatter and/or Codex metadata. The user explicitly assigned automatic triggers to all ten skills. For these three only, the opt-outs were removed/set true and descriptions were narrowed to the requested Jarvis trigger. This affects discoverability, not tool permissions or execution authority.
- **Dependency limits remain visible.** Missing companion skills/agents and the external Playwright/Impeccable dependencies are listed above; none were installed silently.

No Jarvis runtime code, trusted permission checks, acceptance fixtures, or evaluation holdouts are changed by this toolkit.
