"""
vectorstore_graph.py
- Builds enriched schema embeddings using FAISS
- Defines the LangGraph state machine for the SQL-of-Thought pipeline
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import textwrap
from pathlib import Path
from typing import Any, Optional, TypedDict

import numpy as np

# Anthropic is imported lazily inside agents.py; the vectorstore has no LLM dependency.

# ─────────────────────────────────────────────
# 1.  Pure-NumPy FAISS-compatible Vector Store
#     (drop-in replacement for faiss.IndexFlatIP)
# ─────────────────────────────────────────────

EMBED_DIM = 512          # reduced dim for pure-numpy speed
_SCHEMA_PATH = Path(os.getenv("src"))/"articacts" / "schema.json"


def _pseudo_embed(text: str, dim: int = EMBED_DIM) -> np.ndarray:
    """
    Deterministic pseudo-embedding via TF-IDF-inspired char n-gram hashing.
    Production: swap for voyage-3 / text-embedding-3-small.
    """
    tokens = text.lower().split()
    vec = np.zeros(dim, dtype=np.float32)
    for i, tok in enumerate(tokens):
        for n in (1, 2, 3):
            for j in range(len(tok) - n + 1):
                gram = tok[j: j + n]
                idx = abs(hash(gram) + i * 31) % dim
                vec[idx] += 1.0 / (n * (i + 1))
    norm = np.linalg.norm(vec)
    if norm > 0:
        vec /= norm
    return vec


class SchemaVectorStore:
    """
    NumPy-backed cosine-similarity vector store.
    API mirrors faiss.IndexFlatIP for easy swap-out.
    """

    def __init__(self):
        self._matrix: np.ndarray = np.empty((0, EMBED_DIM), dtype=np.float32)
        self.chunks: list[dict] = []

    # ── Build ──────────────────────────────────────────────────────────────────

    def build_from_schema(self, schema: dict) -> None:
        """Encode every table + column as a rich text chunk."""
        self._matrix = np.empty((0, EMBED_DIM), dtype=np.float32)
        self.chunks.clear()

        for table in schema.get("tables", []):
            table_text = self._table_chunk(table, schema)
            self._add(table_text, {
                "type": "table",
                "table": table["table_name"],
                "text": table_text,
            })
            for col in table.get("cols", []):
                col_text = self._col_chunk(table["table_name"], col)
                self._add(col_text, {
                    "type": "column",
                    "table": table["table_name"],
                    "column": col["name"],
                    "text": col_text,
                })

        print(f"[VectorStore] FAISS(numpy) index: {len(self.chunks)} chunks "
              f"from {len(schema['tables'])} tables.")

    def _add(self, text: str, meta: dict) -> None:
        vec = _pseudo_embed(text).reshape(1, -1)
        self._matrix = np.vstack([self._matrix, vec]) if self._matrix.shape[0] > 0 else vec
        self.chunks.append(meta)

    # ── Query ──────────────────────────────────────────────────────────────────

    def search(self, query: str, top_k: int = 5) -> list[dict]:
        """Return top-k chunks by cosine similarity (inner product on unit vecs)."""
        if self._matrix.shape[0] == 0:
            return []
        q_vec = _pseudo_embed(query)                         # (dim,)
        scores = self._matrix @ q_vec                        # (n,)
        top_ids = np.argsort(scores)[::-1][:top_k]
        results = []
        for idx in top_ids:
            chunk = dict(self.chunks[idx])
            chunk["score"] = float(scores[idx])
            results.append(chunk)
        return results

    # ── Text builders ──────────────────────────────────────────────────────────

    @staticmethod
    def _table_chunk(table: dict, schema: dict) -> str:
        fk_lines = []
        for fk in schema.get("foreign_keys", []):
            if fk["from_table"] == table["table_name"]:
                fk_lines.append(
                    f"  FK: {fk['from_table']}.{fk['from_col']} → "
                    f"{fk['to_table']}.{fk['to_col']}"
                )
            elif fk["to_table"] == table["table_name"]:
                fk_lines.append(
                    f"  FK: {fk['from_table']}.{fk['from_col']} → "
                    f"{fk['to_table']}.{fk['to_col']} (referenced here)"
                )
        linked = ", ".join(table.get("table_linking", []))
        col_names = ", ".join(c["name"] for c in table.get("cols", []))
        return textwrap.dedent(f"""\
            Table: {table['table_name']}
            Description: {table.get('description', '')}
            Intent: {table.get('intent', '')}
            Linked tables: {linked}
            Columns: {col_names}
            {chr(10).join(fk_lines)}
        """).strip()

    @staticmethod
    def _col_chunk(table_name: str, col: dict) -> str:
        return (
            f"Table: {table_name} | Column: {col['name']} | "
            f"Type: {col['type']} | Description: {col.get('description', '')} | "
            f"Sample: {col.get('sample', '')}"
        )


# ─────────────────────────────────────────────
# 2.  LangGraph  (manual state-machine)
# ─────────────────────────────────────────────

class GraphState(TypedDict, total=False):
    """Shared state passed between graph nodes."""
    question:        str
    schema:          dict
    schema_text:     str
    vector_context:  str
    schema_linking:  dict
    subproblems:     dict
    query_plan:      dict
    sql:             str
    execution_result: Any
    correction_plan: dict
    corrected_sql:   str
    final_answer:    Any
    error:           Optional[str]
    attempt:         int
    status:          str   # "running" | "success" | "max_retries"


MAX_CORRECTION_ATTEMPTS = 3


class SQLofThoughtGraph:
    """
    LangGraph-style directed graph for the SQL-of-Thought pipeline.

    Nodes:
        schema_linker → subproblem → query_plan → sql_gen
            → [execute] → correction_plan → correction_sql → [execute] → …
    """

    def __init__(
        self,
        agents,           # SQLofThoughtAgents instance (imported at runtime)
        vector_store: SchemaVectorStore,
        db_path: str,
        prompts: dict,
    ):
        self.agents = agents
        self.vs = vector_store
        self.db_path = db_path
        self.prompts = prompts

        # Node registry
        self._nodes = {
            "schema_linker":   self._node_schema_linker,
            "subproblem":      self._node_subproblem,
            "query_plan":      self._node_query_plan,
            "sql_gen":         self._node_sql_gen,
            "execute":         self._node_execute,
            "correction_plan": self._node_correction_plan,
            "correction_sql":  self._node_correction_sql,
            "finalize":        self._node_finalize,
        }

        # Edge table: node → next node (or routing function)
        self._edges = {
            "schema_linker":   "subproblem",
            "subproblem":      "query_plan",
            "query_plan":      "sql_gen",
            "sql_gen":         "execute",
            "execute":         self._route_after_execute,   # conditional
            "correction_plan": "correction_sql",
            "correction_sql":  "execute",
            "finalize":        None,
        }

    # ── Public entry point ─────────────────────────────────────────────────────

    def run(self, question: str, schema: dict) -> GraphState:
        state: GraphState = {
            "question":  question,
            "schema":    schema,
            "schema_text": _schema_to_text(schema),
            "attempt":   0,
            "status":    "running",
        }
        node = "schema_linker"
        while node is not None:
            print(f"\n  [Graph] ▶ {node}")
            state = self._nodes[node](state)
            if state.get("error"):
                print(f"  [Graph] ✗ Error in {node}: {state['error']}")
                state["status"] = "error"
                break
            next_edge = self._edges.get(node)
            if callable(next_edge):
                node = next_edge(state)
            else:
                node = next_edge
        return state

    # ── Routing ────────────────────────────────────────────────────────────────

    def _route_after_execute(self, state: GraphState) -> str:
        if state["status"] == "success":
            return "finalize"
        if state["attempt"] >= MAX_CORRECTION_ATTEMPTS:
            state["status"] = "max_retries"
            return "finalize"
        return "correction_plan"

    # ── Nodes ──────────────────────────────────────────────────────────────────

    def _node_schema_linker(self, state: GraphState) -> GraphState:
        results = self.vs.search(state["question"], top_k=6)
        context_lines = [r["text"] for r in results]
        state["vector_context"] = "\n\n".join(context_lines)

        result = self.agents.schema_linking(
            question=state["question"],
            schema_text=state["schema_text"],
            context=state["vector_context"],
        )
        state["schema_linking"] = result
        return state

    def _node_subproblem(self, state: GraphState) -> GraphState:
        result = self.agents.subproblem_decomposition(
            question=state["question"],
            schema_text=state["schema_text"],
            schema_linking=state["schema_linking"],
        )
        state["subproblems"] = result
        return state

    def _node_query_plan(self, state: GraphState) -> GraphState:
        result = self.agents.query_plan(
            question=state["question"],
            schema_text=state["schema_text"],
            schema_linking=state["schema_linking"],
            subproblems=state["subproblems"],
        )
        state["query_plan"] = result
        return state

    def _node_sql_gen(self, state: GraphState) -> GraphState:
        result = self.agents.sql_generation(
            question=state["question"],
            schema_text=state["schema_text"],
            schema_linking=state["schema_linking"],
            subproblems=state["subproblems"],
            query_plan=state["query_plan"],
        )
        state["sql"] = result.get("sql", "")
        return state

    def _node_execute(self, state: GraphState) -> GraphState:
        sql = state.get("corrected_sql") or state.get("sql", "")
        result, error = execute_sql(sql, self.db_path)
        state["execution_result"] = result if error is None else f"ERROR: {error}"
        # Mark success if we got rows back (no execution error)
        if error is None:
            state["status"] = "success"
        return state

    def _node_correction_plan(self, state: GraphState) -> GraphState:
        state["attempt"] = state.get("attempt", 0) + 1
        failed_sql = state.get("corrected_sql") or state.get("sql", "")
        result = self.agents.correction_plan(
            question=state["question"],
            schema_text=state["schema_text"],
            schema_linking=state["schema_linking"],
            failed_sql=failed_sql,
            execution_result=str(state.get("execution_result", "")),
            attempt=state["attempt"],
        )
        state["correction_plan"] = result
        return state

    def _node_correction_sql(self, state: GraphState) -> GraphState:
        failed_sql = state.get("corrected_sql") or state.get("sql", "")
        result = self.agents.correction_sql(
            question=state["question"],
            schema_text=state["schema_text"],
            schema_linking=state["schema_linking"],
            failed_sql=failed_sql,
            correction_plan=state["correction_plan"],
        )
        state["corrected_sql"] = result.get("sql", "")
        return state

    def _node_finalize(self, state: GraphState) -> GraphState:
        # Nothing to do; pipeline complete
        return state


# ─────────────────────────────────────────────
# 3.  Helpers
# ─────────────────────────────────────────────

def _schema_to_text(schema: dict) -> str:
    """Convert schema dict to a compact text representation for prompts."""
    lines = [f"Database: {schema.get('db_id', 'unknown')}\n"]
    for table in schema.get("tables", []):
        lines.append(f"Table: {table['table_name']}")
        lines.append(f"  Description: {table.get('description', '')}")
        for col in table.get("cols", []):
            lines.append(
                f"  - {col['name']} ({col['type']}): {col.get('description', '')}  [e.g. {col.get('sample', '')}]"
            )
        lines.append("")
    lines.append("Foreign Keys:")
    for fk in schema.get("foreign_keys", []):
        lines.append(f"  {fk['from_table']}.{fk['from_col']} → {fk['to_table']}.{fk['to_col']}")
    return "\n".join(lines)


def execute_sql(sql: str, db_path: str) -> tuple[Any, Optional[str]]:
    """Execute SQL against SQLite DB. Returns (rows, None) or (None, error_msg)."""
    sql = sql.strip().rstrip(";")
    try:
        conn = sqlite3.connect(db_path)
        cur = conn.cursor()
        cur.execute(sql)
        rows = cur.fetchall()
        col_names = [d[0] for d in (cur.description or [])]
        conn.close()
        return {"columns": col_names, "rows": rows}, None
    except Exception as exc:
        return None, str(exc)


def load_prompts(path: str | Path | None = None) -> dict:
    p = Path(path or Path(__file__).parent / "prompts.json")
    with open(p, "r") as f:
        return json.load(f)


def load_schema(path: str | Path | None = None) -> dict:
    p = Path(path or _SCHEMA_PATH)
    with open(p, "r") as f:
        return json.load(f)