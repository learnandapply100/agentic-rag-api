"""Stage 3: the agent loop, built from scratch with LangGraph.

YOUR CODE GOES HERE. `should_continue` and `build_agent_graph` raise NotImplementedError.

This is the Session 4 notebook, Task 2 and Task 5 — the ReAct loop as an explicit graph.
`AgentState`, the system prompt, and the model name are given. The two things you write are
the router (the one real decision in any agent) and the graph that wires it together.
"""

from typing import Annotated, Literal, TypedDict

from langchain_core.messages import AIMessage, BaseMessage, SystemMessage
from langchain_core.runnables import Runnable
from langchain_core.tools import BaseTool
from langchain_openai import ChatOpenAI
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode

from .index import CHAT_MODEL
from .tools import NO_MATCH_PREFIX, WELLNESS_SEARCH_TOOL_NAME

SYSTEM_PROMPT = (
    "You are a supportive wellness assistant with a health & wellness knowledge base.\n"
    "- For questions about health, fitness, nutrition, sleep, or stress, ALWAYS call the "
    "search_wellness_knowledge tool first and answer from what it returns.\n"
    "- If the knowledge base doesn't cover it, say so honestly rather than guessing. For current "
    "information it can't contain (recent research, today's conditions), use the web search tool "
    "if one is available.\n"
    "- For anything else, just answer directly.\n"
    "- Be encouraging, and remind users to consult a professional for medical concerns."
)


# Step 4: the fixed answer the "decline" node gives when the guide has nothing relevant.
# It is written by us, not by the model, so it can never slip in a dose or a diet plan.
DECLINE_ANSWER = (
    "I couldn't find information about that in my wellness guide, so I can't give you a "
    "reliable answer. For questions like this, please check with a qualified professional "
    "such as a doctor, pharmacist, or registered dietitian."
)


class AgentState(TypedDict):
    """The agent's whole memory: a list of messages, appended to as it loops."""

    messages: Annotated[list[BaseMessage], add_messages]


def should_continue(state: AgentState) -> Literal["tools", "end"]:
    """Route to the tools node if the model requested a tool; otherwise finish.

    Returns:
        "tools" if the last message has tool calls, "end" otherwise.

    This function is the decision `create_agent` made for you in Session 3. Look at the last
    message in `state["messages"]` and check its `.tool_calls`.
    """
    # The newest message is the model's latest reply.
    last_message = state["messages"][-1]

    # If the model asked to run one or more tools, go to the "tools" node.
    # `getattr(..., None)` reads the attribute safely: messages without it give None.
    if getattr(last_message, "tool_calls", None):
        return "tools"

    # No tool request means the model wrote its final answer, so stop.
    return "end"


def route_after_tools(state: AgentState) -> Literal["agent", "decline"]:
    """Step 4: after the tools run, decide who speaks next — the model, or the fixed decline.

    Returns:
        "decline" if the wellness search ran in this step and EVERY call came back as a
        no-match (best score under tools.SCORE_CUTOFF); "agent" otherwise.

    Why in the graph and not in the prompt: in testing, the model was told the guide had nothing
    and still answered from its own memory (results_scores_only2.md, #10). Routing here takes the
    model out of that decision. It also means a guide miss never falls through to web search,
    so a medical answer can't come from an unvetted web result.
    """
    # The ToolMessages from this step are the ones after the last AI message. Walk backwards
    # from the end and collect them until we reach a message that isn't a tool result.
    recent = []
    for message in reversed(state["messages"]):
        if getattr(message, "type", None) != "tool":
            break
        recent.append(message)

    searches = [m for m in recent if getattr(m, "name", None) == WELLNESS_SEARCH_TOOL_NAME]
    if searches and all(str(m.content).startswith(NO_MATCH_PREFIX) for m in searches):
        return "decline"
    return "agent"


def build_agent_graph(tools: list[BaseTool]) -> Runnable:
    """Wire the ReAct loop and compile it.

    Args:
        tools: the tools the agent may call. `service.build_agent` passes the wellness search
            tool from tools.make_search_tool(), plus the optional web search tool when a
            `TAVILY_API_KEY` is set. You don't special-case them — bind and route the whole list.

    Returns:
        A compiled LangGraph you can `.invoke({"messages": [...]})`.

    The recipe, straight from Session 4 Task 2 (steps 1-4) — note it binds a *list* of tools,
    exactly like the notebook's `rag_tools`:
      1. Build the model and bind the tools:
             llm = ChatOpenAI(model=CHAT_MODEL, temperature=0)
             llm_with_tools = llm.bind_tools(tools)
      2. Define the agent node — a function that prepends SystemMessage(SYSTEM_PROMPT) to
         state["messages"], calls llm_with_tools, and returns {"messages": [response]}.
      3. Make the tools node with `ToolNode(tools)`.
      4. Build a StateGraph(AgentState): add "agent" and "tools" nodes, edge START->agent,
         a conditional edge from "agent" using should_continue ({"tools": "tools", "end": END}),
         and an edge "tools"->"agent" (the loop). `.compile()` and return it.

    Hint: define the agent node as a closure *inside* this function so it can see
    `llm_with_tools`. That mirrors the notebook, where the node read a module-level binding.

    Guardrail worth knowing: a compiled graph takes a `recursion_limit` at invoke time, so a
    confused loop stops instead of running forever. Bounding it cleanly is a Step 4 option.
    """
    # 1. The chat model, told which tools exist (their names, docstrings and arguments).
    #    temperature=0 makes its choices as repeatable as possible.
    llm = ChatOpenAI(model=CHAT_MODEL, temperature=0)
    llm_with_tools = llm.bind_tools(tools)

    # 2. The "agent" node. A node is a plain function: state in, state update out.
    #    Defined inside this function (a closure) so it can use `llm_with_tools`.
    def call_model(state: AgentState) -> dict:
        # Put the system prompt in front of the conversation on every call.
        # It is NOT saved into the state, so it never appears twice.
        messages = [SystemMessage(content=SYSTEM_PROMPT)] + state["messages"]
        response = llm_with_tools.invoke(messages)  # paid OpenAI chat call
        # Return a list; `add_messages` in AgentState appends it to the history.
        return {"messages": [response]}

    # 3. The "tools" node. ToolNode reads the tool calls on the last AI message,
    #    runs the matching tools, and appends one ToolMessage per call.
    tool_node = ToolNode(tools)

    # Step 4: the "decline" node. No model call: it just appends our fixed answer.
    # `name="decline"` labels the message so the trace can show which node wrote it.
    def decline(state: AgentState) -> dict:
        return {"messages": [AIMessage(content=DECLINE_ANSWER, name="decline")]}

    # 4. Wire the loop:  START -> agent -> (tools -> agent)* -> END
    #    Step 4 adds one branch:  tools -> decline -> END  when the guide has no match.
    graph = StateGraph(AgentState)
    graph.add_node("agent", call_model)
    graph.add_node("tools", tool_node)
    graph.add_node("decline", decline)
    graph.add_edge(START, "agent")
    graph.add_conditional_edges("agent", should_continue, {"tools": "tools", "end": END})
    # Was a plain edge tools -> agent. Now a decision: back to the model, or to the decline.
    graph.add_conditional_edges("tools", route_after_tools, {"agent": "agent", "decline": "decline"})
    graph.add_edge("decline", END)

    return graph.compile()
