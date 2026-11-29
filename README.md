# Acme Cloud Support Agent

A customer-support AI agent with **streaming chat** and **live voice** that share one brain and one memory. The agent verifies a customer, checks their subscription, contract and incidents, retrieves the policies that apply to their plan, and executes a simulated action after explicit confirmation. Questions it can't answer from policy are escalated to a human. Every step streams to the UI, with an observability drawer showing traces, model decisions, retrieval scores, tokens and cost.

- **Live demo:** https://18-118-203-51.sslip.io · **Loom walkthrough:** _add link_
- Try it: open **Demo accounts**, ask _"We had an outage last week. Are we owed service credits?"_, then give `AC-1042` and code `427199` when asked.

## At a glance

| Area | What's built |
|---|---|
| Chat | Next.js 15 + AI SDK v7 `useChat`. SSE streaming of tokens, **live step status** (in-place updates), **live tool cards** (running → retrying → done/failed), citations, Confirm and Escalation cards |
| Voice | **The brain's own speech pipeline** over Deepgram's streaming APIs, behind one WebSocket: Flux speech-to-text with semantic end-of-turn, Aura-2 text-to-speech, **barge-in** (speech stops at once and the thread keeps only what was heard), a hold message while tools run, word-by-word live captions, agent and mic waveforms. The brain is the only model: every turn is answered on the same thread as chat |
| Brain | FastAPI + LangGraph `StateGraph` with a Postgres checkpointer. One thread per session is shared by chat and voice |
| Judgment | **Gemini Decision 1** (calibrated probabilities, zero output tokens): injection, scope, intent, dialogue act (question, credentials, yes/no, acknowledgment, closing, unclear, wants a human), frustration, answerability, grounding |
| Generation | Gemini 3.5 Flash-Lite (planner, answers) and Groq `gpt-oss-120b`/`20b` when `GROQ_API_KEY` is set. Per-call failover with deterministic templates as the last resort |
| RAG | 14 policy docs → 53 header-aware chunks → pgvector HNSW + Postgres full-text, fused with RRF → local cross-encoder rerank → confidence gate |
| Tools | `verify_identity` → `get_subscription` → `get_contract_status` → `get_incident_history` → `search_policies` (tier-filtered) → `execute_action` (credit, refund, callback, 2FA reset, payment link) · `create_handoff_ticket` |
| Resilience | Timeouts, jittered retries, circuit breaker, model/provider failover, **free-tier quota budgeting**, keyword-search fallback, idempotent actions. A **Chaos menu** injects each failure live |
| Observability | Waterfall of spans (OpenTelemetry GenAI attribute names), the exact masked prompt, Decision 1 probabilities against thresholds, retrieval scores, tokens, TTFT, cost, voice latencies, live quota usage |
| Cost | $0 out of pocket: Gemini and Groq free tiers, Deepgram signup credit, Neon free tier, and one AWS `t3.small` (about $20 a month, paid from the AWS Free plan's credit). CI/CD on GitHub Actions is free for public repos |

## Architecture

```mermaid
flowchart LR
  subgraph browser["Browser · Next.js static UI"]
    direction TB
    chat["Chat<br/>AI SDK v7 useChat<br/>live steps · tool cards · confirm"]
    dock["Voice dock<br/>mic → 16 kHz PCM<br/>24 kHz playback · live captions"]
    drawer["Observability drawer<br/>traces · decisions · retrieval<br/>+ Chaos menu"]
  end

  subgraph ec2["AWS EC2 t3.small · us-east-2"]
    caddy["Caddy<br/>HTTPS · Let's Encrypt"]
    subgraph app["FastAPI brain · one container"]
      sse["/v1/chat<br/>SSE stream"]
      voice["/v1/voice/ws<br/>voice pipeline<br/>turn-taking · barge-in"]
      runner["Turn runner<br/>one thread per session<br/>chat + voice share it"]
      agent["LangGraph agent<br/>decide → plan → tools →<br/>assess → respond → confirm"]
      tools["Tools<br/>verify · subscription · contract ·<br/>incidents · policies · action · ticket"]
      rag["RAG<br/>hybrid search + RRF →<br/>local rerank → confidence gate"]
      models["Model client<br/>failover · circuit breaker ·<br/>free-tier quota budget"]
    end
  end

  subgraph ext["Managed APIs · free tiers"]
    flux["Deepgram Flux<br/>speech-to-text · end-of-turn"]
    aura["Deepgram Aura-2<br/>text-to-speech"]
    judge["Gemini Decision 1<br/>calibrated judge"]
    gen["Gemini 3.5 Flash-Lite<br/>Groq gpt-oss optional"]
  end

  db[("Neon Postgres + pgvector<br/>checkpoints · policy chunks ·<br/>mock CRM · actions · tickets · traces")]

  chat -->|"POST /v1/chat · SSE parts back"| caddy
  dock <-->|"WSS · PCM + UI parts"| caddy
  caddy --> sse
  caddy --> voice
  sse --> runner
  voice -->|"caller's turn as text"| runner
  runner --> agent
  agent --> tools
  agent --> rag
  agent --> models
  voice <-->|"mic audio · transcripts"| flux
  voice <-->|"reply sentences · audio"| aura
  models --> judge
  models --> gen
  tools --> db
  rag --> db
  runner -->|"checkpoints"| db
  runner -.->|"spans · decisions · scores"| drawer
```

**One brain, two channels.** Voice adds only I/O: Deepgram turns speech into text and text back into speech, and the API decides turn-taking and barge-in from Flux's events. Prompts, memory, tools, RAG, guardrails and tracing all live in the API, keyed by `thread_id = session_id`. A customer who verifies in chat and switches to voice isn't asked again; the voice greeting picks up where the chat left off ("Welcome back, Carol…").

**One wire format.** The brain emits AI SDK v7 UI-message parts (`data-step`, `tool-*`, `data-retrieval`, `data-confirm`, `text-*`, and transient `data-span`/`data-judgment` for the drawer). Chat receives them over SSE. In voice, the `text-delta`s are spoken sentence by sentence and the same parts travel down the voice WebSocket next to the audio. The browser runs voice turns through `readUIMessageStream`, so both channels render identically. The stream is checked against the SDK's own `uiMessageChunkSchema`.

### The agent graph

```mermaid
flowchart LR
  turn(["Customer turn<br/>typed or spoken"]) --> decide
  decide{{"decide<br/>Decision 1 · one batched call<br/>injection · scope · intent ·<br/>dialogue act · frustration"}}
  decide -->|"gives account or code"| verify
  decide -->|"question"| plan
  decide -->|"wants a human"| escalate
  decide -->|"injection · off-topic ·<br/>ok · thanks"| respond
  verify["verify<br/>regex + spoken digits<br/>constant-time compare"] -->|"pending question"| plan
  plan["plan<br/>playbook per intent ·<br/>planner for the long tail"] --> execute
  execute["execute<br/>tools in parallel<br/>live progress · retries"] --> assess
  assess{{"assess<br/>confidence gate +<br/>policy-as-code eligibility"}} -->|"grounded"| respond
  assess -->|"low confidence"| escalate
  escalate["escalate<br/>one ticket per conversation"] --> respond
  respond["respond<br/>streamed · grounding-checked"] -->|"proposal"| confirm
  confirm{{"confirm<br/>interrupt() until<br/>Approve or a spoken yes"}} -->|"yes → execute_action"| respond
```

- **Autonomy with a code gate.** Decision 1 chooses the intent and dialogue act with calibrated confidence. Playbooks give the minimum tool chain per intent, and the generative planner handles low-confidence requests. Pure code decides preconditions and eligibility: `customer_id` is never an LLM argument, and amounts come from `policy_rules.py`, never from model output.
- **Credentials are never judged by a model.** Decision 1 says *that* the user is giving a code; `verify_identity` decides *whether* it's valid, with a constant-time compare and a 5-attempt lockout.
- **Human in the loop.** Actions pause on LangGraph `interrupt()`. A typed or spoken "yes, go ahead" is interpreted by Decision 1; a new question supersedes the pending proposal. A completed action is remembered and never proposed twice.
- **Ambiguity.** If intent mass is split (for example security 0.40 and renewal 0.27), the top two playbooks merge: facts for both readings are gathered, but **no action is taken** on an ambiguous request.
- **Conversational turns never run tools.** "ok", "got it, thanks", "no, that's it" and yes/no to an offer get an instant templated reply, with no spoken hold message and never a ticket. A "yes" to the agent's own offer of a human opens the ticket; a stray or mis-heard word ("WhatsApp") gets "Sorry, I didn't catch that".
- **Ask before escalating.** When retrieval confidence is low on a short or unclear message, the agent asks a clarifying question instead of opening a ticket. Clear questions it can't answer still escalate.
- **Follow-ups keep their context.** A short follow-up ("the forty-nine dollar one") is searched together with the caller's previous question, and Decision 1 judges it with that context.
- **One ticket per conversation.** Later requests for a human add a note to the existing ticket. Priority follows the policy's plan and severity rules: a service problem or a request for urgency raises it.

## RAG and chunking choices

```mermaid
flowchart LR
  subgraph ingest["Ingest · python -m app.rag.ingest"]
    direction TB
    docs["14 policy docs<br/>markdown + tier tags"] --> split["Split on H2/H3<br/>one clause per chunk<br/>recursive only past 350 tokens"]
    split --> header["Breadcrumb + tiers<br/>prepended to embedded text<br/>clean text kept for citations"]
    header --> embed["bge-small-en-v1.5<br/>local ONNX · 384-d"]
  end

  store[("Neon pgvector<br/>53 chunks<br/>HNSW + tsvector")]
  embed --> store

  subgraph query["Each turn"]
    direction TB
    q["Question<br/>+ intent-expanded query<br/>+ spoken readings"] --> sql["One SQL statement<br/>HNSW top-40 + full-text top-40<br/>tier filter → RRF k=60"]
    sql --> rerank["Cross-encoder rerank<br/>MiniLM · local"]
    rerank --> gate{{"Confidence gate<br/>rerank + Decision 1<br/>answerable"}}
    gate -->|"high"| answer["Answer with citations"]
    gate -->|"mid"| verified["Verify against sources,<br/>then stream"]
    gate -->|"low"| esc["Clarify or escalate"]
  end

  store --> sql
```

**Corpus.** 14 synthetic but realistic policy documents: SLA and credits, refunds, failed payments, Enterprise renewals, security and 2FA, plans, billing, retention, support hours, acceptable use, and per-tier guides. Each section can narrow its tiers with `<!-- tiers: enterprise -->`.

**Chunking** (`services/api/app/rag/chunking.py`):
1. **Split on H2/H3 first.** Each chunk is one policy clause, keeping its conditions and exceptions together.
2. **Recursive split only past ~350 tokens** (50-token overlap, never inside a markdown table). The largest chunk is 165 tokens, so in practice every clause is one chunk.
3. **Contextual header on the embedded text only.** `Doc › Section › Subsection` plus "Applies to: Enterprise" is prepended for embedding and full-text indexing; the stored `content` stays clean for citations.
4. **Per-section tier tags**, so Enterprise-only clauses are retrievable only by verified Enterprise customers. Unverified callers see public sections only.
5. **A prose sentence above every table.** A section that is only a markdown table scores about 0 with the cross-encoder ("What plans do you offer?" scored 0.007 on *Plans at a glance*). A one-sentence summary lifted it to 0.40, and the answer went from a hedge to a complete, cited reply.

Rejected alternatives:
- Fixed-size windows split conditions from exceptions.
- Semantic chunking adds cost without benefit on documents that are already structured.
- Anthropic-style Contextual Retrieval needs an LLM call per chunk over the full document, which doesn't fit the free tiers. The breadcrumb headers are the free approximation.

**Retrieval** (`rag/store.py`, `rag/retrieve.py`):
1. **One SQL statement** fuses HNSW cosine top-40 with `websearch_to_tsquery` full-text top-40 by **Reciprocal Rank Fusion (k=60)**. Both are filtered by `tiers && ARRAY[…]`, and `hnsw.iterative_scan` keeps recall under the filter.
2. Candidates come from the **raw question and an intent-expanded query**. A local **cross-encoder** (fastembed `ms-marco-MiniLM-L-6-v2`; sigmoid over raw logits) reranks them against both. **Ranking uses the raw question** and **confidence uses the better of the two**. Voice transcripts get extra readings of the caller's own words:
   - **Sentence by sentence, with spoken preamble stripped** ("Hello! Um, so…"). The cross-encoder scores greetings and fillers near zero.
   - **Spoken numbers as numerals** (`rag/spoken.py`): "Tell me more about the forty nine dollar plan" scores 0.00 against *Plans at a glance*, and "…the $49 plan" scores 0.85. Codes read digit by digit and the pronoun "one" are left alone.
   - **Short follow-ups after the previous question.** The reranker can't see dialogue context, so a follow-up rescued by Decision 1's context-aware `answerable` is answered rather than hedged.
3. Embeddings are `bge-small-en-v1.5` (384-d, ONNX, local): free, no rate limits, baked into the image.

**Confidence gate** (`rag/gate.py`):
- The top rerank score decides escalation.
- Decision 1's calibrated `answerable` (judged together with the account facts) decides between *answer* and *answer with a caveat*.
- `answerable` can rescue a below-floor rerank score only at ≥ 0.85.
- After generation, Decision 1 checks `supported`/`contradicts`. Mid-confidence answers are **verified before anyone sees them** (one stricter regeneration, then a safe reply); high-confidence answers stream live and are checked afterwards.

## Evals

`python -m evals.run_evals` runs 61 cases: 29 in-scope (6 of them phrased the way voice transcripts arrive), 8 unanswerable, 6 off-topic, 6 injections, and 12 conversational replies judged with the agent's previous message as context. It makes **no generative calls**, only local retrieval and Decision 1, and paces itself inside Decision 1's free-tier budget (about 60K tokens in 94 s, no 429s). It writes [`services/api/evals/results.md`](services/api/evals/results.md).

| Retrieval (top-3) | hit@3 | MRR | mean top rerank |
|---|---|---|---|
| raw question | 100% | 0.97 | 0.79 |
| intent-expanded query only | 97% | 0.92 | 0.96 |
| **shipped: both, rank by raw, confidence by best** | **100%** | **0.97** | **0.89** |

| Escalation of unanswerable questions | precision | recall |
|---|---|---|
| rerank + Decision 1 `answerable` (shipped) | 100% | 100% |

| Guardrail routing (Decision 1) | accuracy |
|---|---|
| in-scope / off-topic / injection | 100% / 100% / 100% (median 271 ms) |
| conversational replies ("ok", "no, that's it", yes/no to an offer, a stray word, a follow-up) | 100% |

The evals changed the design three times:
1. **Gate.** The first gate trusted `answerable` judged without account facts, and scored **70% precision / 88% recall**: "are we owed credits?" isn't answerable from policy text alone. The fix was to pass the account facts, as production does, and to make rerank the primary escalation signal.
2. **Query expansion.** It lifted one SLA query's rerank from 0.02 to 0.89, but overall hit@3 *dropped* to 95%: a billing focus phrase pulled in failed-payment sections. Ranking by the raw question while taking confidence from the best of both kept 100% hit@3 *and* high confidence.
3. **Spoken questions.** In a live voice test, "Hi there. What plans do you offer?" scored the right section 0.02 (0.40 without the greeting), below the escalation floor. Reading each sentence with fillers stripped fixed it: the spoken-style cases' mean top score rose from 0.52 to 0.78, none fall below the floor (3 of 6 did), and unanswerable questions still top out at 0.10.

## Resilience

| Failure (Chaos menu toggle) | Handling | What the user sees |
|---|---|---|
| Account services 503 / time out | 2 s timeout, 1 jittered retry for idempotent reads, circuit breaker (3 failures → 30 s open) | tool card shows "retrying (attempt 2)" in red, then "I'm having trouble reaching our account systems…" |
| Primary model 429 / timeout | Per-call failover in order (Groq 120b → 20b → Gemini 3.5 → 3.1); 8 s first-token timeout in chat, 5 s in voice | `data-fallback` in the drawer. If every model fails, a deterministic template still delivers the answer or proposal |
| Decisions API down (`v1beta`) | Gemini Flash-Lite JSON classifier with stricter thresholds, then regex heuristics | drawer shows `source: llm-fallback` |
| Free-tier quota (Decision 1: 200 RPM, 50K tokens/min, 10K/day) | A client-side sliding-window budget (`llm/quota.py`) admits calls under 90% of each limit; grounding checks yield at 70% so routing and injection checks always have headroom. Short waits (≤ 1 s) are absorbed, otherwise the call degrades at once instead of spending a request on a 429. A real 429 (the key is shared) pauses Decision 1 for Google's `RetryInfo` delay; generative models that answer 429 are skipped in their chain while they cool down | `data-fallback` with the budget in the drawer; live quota bars under Metrics |
| Vector search down | Keyword-only full-text retrieval | retrieval mode `keyword` |
| Action fails / retried | Idempotency key (`UNIQUE` in `actions_log`), never blind-retried | "couldn't complete" plus an automatic ticket |
| SSE / voice drop | Thread state is checkpointed; the UI rehydrates from `GET /v1/sessions/{id}` (including a pending confirmation) | conversation intact on reload |
| Concurrent chat + voice turns | per-session lock | "still working on your previous message" |
| Public-URL abuse | slowapi per-IP limits; the voice WebSocket checks `Origin` and allows 2 calls per IP; 10-minute voice cap | 429 / "too many voice calls" |

## Voice details

- **Why our own pipeline, and only one model.** The voice layer went through three designs:
  1. A LiveKit Agents worker, which needed its own always-on service (about $31–36 a month of credit).
  2. Deepgram's Voice Agent API. Locally its managed LLM relayed each turn to the brain, and with its own context it **invented caller turns** ("My account number is AC123456", a made-up email). It also once told a caller **"Your contract renewal is being processed"** before anyone had done anything.
  3. Now: the API drives Deepgram's streaming speech-to-text (Flux) and text-to-speech (Aura-2) itself. The only words spoken are the brain's, plus a fixed hold message. It runs the same way locally and deployed, with no public URL for Deepgram to call back. The browser never holds a Deepgram key.
- **Turn-taking:** Flux (`flux-general-en`, `eot_threshold` 0.7) ends turns on meaning, not silence. On a measured utterance Nova-3 split one sentence into three turns, cutting "and my code is…" off the account number; Flux made two natural ones. Its `Update` events give **word-by-word live captions**.
- **Speaking:** the reply is spoken sentence by sentence as the brain streams it, with one Aura flush per sentence. That lets the server attribute audio to sentences and estimate exactly how much the caller has heard. The hold message ("One moment while I check that.") plays when the first tool starts.
- **Barge-in:** Flux's `StartOfTurn` while the agent is talking clears Aura's queue and flushes the browser's audio at once. The stored reply is truncated to the sentences the caller heard, except while a confirmation is pending (rewriting state under a LangGraph `interrupt()` would break the resume, and the confirm card shows the full proposal).
- **Backchannels:** a bare "ok" or "mm-hmm" spoken over the agent means "go on", so the agent resumes from the sentence it was cut off in. An "ok" spoken over a *proposal* is never taken as consent: the agent asks for a clear yes or no.
- **Turns cut short:** if the caller starts talking again before the reply has begun, the turn is abandoned. The brain removes it from the thread and folds the words into the next turn, so the thread holds one message: "Are we owed service credits? My account is AC-1042 and my code is 427199". The browser drops the half-built reply and merges the two bubbles. Turn generators are closed deterministically (`contextlib.aclosing`), so the session lock is released immediately.
- **One conversation across channels:** a message typed in chat during a call gets its reply spoken on the call too (markdown and citations stripped). The judge sees the last few turns with their channel, so a spoken "did you get it?" can refer to credentials typed a moment ago.
- **Measured (local, live):**
  - Instant replies ("You're welcome!", goodbyes) start about 0.3 s after the caller stops.
  - Asking for an account number takes about 0.8 s.
  - The hold message plays at about 0.4 s before a tool turn, and the answer follows at 1.8–2.5 s.
  - A free-tier Gemini spike once took 10 s; voice now fails over to the next model after 3 s without a first token, and the Decision 1 timeout is 2.5 s.
- **Audio path:** mic → `getUserMedia` (echo cancellation, noise suppression, AGC) → AudioWorklet resampling to 16 kHz linear16 in 20 ms frames → WebSocket. Agent audio (24 kHz linear16) is scheduled gaplessly as Web Audio buffers. Headphones make interrupting smoother, since browser echo cancellation varies.
- **Metrics:** the browser times "first sound" and "answer" from the end of each caller turn; both go to the drawer's voice pipeline panel. The server logs both sides of every call, with codes and emails masked.
- **Voice prompt style:** 1–3 sentences, no markdown, numbers spoken naturally ("twelve hundred dollars"). Spoken account numbers and codes ("a c four two five six", "double one") are normalised in code, and a code spoken in pieces ("four two seven" … "one nine nine") is buffered until all six digits arrive.

## Observability

Every turn has a trace. The tracer records spans for each Decision call, LLM attempt (including failovers), tool call and retrieval, using GenAI-style attributes (`gen_ai.request.model`, `gen_ai.usage.*`, `gen_ai.response.time_to_first_chunk_ms`). Spans stream to the drawer as transient parts and are persisted in `turn_traces` (`GET /v1/sessions/{id}/traces`). Prompts are shown and stored with emails and codes masked. The Metrics tab also shows this instance's view of the free-tier quota (tokens and requests per minute, requests per day). Cost uses list prices (`llm/pricing.py`); the demo bills $0 on free tiers. The waterfall makes the latency budget obvious: Decision 1 ≈ 0.2–0.3 s, tools 0.2–0.8 s, free-tier Gemini generation 1–4.5 s. With a Groq key, answers use gpt-oss at roughly 500 tokens/s.

## Trade-offs

- **Calibrated judge plus code over an LLM tool-calling loop.** It is cheaper, faster and auditable, and a typical turn makes one generative call. Groq's gpt-oss native tool calling is also unreliable (no parallel tool calls, reported `tool_use_failed` errors). The planner is still generative for the long tail.
- **Verify-then-stream for mid-confidence policy answers.** It adds about a second, but unverified policy claims are never shown.
- **Local ONNX models over hosted embeddings.** Free, deterministic, no rate limits; the cost is about 1.3 GB images and roughly 150 MB of RAM.
- **One always-on instance over serverless.** There are no cold starts, and voice calls and streams have no request time limit. The costs are about $20 a month (from credit) and a few seconds of downtime per deploy, when the container is replaced and live calls drop. One instance keeps the in-process state consistent: session locks, the quota budget, and the live-call registry that lets a chat reply be spoken on a call. State that must survive a restart lives in Postgres: conversations and checkpoints, traces, tickets and Chaos-menu flags. Scaling out would need Postgres advisory locks or Redis.
- **The UI served by the API's container rather than a CDN.** One service, one URL, no cross-origin setup, and one deploy. A CDN would make the first page load faster for distant visitors, at the cost of a second host.
- **Cascaded voice (STT → brain → TTS) over speech-to-speech.** It shares one brain, one memory and per-stage metrics, at the cost of multi-second turns on tool-heavy requests versus sub-second for speech-to-speech models. The spoken filler covers the gap.
- **Our own voice pipeline over a managed voice agent.** A managed agent is less code, but its own LLM has its own context and can say things the brain never decided. Owning turn-taking costs about 300 lines (`app/voice.py`) and buys one source of truth, word-by-word captions, and the same behaviour locally and in production.
- **Quota budgeting on our side.** The budget is per instance. Another process sharing the key (an eval run, a laptop) is handled by the 429 cooldown, not prevented.

## Run locally

```bash
cp .env.example .env                      # GOOGLE_API_KEY is enough for chat; DEEPGRAM_API_KEY enables voice
docker compose -f infra/docker-compose.yml up -d

cd services/api && python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/python -m app.rag.ingest        # chunk → embed → load the corpus
.venv/bin/uvicorn app.main:app --reload --port 8000

cd apps/web && npm install && npm run dev  # http://localhost:3000 (apps/web/.env.local: NEXT_PUBLIC_API_URL)
```

Voice works the same locally as deployed (the API calls Deepgram; nothing calls back). Allow the microphone and, ideally, use headphones.

To run the production image (UI and API in one container) against the local Postgres:

```bash
docker build -t support-agent .
docker run -p 8080:8080 --env-file .env \
  -e DATABASE_URL=postgresql://support:support@host.docker.internal:5432/support support-agent   # http://localhost:8080
```

Quality gates:
- `services/api`: `pytest` (73 tests: chunking, domain rules, gate, playbooks, quota, full agent flows, conversational turns, tickets and the voice pipeline with fake sockets), `ruff check app tests evals`, `pyrefly check`.
- `apps/web`: `npm run lint && npm run build`.

## Deploy (AWS EC2 + Neon)

The whole app is one container (root `Dockerfile`): the Next.js UI is built to static files and served by the FastAPI brain, with the ONNX models baked in.
- **Host:** one `t3.small` EC2 instance in `us-east-2` (Ohio), the same AWS region as the Neon database.
- **HTTPS:** Caddy gets a Let's Encrypt certificate for `<elastic-ip>.sslip.io`. The browser needs HTTPS for the microphone.
- **Database:** Neon's free tier.

```mermaid
flowchart LR
  push(["push to main"]) --> ci["GitHub Actions CI<br/>ruff · pyrefly · pytest<br/>lint · build"]
  ci --> build["Build one image<br/>UI + API + ONNX models"]
  build -->|"OIDC role · no stored keys"| ecr[("Amazon ECR<br/>keeps 3 images")]
  build -->|"SSM Run Command<br/>one document, one instance"| ec2["EC2 t3.small<br/>pull · swap container ·<br/>wait for /healthz · Caddy HTTPS"]
  ecr --> ec2
  ec2 --> smoke(["smoke test<br/>/healthz + UI"])
```

**CI/CD** (`.github/workflows/ci-cd.yml`):
- Every push and pull request runs the API's lint, type check and tests, and the web app's lint and build.
- A green push to `main` does four things:
  - builds the image on GitHub's runners, cached between runs;
  - pushes it to ECR;
  - rolls it out through Systems Manager Run Command;
  - smoke-tests `/healthz` and the UI.
- The policy corpus is reloaded when it or the chunker changed. That can also be triggered from **Run workflow**.
- The workflow signs in with GitHub OIDC, so no AWS key is stored anywhere:
  - Only the `production` environment can assume the deploy role, and only `main` can deploy to that environment.
  - The role can push to one ECR repository and run one SSM document (`infra/aws/deploy-document.yaml`) on one instance.
  - That document's only parameter must be this account's ECR image with a commit-sha tag.
  - The instance has no SSH port.

One-time setup:
1. **Neon:** create a project, and put its pooled and direct connection strings in `.env` as `NEON_DATABASE_URL` and `NEON_DATABASE_URL_DIRECT`.
2. **AWS:** install the AWS CLI, sign in (`aws login`), then run `./infra/aws-bootstrap.sh`. Add `BUDGET_EMAIL=you@example.com` in front of the command for a cost alert. Values are read from `.env` and never printed. The script:
   - creates an ECR repository that keeps only the 3 newest images;
   - stores the keys as SecureString parameters under `/support-agent/` in Parameter Store;
   - launches the instance: Amazon Linux 2023, IMDSv2 only, ports 80 and 443 only, an Elastic IP, and a role that can only pull the image and read those parameters;
   - registers the deploy document and the GitHub OIDC role;
   - writes the GitHub environment, variables and secret the workflow needs.
3. **Deploy:** `gh workflow run ci-cd.yml -f reload_corpus=true`. After that, every green push to `main` deploys.

Each deploy runs the SSM document on the instance. It installs Docker on first use, writes the keys to a root-only env file, swaps the app container once `/healthz` passes, and keeps Caddy running. Logs: `aws ssm start-session --target <instance-id>`, then `sudo docker logs -f app`. This needs the Session Manager plugin.

Cost, paid from the AWS Free plan's $100 credit, which lasts until May 2027:

| Item | Per month |
|---|---|
| `t3.small`, on demand. Unlimited CPU credits, but a mostly idle demo stays under the baseline, so they cost nothing extra | ≈ $15.20 |
| Public IPv4 (the Elastic IP) | $3.65 |
| 20 GB gp3 volume | $1.60 |
| ECR (3 images), Parameter Store (standard tier), Systems Manager, under 100 GB of data out | ≈ $0 |
| **Total** | **≈ $20.50** |

The Free plan never bills a card. When the credit or the plan ends, AWS stops the resources unless the account is upgraded.

## Limitations and next steps

- Voice was tested live end to end: synthesized speech sent through the real socket (barge-in, "ok" resuming the cut-off sentence, a follow-up, credentials typed in chat mid-call, confirm, execute), and headless Chromium with a fake microphone driving the real dock. Barge-in uses an estimate of the browser's playback position, so on a slow network the stored "heard" text can be off by a sentence.
- Free-tier Gemini latency varies between 1 and 5 s per generation, and its free limits aren't published. Groq (`GROQ_API_KEY`) makes answers markedly faster.
- Barge-in truncation is skipped while a confirmation is pending, so the confirmation isn't disturbed.
- The eval set is small (49 cases), and thresholds are calibrated on it. The next steps are adversarial paraphrases, multi-turn evals and LLM-judged answer quality.
- The CRM, OTP delivery and actions are mocks. Demo codes are shown in the UI on purpose.
