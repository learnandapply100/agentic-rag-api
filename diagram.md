# Diagram: the graph and the service around it

- 💲 marks the arrows that call OpenAI (paid).
- Orange boxes are the Step 4 change: real scores + cutoff in the tool, the `route_after_tools` edge, and the `decline` node.
- Arrow labels are the data type moving along that arrow.

```mermaid
flowchart TB
  browser["Browser<br/>frontend/index.html"]

  subgraph service["FastAPI service (agent_app/api.py)"]
    direction TB
    route["POST /ask"]
    validate["Pydantic validates the body<br/>bad input → 422, agent never runs"]

    subgraph agentgraph["LangGraph agent (graph.py), compiled once at startup"]
      direction TB
      START((START)) -->|"AgentState: HumanMessage"| agent["agent node<br/>call_model"]
      agent --> sc{"should_continue<br/>last message has tool_calls?"}
      sc -->|"yes: AIMessage with tool_calls"| tools["tools node<br/>ToolNode runs each call"]
      sc -->|"no: final AIMessage"| END((END))
      tools --> rat{"route_after_tools<br/>every search returned NO_MATCH?"}
      rat -->|"no: ToolMessages"| agent
      rat -->|"yes"| decline["decline node<br/>fixed refusal, no model call"]
      decline -->|"AIMessage name=decline"| END
    end

    shape["answer_question (service.py)<br/>walks messages, parses SOURCE_LINE<br/>no model or retriever calls"]
  end

  search["search_wellness_knowledge (tools.py)<br/>similarity_search_with_score, k=3<br/>best score below 0.43 → NO_MATCH"]
  qdrant[("Qdrant, on disk<br/>qdrant_storage/")]
  chat["OpenAI chat<br/>gpt-5.4-mini"]
  embed["OpenAI embeddings<br/>text-embedding-3-small"]
  corpus["data/HealthWellnessGuide.txt"]

  browser -->|"HTTP POST, JSON: question, k"| route
  route --> validate
  validate -->|"AskRequest"| START
  agent -->|"💲 system prompt + messages + tool schemas"| chat
  chat -->|"AIMessage"| agent
  tools -->|"query: str"| search
  search -->|"💲 embed the query"| embed
  embed -->|"vector, 1536 floats"| qdrant
  qdrant -->|"top-k Document + score"| search
  search -->|"ToolMessage text: [source chunk_id=… score=…] blocks, or NO_MATCH:"| tools
  END -->|"list of BaseMessage"| shape
  shape -->|"AskResponse → JSON: answer, used_retrieval, sources, trace"| browser

  corpus -.->|"startup only (index.py): split 500/100, 💲 embed once if the collection is empty"| qdrant

  classDef step4 fill:#fde7c7,stroke:#d97706,color:#1d1d1b
  class rat,decline,search step4
```

## Reading it

1. The browser sends JSON. FastAPI turns it into an `AskRequest`; a bad request stops here with a 422.
2. The graph loops `agent → tools → agent` until the model answers without asking for a tool.
3. Step 4 added one fork after `tools`: if every search in that step scored below 0.43, the run goes to `decline` and ends with a fixed refusal. The model never gets to write that answer.
4. `answer_question` turns the message list into one `AskResponse`. `sources` come only from the `[source chunk_id=… score=…]` lines, so they are always chunks the tool really returned.
5. Two paid calls per searched question: one chat call per `agent` visit, one embedding per search. The corpus itself is embedded only on the first boot.
