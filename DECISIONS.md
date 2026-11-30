# Decisions

One row, one decision. Week 1 was retrieval; this week is the agent and its boundary. By
Week 5 this file explains the decisions you made across the whole bootcamp.

## Agentic search, week 2

**What I changed**

> The search tool now returns real similarity scores (`similarity_search_with_score`) and answers
> `NO_MATCH:` when even the best chunk scores below 0.43. A new `route_after_tools` edge sends a
> no-match to a fixed `decline` node, so the model does not write that answer.

**Why**

> It targets the three decline questions (#8 ibuprofen, #9 melatonin, #10 keto + diabetes).
> Before, all three searched, got irrelevant chunks, and answered from model memory while still
> citing those chunks: **0/3 declines, 8/12 overall** (`results_before.md`).
> Real scores alone were not enough. With the same prompt, one run declined 3/3 but the next run
> answered #10 from memory with identical tool output (`results_scores_only2.md`, 2/3). The
> decision had to move out of the model and into the graph.
> After the change: **3/3 declines, 11/12 overall** (`results_after.md`), with no pass/fail
> regressions. The one failure left, #7, is retrieval (k=3 misses the Sleep Checklist chunk),
> which this change does not target.
> The cost: a decline is now a fixed sentence, so it loses grounded extras the model used to add
> (for example the natural headache remedies from chunk 32 on #8).

**What would change my mind**

> The margin is thin. The lowest real question scored 0.460 (#1), only 0.030 above the cutoff,
> and the highest decline scored 0.396 (#10). If a genuine in-guide question gets declined, or an
> out-of-guide question passes the cutoff, a single fixed number is the wrong tool: I would
> replace it with a reranker or a model-graded relevance check. I would also re-measure the
> cutoff before trusting it after any change to the corpus, chunking, or embedding model, since
> all three move the scores.

---

## Structured I/O: dataclass vs. Pydantic

**The call:** the API contract in `schemas.py` is Pydantic, not a `@dataclass` like Week 1's `Hit`.

> Pydantic checks the request at the HTTP boundary: an empty question or `k=999` gets a 422
> before the agent runs or any OpenAI call is paid for. It also turns `AskResponse` into JSON and
> documents every field at `/docs`, with no extra code; a dataclass does none of that. A plain
> dataclass would still be fine for data that never leaves the process, such as Week 1's CLI
> `Hit`. LangGraph's `AgentState` is a `TypedDict` for the same reason: it stays inside the
> process.
