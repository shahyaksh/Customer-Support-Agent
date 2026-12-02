# Acme Cloud Support Agent

A customer-support AI agent with **streaming chat** and **live voice** that share one brain and one memory. It verifies the customer, checks their account, answers from the policies for their plan, acts only after an explicit yes, and hands off to a human when it can't answer.

**Live demo:** https://18-118-203-51.sslip.io · 

**Try it:**
1. Click *"We had an outage last week. Are we owed service credits?"*.
2. When asked to verify, open **Demo accounts** and use Carol's details.
3. Start voice and keep talking: the call continues the same conversation.

## What it does

- **Chat:** tokens, step status and tool cards stream live, with citations. A Confirm card appears before any action, and an Escalation card shows the handoff ticket.
- **Voice:** live speech in both directions over Deepgram, driven by the API. You can interrupt the agent at any time, and it shows live captions and plays a hold message while tools run.
- **One memory:** chat and voice share one thread per session. Verify in chat, then carry on by voice without being asked again.
- **Tools:** the agent calls them in sequence: verify identity → subscription → contract → incidents → policy search → action (credit, refund, callback, 2FA reset, payment link). It can also open a handoff ticket.
- **RAG with escalation:** hybrid search, a local reranker and a confidence gate. When confidence is low, the agent asks or escalates instead of guessing.
- **Observability drawer:** for each turn, the trace, the exact prompt (masked), model decisions against thresholds, retrieval scores, tokens, cost and voice latency.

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

- **One brain, two channels.** Chat (SSE) and voice (WebSocket) run the same LangGraph agent, keyed by session id in Postgres. Voice only adds input and output.
- **The brain is the only model that speaks.** The API drives Deepgram Flux (speech-to-text; it ends a turn on meaning, not on silence) and Aura-2 (text-to-speech) itself. If the caller interrupts, speech stops at once and the thread keeps only what the caller heard.
- **One wire format.** Both channels carry the same AI SDK v7 UI-message parts, so they render identically.

**Stack:** Next.js 15 · FastAPI · LangGraph · Neon Postgres + pgvector · Gemini Decision 1 and 3.5 Flash-Lite (Groq gpt-oss optional) · Deepgram · fastembed (local ONNX) · AWS EC2.

## The agent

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

- **A calibrated judge, then code.** One Gemini Decision 1 call per turn returns probabilities for injection, scope, intent and dialogue act. Code routes on those thresholds. Playbooks choose the tools for each intent, and a generative planner handles the rest.
- **Code has the final say.** Eligibility and amounts come from policy rules in code. The customer id is never passed to a model. Codes are checked with a constant-time compare and lock out after 5 tries.
- **Human in the loop.** Actions pause on LangGraph `interrupt()` until Approve or a spoken yes, and each action is idempotent.
- **Small talk stays small.** "ok", "thanks" and "that's it" get an instant reply, with no tools and no ticket.

## RAG and chunking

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

**Chunking:** 14 policy documents become 53 chunks.
- **One clause per chunk:** split on H2/H3 headings, so each chunk is one clause with its conditions and exceptions. A recursive split applies only past 350 tokens and never inside a table.
- **Context in the embedding only:** a breadcrumb (`Doc › Section`) and the plans the section applies to are prepended to the embedded text. Citations show the clean text.
- **Plan tags per section:** Enterprise-only clauses can be retrieved only for a verified Enterprise customer.
- **A summary sentence above every table:** a section that was only a table scored 0.007 with the reranker; one summary sentence lifted it to 0.40.
- **Rejected alternatives:**
  - Fixed-size windows split conditions from their exceptions.
  - Semantic chunking adds nothing on documents that are already structured.
  - Contextual retrieval needs an LLM call per chunk; the breadcrumb is the free approximation.

