English | [简体中文](./README.md)

# ForTest-Fast

A native Windows desktop tool developed with the assistance of Codex for software test engineers, focused on Jenkins deployment, high-quality test case generation, and DingTalk event archiving.

[Download ForTest-Fast](https://github.com/wiksongkim-arch/ForTest/releases/tag/fast-v0.2.21.261225005) · [Report an issue](https://github.com/wiksongkim-arch/ForTest/issues) · [Contribute](CONTRIBUTING.md) · [Report a security issue](SECURITY.md)

## Introduction

ForTest-Fast is a Windows desktop tool developed with the assistance of Codex for software test engineers. It turns repetitive and fragmented testing work into clear, reusable, and traceable workflows, reducing the need to switch repeatedly among requirement documents, models, test case templates, and deployment platforms.

The current release is a fully native Windows x64 desktop application. It does not depend on a browser interface and does not start Streamlit, FastAPI, or a local web service. It contains **Jenkins Quick Deploy**, **Test Case Generation**, and **EIM Monitoring**.

## v0.2.21.261225005 Highlights

- Install alongside the [standard edition](https://github.com/wiksongkim-arch/ForTest/releases/latest). Fast keeps its own settings, saved credentials, startup entry and update channel. System environment variables and the local Codex login remain shared. Configure connections on first launch. Uninstalling Fast leaves the standard edition intact.
- Fix intermittent DingTalk output failures while a copied template workbook is still initializing: transient gateway states such as `invalidRequest.document.stillInitializing` are retried with bounded waits on idempotent steps and redacted error codes are logged; timeouts still surface the real error code and message, while permission, missing-node and unsupported-format errors fail fast.
- Fix reasoning effort and inference speed showing "Not applicable / Standard" for DeepSeek and other non-Codex models in capability-routed tasks: task details and logs now show the effective capability-aware values, and providers without the capability show a localized "Not applicable" in Simplified Chinese, Traditional Chinese and English.
- Fix DeepSeek configurations in capability routing not applying the provider preset protections: saving and the settings editor now normalize DeepSeek to text-only and JSON Object output while sending `thinking` and `reasoning_effort`; legacy migrated flags no longer cause unsupported requests.
- Surface redacted HTTP status and DingTalk gateway JSON-RPC error codes and messages when MCP calls fail, instead of reporting only an exception type; output failures now retain the real cause.
- Align test case generation with the standard ForTest edition: golden regressions now cover section splitting, image allocation, prompts and model requests, structured validation, retries and fallback, template parsing, and Excel output.
- Fix “Test Current Settings” in DingTalk document settings reporting “no worksheet” on gateway business failures. Worksheet listing, document content reads and output writing now surface redacted error codes and messages, and only report an empty template after a successful call with no sheets.
- Work with mixed DingTalk gateway nodes: MCP requests now use the protocol version supported consistently across gateway nodes, avoiding intermittent HTTP 400 errors in “Test Current Settings” and template loading.
- Content template load failures now trigger the “template load failed” safe degradation and log entry instead of silently producing empty field specifications and component templates.
- Open the [DingTalk MCP Market](https://aihub.dingtalk.com/#/mcp-market/mcp) from test case settings. Get the Docs and Sheets connections separately, paste each HTTP URL or JSON configuration and run a read-only check. Keep these credentials private.

## Core Capabilities

### Jenkins Quick Deploy

Built on the Jenkins REST API and parameterized Pipeline jobs, this module uses the test environment as its primary organizational dimension. Multiple projects and their target branches can be grouped into one iteration and deployed immediately or on a schedule. Deployment subtasks within the same iteration are submitted to the Jenkins queue in parallel, while separate iteration tasks run in sequence to improve efficiency without losing predictable iteration order.

The module brings together Jenkins connections and project configuration, single deployments, iteration deployments, save-only drafts, scheduling, task queues, status tracking, same-task redeployment, per-run history, task cancellation, and recycle-bin management. It is designed to remove the repetitive work of opening Jenkins, selecting parameters, triggering jobs one by one, and continuously checking results across multiple clients, projects, and branches.

### Staged Test Case Generation

Following a real-world test case authoring process, generation is organized into stages such as **requirement decomposition, image understanding, component matching, case generation, and template-based output**. Large illustrated requirements are split by heading hierarchy and safe processing boundaries, preserving context and image associations while each section is handled. Every AI stage can use its own prompt, model, and parameters, together with team-specific field rules and reusable test case component templates.

This staged and constraint-driven approach is intended to reduce context omissions, model hallucinations, and format drift that may occur when an entire large illustrated requirement is sent directly to a single agent. The system supports line-based batch task creation, FIFO scheduling, parallel tasks, lifecycle status management, local result backups, and online document output. With suitable source requirements, model capabilities, template configuration, and human review, it can support output at the scale of thousands of test cases, with the goal of producing broad coverage, executable steps, maintainable content, and consistent formatting.

The current release primarily uses **document MCP integration** for online documents and provides focused support for **Codex CLI** discovery, configuration, model selection, and runtime version management. Additional document platforms and model integrations will be added gradually. Refer to each Release and the in-app connection checks for the currently supported scope.

### EIM Monitoring

EIM Monitoring is visible by default. Complete DingTalk authorization and configure the source group and archive destination before explicitly starting a task. Previously running tasks follow the restore preference under Connection and Runtime Settings.

EIM Monitoring receives DingTalk group events through a pinned, verified DWS v1.0.60 runtime with an isolated configuration directory. Events pass through normalization, deduplication, restricted EIM DSL rules, and bounded retries before being written to DingTalk Docs, Sheets, or AI Tables. When commit status is uncertain, ForTest-Fast reads back the idempotency marker first; disconnect gaps that cannot be reconciled reliably are surfaced as Degraded.

Tasks support structured rules and mappings, sanitized sample tests, immutable versions, log export, credential-free configuration import/export, a recycle bin, tray operation, and startup restoration. Deterministic tasks never call AI. Optional AI build and runtime steps are restricted to registered actions, explicit input fields, daily budgets, and failure policies. See the [EIM Monitoring Guide](docs/eim-monitoring.en.md) for connection, permission, self-loop, cost, privacy, and troubleshooting details.

## Codex Skill Validation and Roadmap

In addition to the three modules delivered in the desktop application, the project has validated several testing workflows in Codex Skill form. The capabilities below may be productized gradually according to stability and real-world feedback; **they are not currently bundled as stable features in the latest desktop Release**:

1. **Reverse requirement completion**: infer and complete missing requirement descriptions and acceptance criteria using existing implementations, test materials, and business context.
2. **Requirement analysis and gap detection**: inspect coverage, boundary conditions, error scenarios, roles and permissions, ambiguities, and contradictions across a requirement.
3. **Production issue diagnosis bot**: organize symptoms, logs, environments, and historical information into a structured investigation path that helps identify likely causes and verification steps.
4. **Automated test case execution**: explore connecting structured test cases to automation tools and collecting execution status, evidence, and results.
5. **More end-to-end testing capabilities**: including additional platform integrations, local-code-based requirement analysis, requirement research and archiving, local project code management, and database management.

This roadmap describes the current direction of exploration and is not a commitment to a specific version, release date, or delivery scope.

## Engineering and Usability

- Native Qt desktop experience with system, light, and dark appearance modes.
- Instant switching among Simplified Chinese, Traditional Chinese, and English.
- Configuration, task history, logs, and generated files are stored under `%LOCALAPPDATA%\ForTest-Fast\UserData` instead of the installation directory.
- Secrets are stored separately from ordinary settings, and credentials are redacted from logs and error messages.
- Built-in task queues, recycle bins, actionable error messages, and recoverable data migration.
- Lifecycle logs capture window/tray exit paths, Windows session shutdown, event-loop return, and redacted exceptions, with a heartbeat that detects a previously interrupted run.
- Configurable GitHub Release update checks; downloading and installation always require an explicit user action.
- The installer includes application dependencies, the Codex CLI runtime, and pinned DWS v1.0.60, so end users do not need to configure Python or a global DWS runtime.

## Quick Start

### System Requirements

- Windows 10 version 1809 or later, or Windows 11
- 64-bit operating system (x64)
- A reachable Jenkins service and an account with the required permissions for Jenkins features
- Network access and valid credentials for the relevant document and model services
- For EIM, use a DingTalk account that can complete the official OAuth/QR flow, see the source group, and read and write the archive destination

### Installation and First Use

1. Open [GitHub Releases](https://github.com/wiksongkim-arch/ForTest/releases/tag/fast-v0.2.21.261225005) and download `ForTest-Fast-Windows-x64-Setup-0.2.21.261225005.exe`.
2. When upgrading from `0.2.18` or earlier, download and run the new installer directly; those versions do not recognize dated iteration tags in their update checker.
3. Compare the file against the SHA-256 value on the Release page, then run the installer. ForTest-Fast installs to the current user's directory by default and does not require administrator privileges.
4. Start ForTest-Fast and complete the required setup shown on the home screen:
   - Quick Deploy: enter the Jenkins URL, username, and API Token, then test the connection.
   - Test Case Generation: configure the document MCP, output destination, models, and prompts. When using Codex CLI, follow the in-app guidance to sign in or select a runtime.
   - EIM Monitoring: open Connection and Runtime Settings, complete official DingTalk authorization, and confirm group discovery and event capabilities.
5. Return to the relevant workspace and create a deployment, generation, or monitoring task.

> The current public installer is not signed with an Authenticode certificate, so Windows may display an application reputation warning. Download it only from this repository's Releases and verify its SHA-256 first. Do not run a file whose source or digest does not match.

## Interface Preview

### Jenkins Quick Deploy

Refresh projects, run single or iteration deployments, schedule tasks, and track execution status.

![ForTest-Fast Jenkins Quick Deploy interface](png/1en.png)

### Staged Test Case Generation

The generation page provides direct access to online output, local backups, the task queue, and the recycle bin.

![ForTest-Fast test case generation task interface](png/2en.png)

Open the document tab in test case settings to get connection instructions and check MCP.

![Docs and Sheets MCP settings](png/mcpen.png)

Each processing stage can use its own model, prompt version, and test case component template, allowing a team's methodology to become a reusable workflow.

![ForTest-Fast staged test case configuration interface](png/3en.png)

### AI and Runtime Settings

Manage model configurations, Codex CLI sources and versions, models, and reasoning parameters in one place, with individual connection checks.

![ForTest-Fast AI and Codex CLI settings interface](png/4en.png)

![Refresh the provider model list](png/aien.png)

![ForTest-Fast Codex CLI version selection dialog](png/8en.png)

### EIM Monitoring

The overview brings the connection boundary, runtime metrics, task states, and governance actions together. The task workbench tests rules, publishes immutable versions, and requires an explicit start.

![ForTest-Fast EIM Monitoring overview](png/7en.png)

### Batch Tasks and Application Updates

Link mode accepts multiple requirements-document addresses, one per line. Tasks are created and started in input order, and the editor scrolls both horizontally and vertically.

![ForTest-Fast multi-link batch task dialog](png/6en.png)

Appearance now lives in Settings immediately after AI Settings. The Other tab can target a GitHub repository and either check for or immediately install a Release update.

![ForTest-Fast automatic update settings interface](png/5en.png)

> Preview images use demonstration or redacted data. Before attaching an image to an Issue, remove document links, accounts, tokens, local paths, and business data.

## Current Limitations

- Only a Windows x64 desktop edition is currently available; macOS, Linux, ARM64, and web editions are not supported.
- The first EIM release supports DingTalk only. Official DWS v1.0.60 filters messages sent by the currently authorized OAuth account through `isSelfLoop`; ForTest-Fast keeps this boundary visible in the UI and does not bypass it through polling or private APIs. Messages from other members and bots are monitored normally.
- Online requirements currently use the document MCP workflow; other collaboration platforms have not yet been released as stable capabilities.
- Codex CLI is the primary model invocation path currently under focused validation. Treat other models and compatible interfaces according to their in-app check results.
- Jenkins, document platform, and model operations remain subject to the permissions, network access, certificates, and quotas of those external services.
- Generated test cases assist analysis and must still be reviewed by a test engineer against the actual requirement before release or execution.

## Repository Structure

| Path | Description |
| --- | --- |
| `windows_native/` | Native Qt desktop application, Jenkins module, UI components, runtime management, tests, PyInstaller configuration, and Inno Setup installer scripts. |
| `backend/` | Shared business core for AI configuration, prompts, generation workflows, the EIM event engine, settings models, and security validation. |
| `services/` | Integrations for document MCP, spreadsheet output, and requirement document processing. |
| `utils/` | Shared utilities such as Excel output and default template loading. |
| `tests/` | Unit, integration, security, and regression tests for the shared business core. |
| `windows_native/tests/` | Tests for the native desktop application, Jenkins integration, task scheduling, startup flow, and offscreen UI. |
| `windows_native/assets/` | Application icons and bundled templates that are licensed for redistribution. |
| `png/` | Redacted interface previews used by the Chinese and English READMEs. |
| `.github/` | Issue and Pull Request templates plus Windows CI workflows. |
| `docs/` | EIM user guides plus long-lived security, privacy, and source publication documentation for maintainers. |
| `scripts/` | Maintenance utilities such as data migration scripts. |

Build artifacts, virtual environments, user configuration, logs, one-off validation records, and development assistant files are ignored by Git and are not part of the published source package.

## Development, Testing, and Packaging

Run the complete build in a 64-bit Windows PowerShell session:

```powershell
powershell -ExecutionPolicy Bypass -File windows_native\build.ps1
```

The build script creates an isolated environment and then performs:

1. Source privacy gate;
2. Native desktop and offscreen UI tests;
3. Shared business core regression tests;
4. Windows x64 application packaging and PE architecture checks;
5. Artifact privacy gate and packaged startup diagnostics;
6. Inno Setup installer generation.

The resulting installer is written to `windows_native/dist/installer/`. See [`docs/security/package-privacy.md`](docs/security/package-privacy.md) for the privacy boundaries covering runtime data, installer contents, and the public repository.

## Source Availability and Collaboration

ForTest-Fast welcomes contributions within clearly defined boundaries:

- Use [GitHub Issues](https://github.com/wiksongkim-arch/ForTest/issues) to report reproducible problems or suggest improvements. Do not attach real credentials, private documents, or internal service addresses.
- Before contributing code, read [`CONTRIBUTING.md`](CONTRIBUTING.md) and [`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md). Keep changes focused and include the relevant tests and localized UI text.
- Whenever `README.md` or `README.en.md` changes, update the other language in the same commit and verify the matching screenshots, links, and capability boundaries.
- Report security vulnerabilities through the private channel described in [`SECURITY.md`](SECURITY.md), rather than disclosing them first in a public Issue.
- Pull Requests and pushes to `main` or `fast` run the privacy gate and both regression test suites on Windows.

This project's source is published under the [PolyForm Noncommercial License 1.0.0](LICENSE). Personal learning, research, testing, and other noncommercial uses are permitted, as are modification and distribution within the same noncommercial boundary. Commercial use, commercial integration, or redistribution for a commercial purpose requires separate written permission from `wiksongkim-arch`. Third-party dependencies, fonts, icons, and templates remain subject to their respective licenses.

ForTest-Fast is therefore a **source-available** project, not open-source software under the OSI definition. Before downloading, using, or distributing it, refer to the complete [`LICENSE`](LICENSE) text in this repository.
