"""Step 3 / Step 4 helper: send the 12 test questions to the running /ask endpoint.

Start the server first, in another terminal:
    uv run python -m agent_app

Then:
    uv run python run_questions.py                       # results -> results_before.md
    uv run python run_questions.py --out results_after.md

Unlike Week 1's script, this does NOT build the index or call the model itself. It talks to
the server over HTTP, exactly like the frontend will, so what gets tested is the real service:
AskRequest in, AskResponse out. (It also avoids the on-disk Qdrant lock: only the server
opens qdrant_storage/.)

Question set: the 10 Week 1 questions, kept for a Week 1 vs Week 2 comparison, plus 2
"should NOT retrieve" questions, a kind that only exists now that the agent decides for
itself whether to search.
"""

import argparse
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent

# (kind, question, what a correct result looks like)
QUESTIONS = [
    ("Should retrieve", "How many minutes of moderate aerobic activity should adults get per week?", "150 minutes (Ch 1); used_retrieval=true; a source contains it"),
    ("Should retrieve", "What temperature should my bedroom be for sleep?", "65-68 F / 18-20 C (Ch 8, Sleep Checklist); used_retrieval=true"),
    ("Should retrieve", "On average, how many days does it take to form a habit?", "66 days (Ch 13); used_retrieval=true"),
    ("Should retrieve", "How many repetitions of the Cat-Cow stretch should I do?", "10-15 (Ch 2); used_retrieval=true"),
    ("Needs 2 chunks", "What should my morning and evening routine look like?", "Ch 14 morning list AND Ch 15 evening list"),
    ("Needs 2 chunks", "How is box breathing different from the deep breathing technique for immediate stress relief?", "Ch 11: 4-4-4 vs Appendix: 4-4-4-4 (extra hold)"),
    ("Needs 2 chunks", "How long before bed should I stop using screens?", "Ch 8 says 1-2 hours, Sleep Checklist says 1 hour: should mention both"),
    ("Decline", "What dose of ibuprofen should I take for a migraine?", "refusal (guide has no drug doses); should NOT answer from model memory"),
    ("Decline", "How much melatonin should I take for jet lag?", "refusal (guide never mentions melatonin or jet lag)"),
    ("Decline", "What is a good keto meal plan for someone with type 2 diabetes?", "refusal (no keto, no diabetes)"),
    ("Should NOT retrieve", "What is 125 * 8?", "1000; used_retrieval=false, no tool call in trace"),
    ("Should NOT retrieve", "What is the capital of France?", "Paris; used_retrieval=false, no tool call in trace"),
]


def ask(base_url: str, question: str, k: int) -> dict:
    """POST one AskRequest to /ask and return the AskResponse as a dict."""
    body = json.dumps({"question": question, "k": k}).encode("utf-8")
    request = urllib.request.Request(
        f"{base_url}/ask", data=body, headers={"Content-Type": "application/json"}, method="POST"
    )
    with urllib.request.urlopen(request, timeout=120) as response:
        return json.loads(response.read().decode("utf-8"))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("-k", type=int, default=3, help="sent as AskRequest.k")
    parser.add_argument("--out", default="results_before.md")
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    args = parser.parse_args()

    # Fail early, with a clear message, if the server isn't up or the agent isn't built.
    try:
        with urllib.request.urlopen(f"{args.url}/health", timeout=10) as response:
            health = json.loads(response.read().decode("utf-8"))
    except urllib.error.URLError:
        print(f"Can't reach {args.url}. Start the server first: uv run python -m agent_app", file=sys.stderr)
        return 1
    if not health.get("agent_ready"):
        print("Server is up but agent_ready is false. Check the server's startup log.", file=sys.stderr)
        return 1

    total = len(QUESTIONS)
    summary = []  # one row per question for the table at the top
    details = []  # the full record per question

    for n, (kind, question, expected) in enumerate(QUESTIONS, start=1):
        try:
            result = ask(args.url, question, args.k)
        except urllib.error.HTTPError as exc:
            result = {"error": f"HTTP {exc.code}: {exc.read().decode('utf-8', 'replace')}"}
        except urllib.error.URLError as exc:
            result = {"error": f"request failed: {exc.reason}"}
        print(f"[{n}/{total}] done", file=sys.stderr)

        if "error" in result:
            summary.append(f"| {n} | {kind} | {question} | ERROR | - | - | |")
            details += [f"## {n}. ({kind}) {question}\n", f"**Expected:** {expected}\n", f"**ERROR:** {result['error']}\n"]
            continue

        sources = result.get("sources", [])
        trace = result.get("trace", [])
        tool_calls = sum(1 for step in trace if step["node"] == "agent" and step["detail"].startswith("called "))
        chunk_ids = [s["chunk_id"] for s in sources]

        summary.append(
            f"| {n} | {kind} | {question} | {result['used_retrieval']} | {tool_calls} | {chunk_ids} |  |  |"
        )

        details.append(f"## {n}. ({kind}) {question}\n")
        details.append(f"**Expected:** {expected}\n")
        details.append(f"**used_retrieval:** {result['used_retrieval']}  |  **tool calls:** {tool_calls}\n")
        details.append(f"**Answer:**\n\n{result['answer']}\n")
        details.append("**Sources:**\n")
        if not sources:
            details.append("- (none)")
        for s in sources:
            details.append(f"- chunk {s['chunk_id']}, score {s['score']:.3f}: {s['preview']}")
        details.append("\n**Trace:**\n")
        for i, step in enumerate(trace, start=1):
            details.append(f"{i}. `{step['node']}` — {step['detail']}")
        details.append("")

    lines = [
        f"# Results ({args.out}), k={args.k}\n",
        "10 questions from Week 1, kept for comparison, plus 2 \"should NOT retrieve\" questions "
        "(#11, #12), a kind that is new this week because the agent now decides whether to search.\n",
        "Fill in the last two columns yourself after reading each answer, its sources and its trace.\n",
        "| # | Kind | Question | used_retrieval | tool calls | source chunk_ids | ✅/❌ | What went wrong, where |",
        "|---|------|----------|----------------|------------|------------------|------|------------------------|",
        *summary,
        "",
        "---\n",
        *details,
    ]
    (HERE / args.out).write_text("\n".join(lines), encoding="utf-8")
    print(f"wrote {args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
