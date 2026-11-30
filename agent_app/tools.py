"""Stage 2: wrap the retriever as a tool the agent may choose to call.

This is the line that makes RAG *agentic*: the retriever becomes a tool, and the model
decides whether to use it. Here the output format matters, because
`service.answer_question` has to recover `Source` objects from it later.
"""

import os

from langchain_core.retrievers import BaseRetriever
from langchain_core.tools import BaseTool, tool

# The per-source line format the tool must emit, and the service must parse. Keep them in
# sync — this one constant is the contract between the tool and the API response.
SOURCE_LINE = "[source chunk_id={chunk_id} score={score:.3f}]"

# The name for the search tool. `answer_question` keys `used_retrieval` and `sources`
# off this exact name, so the inner @tool function in make_search_tool() is given this name.
WELLNESS_SEARCH_TOOL_NAME = "search_wellness_knowledge"

# Step 4: a score cutoff. If even the BEST chunk scores below this, the guide doesn't cover the
# question and the tool returns a "no match" message instead of chunks. The value comes from
# measured scores (results_scores_only*.md): real matches' best chunk scored 0.457-0.704, the
# decline questions' best chunk 0.233-0.399. 0.43 sits in that gap.
# We check only the best score on purpose: in question #7 the useful chunk scored 0.401, so
# dropping every chunk under the cutoff would throw it away.
SCORE_CUTOFF = 0.43

# How a "no match" result starts. graph.route_after_tools looks for this exact prefix to send
# the run to the fixed decline node, so keep the two in sync (like SOURCE_LINE and the service).
NO_MATCH_PREFIX = "NO_MATCH:"


def build_web_search_tool() -> BaseTool | None:
    """A second source: live web search via Tavily.

    Returns a Tavily search tool when `TAVILY_API_KEY` is set, else `None` (the app then runs
    on the local guide alone). `service.build_agent` adds it to the agent's tool list
    automatically, so the agent gains a second place to look the moment you add a key — no
    graph change needed, because `build_agent_graph` takes a *list* of tools.

    This is the two-source setup from Session 4, Task 5: the guide is a fixed snapshot, the web
    is current. Having both is what makes the Step 4 routing augmentation real — "try the guide
    first, hit the web on a miss," "cap web calls to one per question," "never let a medical
    claim come from an unvetted web result." Those are decisions you own in the graph.

    Note: a Tavily result does NOT match `SOURCE_LINE`, so `answer_question` won't turn it into a
    `Source` — web answers show up in the `trace`, while `sources` stay grounded in the guide.
    """
    if not os.environ.get("TAVILY_API_KEY"):
        return None
    from langchain_tavily import TavilySearch

    return TavilySearch(max_results=3)


def make_search_tool(retriever: BaseRetriever) -> BaseTool:
    """Build the `search_wellness_knowledge` tool, closed over a ready retriever.

    Args:
        retriever: from index.build_retriever().

    Returns:
        A LangChain tool the model can call. Its docstring is the model's only instruction
        for *when* to call it, so write it like one.

    What the tool must do when invoked with a `query`:
      1. `retriever.invoke(query)` -> a list of Documents.
      2. For each, format one block as:
             SOURCE_LINE.format(chunk_id=<from metadata>, score=<similarity>)
             <the chunk text>
         Use the `chunk_id` you stamped into metadata in index.py. (A plain retriever does
         not return scores; if you want a real score, retrieve with
         `vector_store.similarity_search_with_score` instead — a reasonable Step 4 upgrade.
         Until then, a placeholder like 0.0 is honest.)
      3. Join the blocks and return the string. Return a clear "nothing found" string if empty.

    Why the rigid format? The agent only ever returns text. The API needs structured
    `sources`. That format is the seam the service pulls them back out of — see
    `service.answer_question`.

    The decorator turns a function into a tool; closing over `retriever` is what lets the tool reach your index.
    """

    @tool
    def search_wellness_knowledge(query: str) -> str:
        """Search the health & wellness guide for information about exercise, fitness,
        nutrition, sleep, stress, mental health, and healthy daily routines.

        Call this for ANY question about those topics, before answering. Do NOT call it for
        math, greetings, coding, or other topics unrelated to health and wellness.

        Args:
            query: a short search phrase describing what to look up, e.g. "tips for better sleep".
        """
        # Step 4 (part 1): real similarity scores. `retriever.invoke(query)` returns only the
        # Documents and throws the scores away. The retriever keeps a link to the vector store
        # it came from (`.vectorstore`) and the k it was built with (`.search_kwargs["k"]`), so
        # we ask the store directly for (Document, score) pairs. Same search, same top-k chunks
        # in the same order, but now with the numbers. For cosine distance in Qdrant the score
        # is the cosine similarity: higher means a closer match.
        k = retriever.search_kwargs.get("k", 3)
        results = retriever.vectorstore.similarity_search_with_score(query, k=k)
        # Results come back best-first, so results[0] holds the highest score.
        best_score = results[0][1] if results else 0.0
        if best_score < SCORE_CUTOFF:
            return (
                f"{NO_MATCH_PREFIX} No relevant information found in the wellness knowledge base "
                f"(best match score {best_score:.3f}, cutoff {SCORE_CUTOFF:.2f})."
            )

        blocks = []
        for doc, score in results:
            # The header line is the contract that service.answer_question parses later.
            header = SOURCE_LINE.format(
                chunk_id=doc.metadata.get("chunk_id", -1),
                score=score,
            )
            blocks.append(f"{header}\n{doc.page_content}")
        return "\n\n".join(blocks)

    return search_wellness_knowledge
