"""Stage 4: run the agent and shape its messages into the AskResponse contract.

`answer_question`: an agent emits a sprawling list of messages; an API promises one clean, validated object. Thay gap is closed here.
"""

import re
from pathlib import Path

from langchain_core.messages import HumanMessage
from langchain_core.runnables import Runnable

from .graph import build_agent_graph
from .index import build_retriever
from .schemas import AskRequest, AskResponse, Source, TraceStep
from .tools import WELLNESS_SEARCH_TOOL_NAME, build_web_search_tool, make_search_tool

# A regular expression that matches the header line tools.SOURCE_LINE produces, e.g.
#     [source chunk_id=12 score=0.000]
# The two (...) groups capture the chunk id and the score so we can read them back.
# If you change SOURCE_LINE in tools.py, change this pattern too.
SOURCE_HEADER_RE = re.compile(r"\[source chunk_id=(-?\d+) score=(-?\d+(?:\.\d+)?)\]")

PREVIEW_CHARS = 160  # Source.preview length
TRACE_CHARS = 300  # keep long tool results readable in the trace


def _text_of(message) -> str:
    """A message's text. `.content` is usually a str, but can be a list of content blocks."""
    content = getattr(message, "content", "")
    if isinstance(content, str):
        return content
    parts = []
    for block in content:
        if isinstance(block, str):
            parts.append(block)
        elif isinstance(block, dict) and block.get("type") == "text":
            parts.append(block.get("text", ""))
    return "".join(parts)


def _shorten(text: str, limit: int) -> str:
    """Collapse whitespace and cut to `limit` characters, adding "..." if cut."""
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit].rstrip() + "..."


def parse_sources(tool_output: str) -> list[Source]:
    """Turn the search tool's text output back into Source objects.

    The tool output looks like:
        [source chunk_id=3 score=0.000]
        <chunk text>

        [source chunk_id=8 score=0.000]
        <chunk text>
    Each header starts a block; the block's text runs until the next header (or the end).
    Text with no header (a "nothing found" message, a web result) gives an empty list.
    """
    headers = list(SOURCE_HEADER_RE.finditer(tool_output))
    sources = []
    for i, header in enumerate(headers):
        start = header.end()
        end = headers[i + 1].start() if i + 1 < len(headers) else len(tool_output)
        chunk_text = tool_output[start:end].strip()
        sources.append(
            Source(
                chunk_id=int(header.group(1)),
                score=float(header.group(2)),
                preview=_shorten(chunk_text, PREVIEW_CHARS),
            )
        )
    return sources


def build_agent(corpus_path: Path, k: int = 3) -> Runnable:
    """Compose the three stubs into one ready agent. Called ONCE at startup by api.py.

    This is the plumbing that shows how your pieces fit: an index -> a tool over it ->
    a graph that can call the tools. It will raise NotImplementedError until the three
    stubs it calls are filled in.

    The agent gets a second source for free: `build_web_search_tool()` 
    returns a Tavily tool when `TAVILY_API_KEY` is set, and `None` otherwise. We append it to
    the tool list, so the agent can reach the live web the moment you add a key — and the graph
    needs no change, because `build_agent_graph` takes the whole list.
    """
    retriever = build_retriever(corpus_path, k=k)
    search_tool = make_search_tool(retriever)
    tools = [search_tool]
    web_search = build_web_search_tool()  # None unless TAVILY_API_KEY is set
    if web_search is not None:
        tools.append(web_search)
    return build_agent_graph(tools)


