# Jarvis 2.0 — Open-Source Stack Audit

**Audit date:** 2026-11-27 (M08-B research addendum; includes M06-B Windows-isolation comparison; original component inventory from 2026-11-03)
**Repository inspected:** initial inventory covered `Omar59687/Jarvis` at `ac32b9c927ac71f897cbd49b4d463c95c3b5014b`; later milestone adoption states are updated below.  
**Scope:** public upstream documentation and repository metadata; no downloaded code was executed and no dependency was installed.

## 1. Recommendation

Adopt a staged, evidence-first stack:

- **M01 candidate:** SQLite with migrations; test whether the selected runtime build includes FTS5. Keep persistence behind a storage interface.
- **Desktop/UI candidate:** evaluate Tauri 2 plus a shared TypeScript web UI, with narrow capabilities; compare packaging and security cost against a simpler browser-only local UI before locking it.
- **Local model:** M03-B2 adds a standard-library `ModelProvider` contract with optional LM Studio Bionic and retained Ollama adapters. No runtime or model is bundled or selected by default. Runtime software and model weights have separate terms.
- **3D visualization prototype:** Three.js 0.186.1 (release tag r186) is vendored locally for the M03-A synthetic knowledge-galaxy preview; production adoption remains unapproved.
- **Voice candidates:** faster-whisper for local speech-to-text and openWakeWord for wake-word detection, both subject to Windows/hardware and model-asset checks.
- **Integration candidates:** official MCP Python SDK, Playwright, OpenCode, and REA only in later milestones with version pinning, central approval policy, and isolation.
- **Agent instruction content:** Matt Pocock's skills and REA's agent skill files are instructions, not executable integrations. Review and adapt individual workflows; do not install or treat instructions as a security boundary.

The M03-A visual prototype bundles the one pinned Three.js core module noted above. Other items in this list are not installed or adopted in code. “Candidate” means suitable for a bounded compatibility/security spike, not approved production dependency.

## 2. Comparison

