---
name: agent-interface-audit
description: Audit and implement agent-facing contracts when creating or changing agents, tools, function calling, JSON Schema or Pydantic models, I/O, memory/state/context/session, handoffs, references, indices, execution identity, validation, retries, repair, recovery or quarantine. Use also to diagnose recurring field errors, whole-output rejection, lost handoffs or inconsistent related fields.
---

# Agent interface audit

## Workflow

1. **Understand the semantic task.** Describe one real decision the agent makes, the evidence it needs and the result it communicates. Identify the execution work that can be done without interpreting meaning.
2. **Map the current contract.** Trace one ordinary request and a failed reply through the actual provider payload, response schema, parser, reference resolver, canonical validator, storage and downstream reader. Inspect tests and the retry payload. Record which snapshot owns every reference.
3. **Audit leakage.** For each required field, identify which decision uses it. Look for storage paths, copied execution IDs, positions, duplicated facts, irrelevant tool parameters and broad schemas with narrower validators. Include prompts, repair schemas and error messages.
4. **Allocate responsibility.** Assign evidence interpretation, tradeoffs and uncertainty to the agent. Assign identity, reference resolution, structural assembly, state transitions, deterministic checks and defaults to the runtime. Identify safety decisions that require independent review.
5. **Design the boundary.** Sketch the semantic input and output, request-local vocabulary, canonical object and persisted receipt. Use one authority for the allowed values. Attach references to their objects. Bind replies to the originating request outside the agent payload. Specify how stored older records are read.
6. **Audit failure and recovery.** Separate field, item, dependent-object, whole-output and safety failures. Collect independent issues before retry. For related fields, edit the smallest complete semantic unit. Specify which siblings survive, when quarantine is safe, which errors must reject the submission and where the original is retained.
7. **Implement and verify.** Write a failing invariant test before changing the boundary. Exercise the ordinary provider path, illegal reference, wrong type, simultaneous errors, partial repair, quarantine, required source loss, wrong execution or case and downstream publication. Compare the original with the merged result outside the permitted scope. Use fixed historical replies when authorized and distinguish them from constructed corrections.
8. **Report.** Name the observed leakage and former owner, the new wire and storage contracts, code changes, evidence from tests and replay, and outstanding risks or domain acceptance. Record the effect on valid content and the reasons for rejections.

## Review checklist

- [ ] Semantic clarity. Each required field supports a specific task decision.
- [ ] Minimal exposure. Roles see the fields and parameters relevant to their work.
- [ ] Runtime independence. Storage layout, execution identity and positions stay in the adapter.
- [ ] Schema–validator alignment. Verify what the provider actually receives on both attempts.
- [ ] Request-scoped references. Test unknown, stale, ambiguous and wrong-namespace values.
- [ ] Deterministic offloading. The runtime owns identities, mappings and assembly.
- [ ] Local failure isolation. Check dependencies and required evidence before removing an item.
- [ ] Targeted repair. The merge preserves other fields and reruns full validation.
- [ ] Traceability. Retain the original, scope, actual edits, outcome and quarantine evidence.
- [ ] Regression safety. Verify historical readers, downstream use and safety boundaries.

## Provider Contract Audit

Inspect the actual first-answer and repair POSTs through the production adapter. Check the forced function name, response envelope, argument JSON, canonical validation and request-local binding separately. Record gateway request ID and completion ID separately. Distinguish gateway acceptance, completed function calls and verified runtime outputs. Real-provider probes must respect the authorized dataset, request count including retries, and output limit.

## Schema Drift Audit

Compare each role's reviewed field list against canonical fields, nested types, aliases, prompt inputs, handoffs, dynamic tool branches and the provider's final parameters. Inject an optional and a required storage-only field, a rename and an unreviewed nested container. Verify explicit mappings, empty reference sets, request-local references, repair scopes and which upstream fields can grant access to evidence.

## Transport Boundary Audit

Trace scheduling, budget reservation, HTTP dispatch, response parsing, structural repair and independent review. Record observed phases, cause types, errno, status, safe response metadata and missing usage. Exercise response loss after sending, caller cancellation, ledger write failure, failed review, and two simultaneous runs. Keep the original dossier, current draft and matching review identifiable through the final publication decision.

## Retry / Idempotency Audit

Verify immutable request parameters and logical identity across distinct physical attempts. Count each send against request, time and token limits and reserve downstream capacity. Check terminal and transient errors, jitter, Retry-After, interrupted backoff and uncertainty after a lost response. Require documented provider support before depending on an idempotency mechanism. Demonstrate single candidate admission and downstream execution with offline faults. Track structural repair, regeneration and clinical revision independently.
