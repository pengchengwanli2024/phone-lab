# Conversational Workbench Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans task-by-task. Independent modules may use superpowers:dispatching-parallel-agents.

**Goal:** Deliver a persistent contextual conversational assistant, declarative business cards and authenticated agent interoperability through the existing shared backend.

**Architecture:** Keep Python stdlib/SQLite and shared inline JavaScript/CSS. Add isolated copilot storage, protocol adapters and UI modules, integrating through narrow checked seams. Reuse existing bounded agent runtime, organization evidence, SeaLeap library and local executors; never execute source instructions or model HTML.

**Tech Stack:** Python 3.11+, SQLite, native JavaScript, CommerceUI 1.1.2; pinned A2UI 0.8 restricted standard-catalog components and A2A 0.3 JSON-RPC polling subset.

**Spec:** `docs/superpowers/specs/2026-11-12-commerce-workflow-ui-design.md`, extended by the user's explicit implementation instruction for all-stage chat, three hosts, generated UI, A2UI/A2A and image-assisted visual design.

## Global Constraints

- Shared browser/Harness inline assets; existing blue-white and neutral dark/system tokens.
- Read current coordination and hashes before shared entry edits; no other gateway/service restart.
- New dialogue persistence contains business context, never credentials or host chat history.
- Bounded reads and explicit model requests; proposal review binds scope and result hashes.
- No external store writes, device execution, public deployment or credentials inferred from UI.
- Original directory has no Git: save private hashes/diffs and verify; do not initialize or overwrite public copy.

## Review Focus

- Scope or object changes between user turn and approval must invalidate that approval.
- Concurrent sends, duplicate requests and reload must not create duplicate model calls or tasks.
- Unsupported UI nodes, action names, cyclic trees and oversized payloads must fail closed.
- Three hosts must discover and read the same thread/run IDs; a client label is not authorization.
- Missing model/source dependencies must show truthful recoverable states, not fabricated completion.

## Task 1: Durable contextual dialogue

Files: create `commerce/copilot/__init__.py`, `commerce/qa/test_copilot.py`; extend only necessary `agent_runtime` scope/policy.
Interfaces: `Copilot(service).invoke(name,args)` and `definitions(schema,string)` expose open/list/get/send/update_context/cancel/apply. A thread freezes explicit context and contains ordered turns linked to existing agent run IDs. Send is nonblocking and idempotent. Get returns `id`, `context`, `context_sha256`, `turns`, `latest_run`, optional generated `surfaces`.
- [x] Write/run failing tests for persistent multi-turn dialogue, concurrent duplicate send, changed context, forbidden parameters and reviewed action binding.
- [x] Implement transactions, bounded validated projections and existing runtime reuse; test red→green.
- [x] Preserve API backward compatibility and existing role tests.

## Task 2: Protocol contracts

Files: create `commerce/protocols/a2ui.py`, `a2a.py`, `__init__.py`, `commerce/qa/test_agent_protocols.py`.
Interfaces: `a2ui.surface(run, context)` emits v0.8 messages using a bounded standard component subset. `a2a.agent_card(origin)` and `a2a.dispatch(service,request)` handle authenticated local discovery and JSON-RPC message/send, tasks/get, tasks/cancel. Dependencies on copilot exposed through service invocation, no extra worker.
- [x] Pin official source/schema; write/run failing serialization, malicious tree, unsupported RPC, task/state and idempotency tests.
- [x] Implement honest subset capability declarations and error responses, reject arbitrary HTML/URLs/tools; test red→green.
- [x] Expose no streaming/push/public network capabilities that are not implemented.

## Task 3: Shared conversational UI

Files: create `commerce/web/copilot-ui.js`, `.css`; add no framework.
Interfaces: `CommerceCopilot({api,ui,toast,modal,closeModal,getContext,isActive})` returns `view()`, `open(context?)`, `close()`, `afterPaint()`, `contextChanged()`; own namespaced actions. Persistent thread history, messages, explicit context update, queued/working/cancel/retry/review states and safe A2UI renderer use existing shared components.
- [x] Implement desktop dock/tablet drawer/mobile full screen, original focus/scroll restore and input retention.
- [x] Render actionable missing-data and review cards; consume only declared safe schema/actions.
- [x] Provide DOM hooks for keyboard, navigation and synthetic backend tests; no automatic model calls on opening.

## Task 4: Integration and business continuity

Files: narrow changes in `service.py`, `mcp_server.py`, `server.py`, `ui/build.py`, `web/app.js`, `ui/primitives.css`; independently scoped report helper/tests if needed.
- [x] Register shared tools and accurate MCP annotations, authenticated Agent Card/RPC routes and inline source blocks.
- [x] Add global assistant trigger/current-context bridge across all modules without replacing business forms.
- [x] Fix report filter scope, source-linked order work and task continuation; isolate noncritical initial-load failures; enlarge narrow action targets.
- [x] Build using `python3 commerce/ui/build.py`, then `--check`; validate existing tests.

## Task 5: Visual production, acceptance and launch readiness

Files: private evidence, sanitized reference/adaptation and delivery docs, deterministic isolated QA.
- [x] Generate one image direction with built-in image; inspect and save reference, implement as real components.
- [x] Read provided article and repositories; record exact accessible sources and adaptation boundaries, do not claim blocked sources read.
- [x] Verify multi-turn chat, generated form/action, source updates, cancelling, reload persistence, 390/768/1024/1440 light/dark/system, keyboard/modal focus, actual MCP and installed Harness isolated bridge.
- [x] Run independent review and fix important findings with regressions.
- [ ] Package offline release with actual checks and explicit remaining real-model/store/host/deployment boundaries; do not claim production online without an authorized target and real acceptance.

Execution authorization: user's 2026-11-12 message explicitly requests proceeding through implementation; no repeated design approval gate. Independent code modules may proceed concurrently with narrow integration owned by the root agent. Public publishing and external configuration remain outside implied authorization.

## Current acceptance

Local Tasks1–4 and image/source/browser/transport/isolated-Harness acceptance are verified. Python core360 tests:359 pass,1 skip; optional external-source suites remain separate. The user subsequently authorized using DeepSeek or Codex directly. Existing signed-in Codex CLI inference is now verified with real synthetic-business reads, three-turn memory and reviewed/idempotent local report creation. The commerce service alone was reloaded under an idle audit, database backup and activation lock; other gateways and devices were untouched. Codex provider9, agent41 and copilot15 relevant regression tests pass, including the independently reviewed process-group cleanup fix. The public deployment/release task remains incomplete: target environment/access boundaries and open-source cleanup are separate. No public publish occurred. The saved ZIP is a private change bundle, not a standalone production deployment. Full details: `commerce/qa/ASSISTANT_DELIVERY_2026-11-12.md`.
