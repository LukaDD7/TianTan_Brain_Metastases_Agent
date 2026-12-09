---
name: agent-interface-audit
description: Audit and implement agent-facing contracts when creating or changing agents, tools, function calling, JSON Schema or Pydantic models, I/O, memory/state/context/session, handoffs, references, indices, execution identity, validation, retries, repair, recovery or quarantine. Use also to diagnose recurring field errors, whole-output rejection, lost handoffs or inconsistent related fields.
---

# Agent interface audit

## Prompt-first, Code-second

For semantic failures, start with the task and clinical guidance in the prompt or runtime skill, then inspect the context and interface the model sees, then consider model and inference strategy. Change runtime logic when an engineering responsibility or a reliable safety boundary calls for it. Fix confirmed deterministic defects directly, including broken timeouts, ineffective capacity changes, incorrect state transitions and lost bindings.

Improve the quality of the task description. Remove conflicting or repeated instructions, explain reusable reasoning methods and keep examples applicable across cases. Give the agent the actual sources it needs to distinguish facts, inferences and missing information, judge evidence applicability and revise a clinical finding. Avoid one-off checks, new required fields and clinical rules driven by a single failure. The runtime owns deterministic binding, assembly, state, authorized access and traceability. Independent review evaluates factual fidelity, evidence applicability and clinical judgment. Keep conditional and competing paths visible to clinicians with their prerequisites, risks and specific review findings. Clinical decisions belong to the treating team.

This skill guides the coding agent. Verify that any changed clinical prompt or runtime skill is present in the actual first-answer and repair requests. Compare saved replies with an authorized live recheck when evaluating a semantic change.

## Workflow

1. **Understand the semantic task.** Describe one real decision the agent makes, the evidence it needs and the result it communicates. Identify the execution work that can be done without interpreting meaning.
2. **Map the current contract.** Trace one ordinary request and a failed reply through the actual provider payload, response schema, parser, reference resolver, canonical validator, storage and downstream reader. Inspect tests and the retry payload. Record which snapshot owns every reference.
3. **Audit leakage.** For each required field, identify which decision uses it. Look for storage paths, copied execution IDs, positions, duplicated facts, irrelevant tool parameters and broad schemas with narrower validators. Include prompts, repair schemas and error messages.
4. **Allocate responsibility.** Assign evidence interpretation, tradeoffs and uncertainty to the agent. Assign identity, reference resolution, structural assembly, state transitions, deterministic checks and defaults to the runtime. Identify safety decisions that require independent review.
5. **Design the boundary.** Sketch the semantic input and output, request-local vocabulary, canonical object and persisted receipt. Use one authority for the allowed values. Attach references to their objects. Bind replies to the originating request outside the agent payload. Specify how stored older records are read.
6. **Audit failure and recovery.** Separate field, item, dependent-object, whole-output and safety failures. Collect independent issues before retry. For related fields, edit the smallest complete semantic unit. Specify which siblings survive, when quarantine is safe, which errors must reject the submission and where the original is retained.
7. **Implement and verify.** Reproduce the observed failure with the saved reply or an authorized live synthetic call. Add focused regression cases for the changed boundary and verify downstream report and the visibility of review findings. Compare the original with the merged result outside the permitted scope. Distinguish original replies, reconstructed fixtures, and live results. Iterate as evidence arrives.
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

Inspect the actual first-answer and repair POSTs through the ordinary adapter. Check the forced function name, response envelope, argument JSON, canonical validation and request-local binding separately. Record gateway request ID and completion ID separately. Distinguish gateway acceptance, completed function calls and verified runtime outputs. For development, run the authorized synthetic dataset with the provider's actual limits and record each real send and its outcome.

## Schema Drift Audit

Compare each role's reviewed field list against canonical fields, nested types, aliases, prompt inputs, handoffs, dynamic tool branches and the provider's final parameters. Inject an optional and a required storage-only field, a rename and an unreviewed nested container. Verify explicit mappings, empty reference sets, request-local references, repair scopes and which upstream fields can grant access to evidence.

## Transport Boundary Audit

Trace scheduling, HTTP dispatch, response parsing, structural repair and independent review. Record observed phases, cause types, errno, status, safe response metadata and missing usage. Exercise relevant failure paths and concurrent runs when a change affects them. Keep the original dossier, current draft and matching review identifiable in the clinician-facing report.

## Retry / Idempotency Audit

Verify immutable request parameters and logical identity across distinct physical attempts. Record each send with actual usage and elapsed time. Check terminal and transient errors, jitter, Retry-After, interrupted backoff and uncertainty after a lost response. Require documented provider support before depending on idempotency. Apply downstream capacity reservations only in explicitly selected research modes. Keep structural repair, regeneration and clinical revision separately identifiable.