def answer_question(request: AskRequest, agent: Runnable) -> AskResponse:
    """Run the agent for one question and build the AskResponse.

    Args:
        request: the validated AskRequest (question + k).
        agent: the compiled graph from build_agent().

    Returns:
        An AskResponse: the final answer, whether retrieval was used, the cited sources,
        and the trace.

    Walk the message list the agent returns and pull four things out of it:

      result = agent.invoke({"messages": [HumanMessage(content=request.question)]})
      messages = result["messages"]

      1. answer         -> the last message's `.content`.
      2. trace          -> one TraceStep per interesting message: an AI message with
                           `.tool_calls` is a "agent" step whose detail names the tool and
                           args; a ToolMessage is a "tools" step whose detail is its result.
      3. used_retrieval -> True if the wellness search tool appears anywhere in the trace.
                           Match it by name: `tools.WELLNESS_SEARCH_TOOL_NAME`.
      4. sources        -> parse the ToolMessages. Each block the tool emitted starts with
                           `[source chunk_id=<n> score=<x>]` (see tools.SOURCE_LINE), followed
                           by the chunk text. Turn each block into a Source(chunk_id, score,
                           preview=<first ~160 chars>). This is exactly the structured-output
                           seam from the notebook: messy text in, typed objects out.

    If web search is enabled (a `TAVILY_API_KEY` is set), its ToolMessages show up in the trace
    too — but they don't match `SOURCE_LINE`, so a parser that keys off that prefix naturally
    skips them. That's correct: `sources` cite the guide; the web step is visible in `trace`.

    Hint: message role is `getattr(msg, "type", None)` -> "human" | "ai" | "tool". Tool calls
    live on `getattr(msg, "tool_calls", None)`. A ToolMessage carries `.name` and `.content`.
    Keep this function pure data-shaping — no model or retriever calls happen here.
    """
    # Run the graph once. This is the only place the model and the tools are called.
    result = agent.invoke({"messages": [HumanMessage(content=request.question)]})
    messages = result["messages"]

    trace: list[TraceStep] = []
    used_retrieval = False
    sources_by_id: dict[int, Source] = {}  # keyed by chunk_id so a chunk is listed once

    for message in messages:
        role = getattr(message, "type", None)  # "human" | "ai" | "tool"

        if role == "ai":
            tool_calls = getattr(message, "tool_calls", None) or []
            if tool_calls:
                # The model asked for tools: one trace step per requested call.
                for call in tool_calls:
                    name = call.get("name", "?")
                    args = call.get("args", {})
                    trace.append(TraceStep(node="agent", detail=f"called {name}({args})"))
                    if name == WELLNESS_SEARCH_TOOL_NAME:
                        used_retrieval = True
            else:
                # No tool calls: this AI message is an answer. Usually the model wrote it
                # ("agent"); the Step 4 decline node labels its message name="decline".
                node = getattr(message, "name", None) or "agent"
                trace.append(
                    TraceStep(node=node, detail=f"answered: {_shorten(_text_of(message), TRACE_CHARS)}")
                )

        elif role == "tool":
            name = getattr(message, "name", None) or "tool"
            output = _text_of(message)
            if name == WELLNESS_SEARCH_TOOL_NAME:
                used_retrieval = True
                found = parse_sources(output)
                ids = [src.chunk_id for src in found]
                if found:
                    detail = f"{name} returned {len(found)} chunk(s): {ids}"
                else:
                    # e.g. the Step 4 no-match message, which carries the best score and cutoff.
                    detail = f"{name} returned: {_shorten(output, TRACE_CHARS)}"
                trace.append(TraceStep(node="tools", detail=detail))
                for src in found:
                    # If the same chunk came back twice, keep the higher score.
                    old = sources_by_id.get(src.chunk_id)
                    if old is None or src.score > old.score:
                        sources_by_id[src.chunk_id] = src
            else:
                # e.g. web search: visible in the trace, but not a guide Source.
                trace.append(TraceStep(node="tools", detail=f"{name} returned: {_shorten(output, TRACE_CHARS)}"))

    # The final answer is the last message (the graph only ends on an AI reply with no tool calls).
    answer = _text_of(messages[-1]) if messages else ""

    return AskResponse(
        answer=answer,
        used_retrieval=used_retrieval,
        sources=list(sources_by_id.values()),
        trace=trace,
    )
