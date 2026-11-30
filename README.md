# agentic-rag-api

An agentic-RAG search service. A LangGraph agent, built by hand, answers questions about a health & wellness guide. **It decides for itself whether to search the guide**, declines questions the guide doesn't cover, and returns one typed JSON object with the answer, its sources and every step it took.

This is AI Makerspace Technical Challenge 2. It follows [rag-from-scratch](https://github.com/learnandapply100/rag-from-scratch) (Challenge 1), where retrieval ran before every answer from the terminal. Here retrieval is a tool the agent *chooses* to call, and the whole loop sits behind a FastAPI endpoint.

> ⚠️ A learning project, not a production service: Qdrant runs embedded on disk, single process, with no auth, rate limiting or deployment.

## What it does

`POST /ask` takes a question and returns an `AskResponse`:

```json
{
  "answer": "Keep your bedroom cool, around 65–68 °F (18–20 °C)...",
  "used_retrieval": true,
  "sources": [
    { "chunk_id": 19, "score": 0.505, "preview": "Create a sleep-friendly environment..." }
  ],
  "trace": [
    { "node": "agent", "detail": "called search_wellness_knowledge({'query': '...'})" },
    { "node": "tools", "detail": "search_wellness_knowledge returned 3 chunk(s): [19, 18, 17]" },
    { "node": "agent", "detail": "answered: Keep your bedroom cool..." }
  ]
}
```

- **Wellness question** → the agent searches the guide and answers from it. `sources` lists the chunks it really got back.
- **Off-topic question** ("What is 125 * 8?") → it answers directly, without searching the guide.
- **Wellness question the guide doesn't cover** ("What dose of ibuprofen...?") → the graph declines with a fixed answer instead of letting the model guess.

The frontend at `/` is a chat with an inspector panel showing each answer's sources (with similarity scores against the cutoff) and its step-by-step trace.

## How it works

```mermaid
flowchart LR
  START((START)) --> agent[agent: call the model]
  agent -->|tool call| tools[tools: search the guide]
  agent -->|final answer| END((END))
  tools -->|found a match| agent
  tools -->|every search below 0.43| decline[decline: fixed refusal]
  decline --> END
```

The full diagram, with the HTTP boundary, data types on each arrow and the paid OpenAI calls marked, is in [diagram.md](diagram.md).

The code is four stages, one file each:

| File | Stage |
|---|---|
| `agent_app/index.py` | Load the guide, split it into 500-character chunks, embed them into Qdrant **once** (later boots reuse the on-disk index) |
| `agent_app/tools.py` | Wrap the search as a tool. Returns `[source chunk_id=… score=…]` blocks, or `NO_MATCH:` when the best score is below the cutoff |
| `agent_app/graph.py` | The agent loop as a LangGraph `StateGraph`: `agent`, `tools`, `decline` nodes and the routers between them |
| `agent_app/service.py` | Turn the agent's list of messages into one validated `AskResponse` (pure data-shaping, no model calls) |

`schemas.py` holds the Pydantic request/response models and `api.py` the FastAPI app. Both came with the challenge skeleton.

## Run it

You need [uv](https://docs.astral.sh/uv/) and an OpenAI API key.

```bash
uv sync
cp .env.example .env      # then set OPENAI_API_KEY=sk-...
uv run python -m agent_app
```

Then open:
- http://127.0.0.1:8000 for the frontend
- http://127.0.0.1:8000/docs for the interactive API docs
- http://127.0.0.1:8000/health, which should show `"agent_ready": true`

The first start embeds the guide into `qdrant_storage/`. Later starts load it from disk. Delete that folder if you change the corpus, the chunking or the embedding model.

**Optional:** set `TAVILY_API_KEY` in `.env` to give the agent a second tool, web search.

## Evaluation

12 test questions of five kinds: should retrieve, needs two chunks, should decline, should not retrieve, and citation integrity (checked on every answer). With the server running:

```bash
uv run python run_questions.py --out results_after.md
```

| Run | Score | Declines (#8–10) |
|---|---|---|
| [Before](results_before.md): placeholder scores of 0 | 8/12 | 0/3, all answered from model memory |
| [Real scores only, run 1](results_scores_only.md) | 11/12 | 3/3 |
| [Real scores only, run 2](results_scores_only2.md) | 9/12 | 2/3, so run 1 was partly luck |
| **[After](results_after.md): score cutoff + decline route** | **11/12** | **3/3** |

**The change:** the search tool returns real similarity scores, and when even the best chunk scores below 0.43, a graph edge sends the run to a fixed `decline` node. The decision moved out of the prompt (which the model sometimes ignored) and into the code. The reasoning and trade-offs are in [DECISIONS.md](DECISIONS.md).

## Known limitations

- **#7 still fails**, which is a retrieval problem. "How long before bed should I stop using screens?" has two answers in the guide (1–2 hours and 1 hour), and k=3 only reaches one of them.
- **The cutoff margin is thin.** The weakest real question scored 0.460, only 0.030 above the cutoff.
- **`AskRequest.k` is accepted but not used.** The retriever is built once at startup with k=3.
- Declines are a fixed sentence, so they lose any partly relevant tips from the guide the model used to add.

## Stack

LangGraph · LangChain · Qdrant (embedded) · OpenAI (`gpt-5.4-mini`, `text-embedding-3-small`) · FastAPI · Pydantic · uv
