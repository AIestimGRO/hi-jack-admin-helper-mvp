# JACK 7 — Cognitive routing (2026-12-05)
Status: approved direction; staged implementation, not a claim of production acceptance.

## Scope
All owner discussions and operational domains: staff, tasks, inventory, iiko, finance, ratings, tournaments, JACKSIDE, documents, and future tools. Do not design a separate conversational brain for every subsystem. Existing approved domain workflows and authorization boundaries remain authoritative.

## Routing
1. Exact, unambiguous, validated deterministic workflow or read of a referenced result: no model call. Preserve source ID, revision, timestamp, actor and scope. An unknown outcome of a write is never retried by a model.
2. Future optional local inference: classify intent, resolve references, propose a registered read-only workflow, or answer with verified evidence. Reject uncertain, malformed or multi-intent outputs; do not let a local model bypass the executor, authorize writes, make facts up, or execute shell/code. Test resource capacity and Russian language quality before enabling; a local model is not yet selected or installed.
3. Existing approved API profiles: resolve ambiguity, conflicting evidence, novel goals, or explicit owner escalation. Select bounded effort; preserve the conversation and evidence. Reuse existing API reservations and caps. On a repeated answered question, try at most one recovery escalation under existing policy, otherwise stop with an actionable blocker. Exact normalized repetition is only the initial detector; paraphrased loops and cross-session progress are later acceptance work.
Keep immediate answers to simple questions fast; do not require the owner to select a model for known deterministic operations. Allow explicit requests for deeper analysis; do not infer new API model IDs from ChatGPT product labels.

## Universal conversation state
Persist source references, outgoing delivery receipt, user question, prior answer, task/mission, current intent, open issues, evidence and decisions. Resolve explicit replies to an exact authorized source; implicit references only where the active subject is unambiguous and fresh. Never assume an old approval authorizes a new action. Retain distinct subjects and privacy boundaries. Retrieve relevant context instead of submitting complete chat history. Reuse existing authoritative stores, not an unverified parallel memory.

## Actionable report contract (target for every domain)
- What was checked, source IDs and exact revision/date; status and completeness.
- Findings and consequences, not merely number of errors.
- Each issue: stable issue ID/type, affected object, observed vs expected fact, source record/reference, blocking/warning, why it matters.
- A precise question or proposed next step for each unresolved issue; distinguish facts from hypotheses and what the owner must decide from what JACK can verify itself.
- Do not ask for facts available through registered read tools. Include a concise Telegram summary and detailed report/attachment when necessary; bind follow-ups to the report revision. If no issues, state that explicitly.
- For sensitive data, mask identifiers in chat; use authorized sources for detail. Never change source data just to resolve an explanatory question.

## Staged delivery and acceptance
A: repair rating fixture and feature-disabled behavior; general repeated-question recovery; test existing deterministic paths and permission invariants.
B: unify contextual report envelope and read resolver, starting with rating as one fixture but including inventory, personnel, finance and tasks; preserve the current operation-specific reports.
C: evaluate a small local model in shadow mode; measure CPU/RAM/latency and intent accuracy, false routing, privacy, concurrency, total VPS cost. Route only after benchmark acceptance. No extra hardware commitment by default.
D: tune context retrieval, loop detection and escalation; expand to further domains after replay tests.
Track API calls and tokens by route, cost per answered request, repeated clarifications, wrong-context/false-route rate, first-answer success, latency, write/approval violations. Compare replay against existing baseline and use zero API for deterministic tests. Existing daily USD 1 and monthly USD 31 limits unchanged; do not raise without owner approval. Mandatory regression and live verification before production acceptance.
