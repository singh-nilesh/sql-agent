"""
main.py
CLI entry point for the SQL-of-Thought agent.
Run: python main.py

Initialises the vector store and LangGraph pipeline, then enters
an interactive user/system loop.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from textwrap import indent

# ── Local imports ──────────────────────────────────────────────────────────────
BASE = Path(__file__).parent
# Ensure project root is on sys.path so "src.*" packages can be imported
sys.path.insert(0, str(BASE.parent.parent))


from src.sql_graph.db_setup import setup as setup_db, DB_PATH
from src.sql_graph.vectorstore_graph import (
    SchemaVectorStore,
    SQLofThoughtGraph,
    load_prompts,
    load_schema,
)
from src.sql_graph.agents import SQLofThoughtAgents

# ──────────────────────────────────────────────────────────────────────────────
# Display helpers
# ──────────────────────────────────────────────────────────────────────────────

DIVIDER    = "─" * 60
THICK_DIV  = "═" * 60
INDENT     = "   "


def _banner():
    print(f"""
{THICK_DIV}
  SQL-of-Thought Agent  (NL → SQL)
  Paper: SQL-of-Thought, Section 3.1
  Model: Claude Sonnet  |  Store: FAISS  |  Graph: LangGraph
{THICK_DIV}
Type your question in plain English, or:
  /schema   – show loaded schema
  /help     – show example queries
  /quit     – exit
{DIVIDER}""")


def _section(title: str, content: str):
    print(f"\n  ┌─ {title}")
    for line in content.splitlines():
        print(f"  │  {line}")
    print(f"  └{'─' * (len(title) + 3)}")


def _print_result(state: dict):
    print(f"\n{DIVIDER}")

    # Final SQL
    sql = state.get("corrected_sql") or state.get("sql", "N/A")
    _section("Generated SQL", sql)

    # Execution result
    exec_res = state.get("execution_result")
    if isinstance(exec_res, dict):
        cols = exec_res.get("columns", [])
        rows = exec_res.get("rows", [])
        if cols:
            header = " | ".join(f"{c:20}" for c in cols)
            sep    = "-+-".join("-" * 20 for _ in cols)
            lines  = [header, sep] + [" | ".join(f"{str(v):20}" for v in row) for row in rows]
            result_text = f"{len(rows)} row(s) returned\n\n" + "\n".join(lines)
        else:
            result_text = f"{len(rows)} row(s) returned (no column info)"
    else:
        result_text = str(exec_res or "No result")
    _section("Query Result", result_text)

    # Pipeline status
    status = state.get("status", "unknown")
    attempts = state.get("attempt", 0)
    status_text = f"Status: {status.upper()}"
    if attempts:
        status_text += f"  |  Correction attempts: {attempts}"
    print(f"\n  {status_text}")
    print(DIVIDER)


def _print_verbose(state: dict):
    """Print intermediate reasoning if VERBOSE env var is set."""
    if not os.getenv("VERBOSE"):
        return

    sl = state.get("schema_linking", {})
    if sl:
        _section("Schema Linking",
                 f"Tables: {sl.get('relevant_tables', [])}\n"
                 f"Reason: {sl.get('reasoning', '')[:200]}")

    sp = state.get("subproblems", {})
    if sp:
        clauses = sp.get("clauses", {})
        lines   = [f"{k}: {v}" for k, v in clauses.items()]
        _section("Subproblems", "\n".join(lines))

    qp = state.get("query_plan", {})
    if qp:
        cot = qp.get("chain_of_thought", "")[:400]
        _section("Query Plan (CoT)", cot)

    cp = state.get("correction_plan", {})
    if cp:
        _section("Correction Plan",
                 f"Error: {cp.get('error_category', '')}\n"
                 f"Description: {cp.get('error_description', '')[:200]}")


def _show_schema(schema: dict):
    print(f"\n  Database: {schema.get('db_id', '')}")
    for t in schema.get("tables", []):
        print(f"\n  Table: {t['table_name']}")
        print(f"    → {t.get('description', '')}")
        for col in t.get("cols", []):
            print(f"    • {col['name']:25} {col['type']:20} {col.get('description', '')}")
    print()


EXAMPLE_QUERIES = [
    "Show me all customers from India",
    "What are the top 3 products by average rating?",
    "Which customers have placed more than 1 order?",
    "List all delivered orders with their total amounts",
    "Find the most reviewed product in the Electronics category",
    "What is the total revenue from premium customers?",
    "Show products with stock less than 100, sorted by price descending",
    "Which customer spent the most money overall?",
]


def _show_help():
    print("\n  Example queries:")
    for i, q in enumerate(EXAMPLE_QUERIES, 1):
        print(f"  {i:2}. {q}")
    print()


# ──────────────────────────────────────────────────────────────────────────────
# Main loop
# ──────────────────────────────────────────────────────────────────────────────

def main():
    # ── Initialise ─────────────────────────────────────────────────────────────
    print("\n[Init] Setting up database …")
    setup_db()

    print("[Init] Loading schema …")
    schema  = load_schema()
    prompts = load_prompts()

    print("[Init] Building FAISS vector index …")
    vs = SchemaVectorStore()
    vs.build_from_schema(schema)

    print("[Init] Initialising agents …")
    agents = SQLofThoughtAgents(prompts)

    print("[Init] Assembling LangGraph pipeline …")
    graph = SQLofThoughtGraph(
        agents=agents,
        vector_store=vs,
        db_path=str(DB_PATH),
        prompts=prompts,
    )

    _banner()
    print("  Tip: set VERBOSE=1 to see agent reasoning.\n")

    # ── REPL ───────────────────────────────────────────────────────────────────
    while True:
        try:
            raw = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n\nGoodbye!")
            break

        if not raw:
            continue

        cmd = raw.lower()
        if cmd in ("/quit", "/exit", "quit", "exit"):
            print("Goodbye!")
            break
        if cmd == "/schema":
            _show_schema(schema)
            continue
        if cmd == "/help":
            _show_help()
            continue

        # ── Run pipeline ───────────────────────────────────────────────────────
        print(f'\n[Pipeline] Processing: "{raw}"')
        print(DIVIDER)
        try:
            state = graph.run(question=raw, schema=schema)
        except Exception as exc:
            print(f"\n  [ERROR] Pipeline failed: {exc}")
            import traceback; traceback.print_exc()
            continue

        _print_verbose(state)
        _print_result(state)
        print()


if __name__ == "__main__":
    main()