**Retrieval and confidence:**
- One SQL statement fuses vector (HNSW) and full-text results with RRF, then a local cross-encoder reranks them.
- The rerank score decides whether to escalate. Decision 1's `answerable` score decides between answering and answering with a caveat.
- Every answer is checked against its sources after it is generated.
- Spoken questions get extra readings, with fillers stripped and numbers converted ("forty-nine" → "49").

**Evals** (61 cases, [`services/api/evals`](services/api/evals/results.md)):
- Retrieval: hit@3 100%, MRR 0.97.
- Escalation of unanswerable questions: 100% precision and recall.
- Routing of injection and off-topic messages: 100%.

## Resilience

Each failure can be triggered live from the **Chaos** menu.

| Failure | What happens |
|---|---|
| Account services slow or down | 2 s timeout, one retry, circuit breaker, then a graceful reply |
| Model rate-limited (429) or timed out | Fails over to the next model. Templates are the last resort |
| Free-tier quota | A client-side budget keeps calls under 90% of each limit |
| Vector search down | Keyword-only search |
| Action fails | Idempotency key, never retried blindly, ticket opened automatically |

## Trade-offs

- **Judge plus code over an LLM tool-calling loop:** cheaper, faster and auditable. The generative planner still covers the long tail.
- **Own voice pipeline over a managed voice agent:** Deepgram's Voice Agent ran its own LLM, which invented caller turns. Owning turn-taking costs about 300 lines and keeps one source of truth.
- **Cascaded voice (speech-to-text, brain, text-to-speech) over speech-to-speech:** one brain and one memory, at the cost of 2–3 s on tool-heavy turns. The hold message covers the wait.
- **Verify-then-stream for mid-confidence answers:** about a second slower, but unverified policy claims are never shown.
- **Local ONNX embeddings and reranker:** free, with no rate limits, at the cost of a larger image.
- **One always-on instance:** no cold starts and no time limit on streams. Scaling out would need Redis for the in-process state (session locks, quota budget).

## Run locally

```bash
cp .env.example .env                      # GOOGLE_API_KEY is enough for chat; DEEPGRAM_API_KEY enables voice
docker compose -f infra/docker-compose.yml up -d

cd services/api && python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/python -m app.rag.ingest        # chunk → embed → load the corpus
.venv/bin/uvicorn app.main:app --reload --port 8000

cd ../../apps/web && npm install && npm run dev   # http://localhost:3000
```

**Checks:**
- `services/api`: `pytest` (73 tests), `ruff check app tests evals`, `pyrefly check`.
- `apps/web`: `npm run lint && npm run build`.

## Deploy

```mermaid
flowchart LR
  push(["push to main"]) --> ci["GitHub Actions CI<br/>ruff · pyrefly · pytest<br/>lint · build"]
  ci --> build["Build one image<br/>UI + API + ONNX models"]
  build -->|"OIDC role · no stored keys"| ecr[("Amazon ECR<br/>keeps 3 images")]
  build -->|"SSM Run Command<br/>one document, one instance"| ec2["EC2 t3.small<br/>pull · swap container ·<br/>wait for /healthz · Caddy HTTPS"]
  ecr --> ec2
  ec2 --> smoke(["smoke test<br/>/healthz + UI"])
```

- **Hosting:** one container (UI, API and models) on a `t3.small` in us-east-2, the same region as the Neon database. Caddy serves HTTPS on `<ip>.sslip.io`.
- **CI/CD:** GitHub Actions signs in to AWS with OIDC, so no AWS key is stored. Every green push to `main` deploys.
- **One-time setup:** run `./infra/aws-bootstrap.sh`, then `gh workflow run ci-cd.yml -f reload_corpus=true`.

## What's next

This is a working end-to-end slice. With more time I would:

- **Connect real systems:** replace the mock CRM and simulated actions with real billing and CRM APIs, and send handoff tickets to a real helpdesk.
- **Scale out:** move session locks and the quota budget to Redis, then run more than one instance.
- **Run the evals in CI:** run the 61 cases on every push, and add new cases from real conversations.
- **Support more languages:** speech-to-text and text-to-speech are English-only today.