| Capability | Candidate and license | Reuse type | Fit and trade-offs | Security/licensing notes | Adoption |
|---|---|---|---|---|---|
| Local storage and text search | [SQLite](https://www.sqlite.org/copyright.html) is public domain; [FTS5](https://www.sqlite.org/fts5.html) is included in SQLite amalgamation | Runtime/library | Small local footprint; good M01 fit; FTS availability depends on shipped SQLite build | Check SQLite build options; use parameterized queries, migrations, backups, and secure-delete/retention design; wrappers have their own licenses | **Proposed for M01** |
| Local model runtime | [Ollama](https://github.com/ollama/ollama), MIT software license; [LM Studio](https://lmstudio.ai/) runtime is separate | Runtime/service | Standard-library adapters support explicit Ollama or LM Studio Bionic local endpoints; provider/model are operator supplied | Models have separate terms. Adapter restricts destinations to numeric loopback, disables proxies, rejects redirects, and does not authenticate other local processes. Verify exact runtime settings and model license | **Adapters implemented; runtimes separately installed; no runtime or model bundled/defaulted** |
| Direct local inference runtime (opt-in) | [ggml-org/llama.cpp](https://github.com/ggml-org/llama.cpp), MIT license; audited pinned release [`b12843`](https://github.com/ggml-org/llama.cpp/releases/tag/b12843) (commit `918fe468dbaae80bcdaf975c1b368023f2578ead`, 2026-11-28) | External local binary (`llama-server`, opt-in) | Exposes explicit RAM/VRAM controls (`--cache-ram`, `--ctx-checkpoints`, `--parallel 1`, `--no-cache-prompt`, `--cache-type-k/v`, `--reasoning-budget 0`, `--no-mmproj`) and Router Mode (`--models-max 1`, `--no-models-autoload`, `GET /models`, `POST /models/load`, `POST /models/unload`). Supports `qwen35`, `Q1_0`, and `Q2_0` (Bonsai 2); `PTQ1_0`/`PQ2_0` remain fork-only | MIT software license; GitHub release assets include SHA-256 digests (`llama-b12843-bin-win-cuda-13.5-x64.zip` includes native `120a-real` Blackwell kernels; `cuda-12.4` relies on PTX JIT). Live RTX 5060 driver 582.05 compatibility and bounded memory endurance remain unverified until live testing. Adapter is stdlib-only, loopback-only, no auto-download or auto-start | **Stdlib adapter implemented (opt-in `llamacpp`); binary not installed or bundled; live validation pending** |
| Windows desktop shell | [Tauri 2](https://github.com/tauri-apps/tauri), MIT/Apache-2.0 project licensing | Application framework | Reuses web UI and offers scoped native commands; Rust, C++ build tools, WebView2 and packaging add complexity | Scope capabilities by window/command; audit plugins and origin model; WebView2/build prerequisites documented upstream | **Leading conditional direction in M03-A review; no Tauri app/runtime installed or built** |
| M07 native tray companion | Python standard library `ctypes` plus documented Windows Shell/User32 APIs; no added package | Native notification-area icon, registered shortcut, generic status balloons | Keeps the authenticated dashboard in the user's normal browser; Windows-only host adapter and no cross-platform tray UI | No browser session secrets cross the native boundary; `RegisterHotKey` is used instead of keyboard hooks; liveness is unauthenticated and not identity proof | **Implemented as a bounded M07 companion; no PySide6, Tauri, or packaging dependency adopted** |
| Shared web UI toolchain | [TypeScript](https://github.com/microsoft/TypeScript), Apache-2.0; [Node.js](https://github.com/nodejs/node), MIT | Proposed build-time language/toolchain | Could share typed screens across Tauri and an ordinary browser; introduces Node/npm packages, build scripts, lockfile and supply-chain maintenance | Pin runtime/tool versions; inspect npm scripts and full dependency closure; no frontend package is adopted by the prototype | **Proposed for review; not installed or added** |
| Knowledge galaxy | [Three.js](https://github.com/mrdoob/three.js), MIT | Prototype visualization library | General-purpose WebGL 3D library; used to render the synthetic M03-A graph, with an accessible node list and simple fallback; graph layout, screen-reader behavior, and scale remain Jarvis work | Core ES module pair only; pinned r186 / 0.186.1, upstream commit and SHA-256 recorded in M03-A scope; matching MIT notice bundled; no CDN, add-ons, fonts, or textures | **Bundled for M03-A visual prototype only; production dependency not approved** |
| Repository inspection | Local Git CLI; this Linux distribution records upstream Git source as GPL-2.0 | Existing system executable invoked by P3 | Fixed `rev-parse`, `symbolic-ref`, `ls-tree`, and `cat-file` commands read an explicitly registered local repository; no checkout/build/test/hooks/network | Not bundled or installed by Jarvis. P3 uses a minimal environment, disables replacement refs/lazy fetch and optional locks, bounds output/time, rejects linked worktrees/config includes/object alternates, and executes no repository code. Operators must install Git from a trusted source and review the exact Windows distribution terms | **Required external tool for P3 registration/indexing; no Python package added** |
| Speech recognition | [faster-whisper](https://github.com/SYSTRAN/faster-whisper), MIT | Python library/runtime | CTranslate2-based Whisper transcription; local operation; CPU may be practical, GPU setup needs measurement | Models and downloaded assets have separate terms; check exact CTranslate2/CUDA/Windows compatibility and memory. No inference benchmark performed | **Candidate for M03** |
| Wake word | [openWakeWord](https://github.com/dscripka/openWakeWord), Apache-2.0 code | Python library/model assets | Purpose-built phrase detection; separate audio pipeline and platform dependencies | Verify each included model/voice asset's terms and provenance; inspect native wheels and microphone consent/privacy | **Candidate for M03** |
| MCP support | [Official Python SDK](https://github.com/modelcontextprotocol/python-sdk), MIT | Client/server SDK | Direct fit for Python tool integration; supports multiple transports | SDK support policy and security advisories change; pin a supported release, monitor advisories, validate tool schemas, isolate transport and require central authorization. MCP protocol support is not a permission system | **Candidate for M04** |
| Browser automation | [Playwright](https://github.com/microsoft/playwright), Apache-2.0 | Automation library | Mature cross-browser automation; useful for later authorized, user-directed workflows | Browser sessions can contain account data and perform consequential actions; dedicated profile, domain policy, approval, and safe download handling required | **Candidate for M07** |
| Coding-agent integration | [OpenAI Codex CLI](https://github.com/openai/codex), Apache-2.0; [OpenCode](https://github.com/anomalyco/opencode), MIT; [T3 Code](https://t3.codes/) (license and exact deployed source must be rechecked before use) | External agent CLI/API or control plane | Candidates for an adapter behind Jarvis task supervision; Codex/OpenCode expose local agent workflows, while T3 Code is a separate multi-agent control surface | Local process does not imply local inference or OS isolation. Pin exact versions, confirm license/provenance, disable bypass/remote-control/push/PR tools, plugins, MCP, shell, write and network by default; independently test all boundaries. T3's control-plane and hosted features would need separate data-flow and auth review | **Evaluated for P4 design only; none installed, adopted, or authorized** |
| M08-B mission planning research | [Aider](https://aider.chat/docs/repomap.html) Apache-2.0 at `5dc9490bb35f9729ef2c95d00a19ccd30c26339c`; [OpenHands](https://docs.all-hands.dev/openhands/usage/agents) MIT at `be48abe2585a01b4ee666e71ba5c43c47fb63772`; [OpenCode](https://opencode.ai/docs/providers/) MIT at `7bfda96047aea7dd28fc61dbfa7c69bea670849e`; [LangGraph](https://docs.langchain.com/oss/python/langgraph/persistence) MIT at `3e3dbd42c5329dd404669ccd923c005c814bee3a` | Reference implementations and official docs; no runtime adoption | Reuse concise ranked repository context, strict separation of plan and tool policy, explicit provider configuration, context budgets, and durable append-only/checkpointed state | Aider/OpenCode/OpenHands/LangGraph bring their own dependency/runtime and hardware footprints; OpenHands additionally depends on an execution sandbox for coding-agent use. No packages or source code added. This is a point-in-time license metadata check, not legal advice or a full dependency/security audit. | **Research only for M08-B; not installed, copied, or adopted** |
| Authorized reverse engineering | [REA](https://github.com/morluto/rea), MIT for REA-authored code | External tool + MCP server + instruction skills | Broad app/runtime/binary-analysis workflows may save substantial effort | Large dependency/tool surface; third-party material retains its licenses; commercial tools are separately licensed. Use only for owned/authorized targets and an isolated copy. Re-audit exact release and notices before adoption | **Evaluate in M05; not installed** |
| Agent workflow instructions | [mattpocock/skills](https://github.com/mattpocock/skills), MIT repository license | Agent instruction files | Reusable methods/prompts can inform coding workflows; instructions do not implement tools or prove agent behavior | Review files as untrusted project content, remove conflicting or overbroad directions, pin a reviewed revision, and do not treat a skill as authorization enforcement | **Read/reference only; selectively adapt later** |
| Windows container runtime | [Docker Desktop](https://www.docker.com/legal/docker-subscription-service-agreement/) (proprietary; subscription terms depend on use and organization eligibility) | Optional Windows container runtime | Could manage Windows containers on supported Windows hosts; adds runtime, image, update, and licensing surface | Process-isolated containers share the Windows kernel; Hyper-V isolation still needs independent host-boundary validation. Do not rely on free-tier eligibility as a product requirement | **Compared for M06-B; not installed, selected, or adopted** |
| WSL Containers API | [Microsoft.WSL.Containers](https://www.nuget.org/packages/Microsoft.WSL.Containers), MIT, v3.0.5 package listing as consulted 2026-11-23; [WSL Containers CLI](https://learn.microsoft.com/en-us/windows/wsl/wsl-container) | Optional Microsoft SDK/API over installed WSL | New local container-management interface; depends on the WSL version and Linux distribution/runtime ecosystem | No integration test here; WSL host file, process, network, and service integration remain incompatible with treating it as Jarvis's adversarial-code boundary | **Compared for M06-B; no package added or adopted** |
| M09 Python acceptance image | [Official Python Docker image](https://hub.docker.com/_/python), Debian slim variant; exact pulled digest `python@sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b` (2026-11-27) | Synthetic Python execution acceptance only | Supplies Python 3.12 in the existing Docker Desktop Linux engine; runtime pin is immutable by digest | Python code is PSF-licensed; Debian base and bundled components have separate notices/licenses. Exact image SBOM/license closure not audited. The image is untrusted as a security boundary by itself; run only with the M09 restrictions and synthetic source. Do not treat Docker configuration as containment evidence | **Pulled from Docker Hub for M09 acceptance; not a general product dependency** |

## 3. Key distinctions

### Software versus instructions

- **Executable software** includes application frameworks, libraries, runtimes, SDKs, MCP servers, and browser automation tools. It has dependencies, execution surfaces, and runtime security concerns.
- **Agent skills** are instruction documents that describe a workflow. They may influence agent behavior but cannot enforce workspace permissions, restrict operating-system access, or guarantee correctness.
- **Model weights and datasets** are separate artifacts with their own terms and provenance. An inference runtime's license does not automatically cover them.
- **Commercial analysis tools** integrated by REA retain their own licensing and entitlement requirements.

### Proposed adoption stages

1. **M01:** M01-A through M01-E are merged. Cross-workspace consent remains unresolved and denied by default; see the acceptance matrix.
2. **M02-A:** local-only Ollama adapter implemented with no model download. Model selection and performance evaluation are open; target RAM and Windows version are now recorded in [M02-A adapter documentation](M02A_OLLAMA_ADAPTER.md), but CPU and free disk remain unknown.
3. **M02-M03:** benchmark local model and speech candidates on the actual target Windows laptop before selecting models or claiming resource fit. M03-B2 provider configuration remains explicit and does not approve one permanent model/runtime.
3. **M04 onward:** integrate one connector at a time behind explicit policies; review security advisories and test least privilege.
4. **M05-M07:** adopt REA, OpenCode, or Playwright only for user-authorized targets/tasks with isolation and an explicit approval path.

## 4. Supply-chain and security controls

Before adding any dependency or external tool:

- Pin a release or commit; record its upstream URL, exact version, package/license, transitive dependency inventory, and update owner.
- Read the license at the exact revision and identify bundled assets, models, fonts, native code, and third-party notices.
- Review release provenance, security policy/advisories, maintenance activity, and open vulnerabilities.
- Prefer official releases and integrity-checked package sources; do not run install scripts or downloaded binaries without review.
- Keep runtime/connector permissions minimal. Do not expose local services publicly by default.
- Require explicit approval for writes, external communications, file changes outside approved roots, or high-impact actions.
- Re-run license and security checks when versions or lockfiles change.

## 5. Evidence and limitations

This audit consulted official project repositories and documentation linked above, plus upstream SQLite documentation. It is a point-in-time screen, not legal advice, a complete transitive-license audit, a penetration test, or a compatibility test. No P4 candidate was installed, built, benchmarked, or executed. License labels must be reconfirmed against the exact revision and all shipped model/assets before redistribution or deployment.

## 6. Primary references

- [SQLite copyright and FTS5](https://www.sqlite.org/copyright.html), [FTS5 docs](https://www.sqlite.org/fts5.html)
- [Ollama repository and security policy](https://github.com/ollama/ollama)
- [LM Studio Bionic API documentation](https://lmstudio.ai/docs/developer/core/server/bionic-api)
- [Tauri capability model](https://v2.tauri.app/reference/acl/capability/) and [Windows prerequisites](https://v2.tauri.app/start/prerequisites/)
- [faster-whisper](https://github.com/SYSTRAN/faster-whisper)
- [openWakeWord](https://github.com/dscripka/openWakeWord)
- [MCP Python SDK security policy and advisories](https://github.com/modelcontextprotocol/python-sdk/security)
- [Playwright](https://github.com/microsoft/playwright)
- [OpenCode permission documentation](https://opencode.ai/docs/permissions/)
- [Codex CLI source/license](https://github.com/openai/codex), [CLI sandbox and approval options](https://github.com/openai/codex/blob/main/codex-rs/cli/src/cli.rs)
- [T3 Code product](https://t3.codes/) (candidate only; verify exact license/source and hosting behavior before any integration)
- [REA license and third-party notices](https://github.com/morluto/rea)
- [Matt Pocock skills](https://github.com/mattpocock/skills)
