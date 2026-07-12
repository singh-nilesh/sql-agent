"""
agents.py
All SQL-of-Thought agents in a single file:
  - SchemaLinkingAgent
  - SubproblemAgent
  - QueryPlanAgent
  - SQLAgent
  - CorrectionPlanAgent
  - CorrectionSQLAgent
  - SQLofThoughtAgents  (facade that wires them together)
"""

from __future__ import annotations

import json
import os
import re
from typing import Any, Optional

from dotenv import load_dotenv
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain.messages import SystemMessage, HumanMessage
# ─────────────────────────────────────────────────────────────────────────────
# Utility
# ─────────────────────────────────────────────────────────────────────────────

# cached LangChain chat model instance
_client: Optional[ChatGoogleGenerativeAI] = None
# default model can be overridden by GMINI_MODEL env var
MODEL = os.environ.get("GMINI_MODEL", "gemini-2.5-flash-lite")

load_dotenv()


def _get_client() -> ChatGoogleGenerativeAI:
    """Return a cached ChatGoogleGenerativeAI instance configured from env."""
    global _client
    if _client is not None:
        return _client
    api_key = os.getenv("GMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    if not api_key:
        raise RuntimeError("Google API key not found. Set GMINI_API_KEY or GOOGLE_API_KEY.")
    llm = ChatGoogleGenerativeAI(model=MODEL, api_key=api_key, temperature=0.0)
    _client = llm
    return llm


def _call_llm(system: str, user: str, max_tokens: int = 2048) -> str:
    """Call the LangChain ChatGoogleGenerativeAI model and return assistant text.
    Use predict_messages(...) because the model instance is not directly callable."""
    client = _get_client()
    messages = [SystemMessage(content=system), HumanMessage(content=user)]
    # predict_messages returns an AIMessage (with .content) for chat models
    resp = client.invoke(messages)
    # Most reliable extraction: AIMessage.content (string)
    try:
        return resp.content.strip()  # type: ignore[attr-defined]
    except Exception:
        # Fallback to other possible shapes
        try:
            return str(resp).strip()
        except Exception:
            return ""


def _parse_json(text: str) -> dict:
    """
    Robustly extract a JSON object from an LLM response.
    Handles markdown fences, leading/trailing prose.
    """
    # Strip markdown fences
    text = re.sub(r"```(?:json)?", "", text).strip()
    # Find first { … last }
    start = text.find("{")
    end   = text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError(f"No JSON object found in response:\n{text[:300]}")
    return json.loads(text[start : end + 1])


def _fmt(template: str, **kwargs) -> str:
    """Simple {key} substitution that JSON-serialises non-string values."""
    result = template
    for k, v in kwargs.items():
        val = json.dumps(v, indent=2) if not isinstance(v, str) else v
        result = result.replace("{" + k + "}", val)
    return result


# ─────────────────────────────────────────────────────────────────────────────
# Individual Agents
# ─────────────────────────────────────────────────────────────────────────────

class SchemaLinkingAgent:
    """
    Parses the NL question + database schema to identify relevant tables,
    columns, primary keys, foreign keys, and join relationships.
    """

    def __init__(self, prompts: dict):
        self.sys_prompt  = prompts["schema_linking_agent"]["system"]
        self.user_tmpl   = prompts["schema_linking_agent"]["user"]

    def run(self, question: str, schema_text: str, context: str) -> dict:
        user_msg = _fmt(
            self.user_tmpl,
            question=question,
            schema=schema_text,
            context=context,
        )
        raw = _call_llm(self.sys_prompt, user_msg)
        result = _parse_json(raw)
        return result


class SubproblemAgent:
    """
    Decomposes the NL query into clause-level subproblems
    (WHERE, GROUP BY, JOIN, etc.) expressed as structured JSON.
    """

    def __init__(self, prompts: dict):
        self.sys_prompt = prompts["subproblem_agent"]["system"]
        self.user_tmpl  = prompts["subproblem_agent"]["user"]

    def run(self, question: str, schema_text: str, schema_linking: dict) -> dict:
        user_msg = _fmt(
            self.user_tmpl,
            question=question,
            schema=schema_text,
            schema_linking=schema_linking,
        )
        raw = _call_llm(self.sys_prompt, user_msg)
        return _parse_json(raw)


class QueryPlanAgent:
    """
    Produces a step-by-step execution plan with chain-of-thought reasoning.
    Explicitly forbidden from generating executable SQL.
    """

    def __init__(self, prompts: dict):
        self.sys_prompt = prompts["query_plan_agent"]["system"]
        self.user_tmpl  = prompts["query_plan_agent"]["user"]

    def run(
        self,
        question: str,
        schema_text: str,
        schema_linking: dict,
        subproblems: dict,
    ) -> dict:
        user_msg = _fmt(
            self.user_tmpl,
            question=question,
            schema=schema_text,
            schema_linking=schema_linking,
            subproblems=subproblems,
        )
        raw = _call_llm(self.sys_prompt, user_msg, max_tokens=3000)
        return _parse_json(raw)


class SQLAgent:
    """
    Consumes the query plan and generates the executable SQL query.
    Post-processes to remove trailing semicolons and stray prose.
    """

    def __init__(self, prompts: dict):
        self.sys_prompt = prompts["sql_agent"]["system"]
        self.user_tmpl  = prompts["sql_agent"]["user"]

    def run(
        self,
        question: str,
        schema_text: str,
        schema_linking: dict,
        subproblems: dict,
        query_plan: dict,
    ) -> dict:
        user_msg = _fmt(
            self.user_tmpl,
            question=question,
            schema=schema_text,
            schema_linking=schema_linking,
            subproblems=subproblems,
            query_plan=query_plan,
        )
        raw = _call_llm(self.sys_prompt, user_msg)
        result = _parse_json(raw)
        # Post-process SQL
        sql = result.get("sql", "").strip().rstrip(";").strip()
        result["sql"] = sql
        return result


class CorrectionPlanAgent:
    """
    Analyzes a failed SQL query using an error taxonomy and produces a
    chain-of-thought correction plan.
    """

    def __init__(self, prompts: dict):
        self.sys_prompt = prompts["correction_plan_agent"]["system"]
        self.user_tmpl  = prompts["correction_plan_agent"]["user"]

    def run(
        self,
        question: str,
        schema_text: str,
        schema_linking: dict,
        failed_sql: str,
        execution_result: str,
        attempt: int,
    ) -> dict:
        user_msg = _fmt(
            self.user_tmpl,
            question=question,
            schema=schema_text,
            schema_linking=schema_linking,
            failed_sql=failed_sql,
            execution_result=execution_result,
            attempt_number=str(attempt),
        )
        raw = _call_llm(self.sys_prompt, user_msg, max_tokens=3000)
        return _parse_json(raw)


class CorrectionSQLAgent:
    """
    Takes the correction plan and regenerates the SQL query,
    explicitly avoiding previous errors.
    """

    def __init__(self, prompts: dict):
        self.sys_prompt = prompts["correction_sql_agent"]["system"]
        self.user_tmpl  = prompts["correction_sql_agent"]["user"]

    def run(
        self,
        question: str,
        schema_text: str,
        schema_linking: dict,
        failed_sql: str,
        correction_plan: dict,
    ) -> dict:
        user_msg = _fmt(
            self.user_tmpl,
            question=question,
            schema=schema_text,
            schema_linking=schema_linking,
            failed_sql=failed_sql,
            correction_plan=correction_plan,
        )
        raw = _call_llm(self.sys_prompt, user_msg)
        result = _parse_json(raw)
        # Post-process SQL
        sql = result.get("sql", "").strip().rstrip(";").strip()
        result["sql"] = sql
        return result


# ─────────────────────────────────────────────────────────────────────────────
# Facade: SQLofThoughtAgents
# ─────────────────────────────────────────────────────────────────────────────

class SQLofThoughtAgents:
    """
    Facade that instantiates all agents and exposes simple method calls
    used by the LangGraph pipeline.
    """

    def __init__(self, prompts: dict):
        self._schema_linker   = SchemaLinkingAgent(prompts)
        self._subproblem      = SubproblemAgent(prompts)
        self._query_plan      = QueryPlanAgent(prompts)
        self._sql             = SQLAgent(prompts)
        self._correction_plan = CorrectionPlanAgent(prompts)
        self._correction_sql  = CorrectionSQLAgent(prompts)

    def schema_linking(self, question: str, schema_text: str, context: str) -> dict:
        return self._schema_linker.run(question, schema_text, context)

    def subproblem_decomposition(
        self, question: str, schema_text: str, schema_linking: dict
    ) -> dict:
        return self._subproblem.run(question, schema_text, schema_linking)

    def query_plan(
        self,
        question: str,
        schema_text: str,
        schema_linking: dict,
        subproblems: dict,
    ) -> dict:
        return self._query_plan.run(question, schema_text, schema_linking, subproblems)

    def sql_generation(
        self,
        question: str,
        schema_text: str,
        schema_linking: dict,
        subproblems: dict,
        query_plan: dict,
    ) -> dict:
        return self._sql.run(question, schema_text, schema_linking, subproblems, query_plan)

    def correction_plan(
        self,
        question: str,
        schema_text: str,
        schema_linking: dict,
        failed_sql: str,
        execution_result: str,
        attempt: int,
    ) -> dict:
        return self._correction_plan.run(
            question, schema_text, schema_linking, failed_sql, execution_result, attempt
        )

    def correction_sql(
        self,
        question: str,
        schema_text: str,
        schema_linking: dict,
        failed_sql: str,
        correction_plan: dict,
    ) -> dict:
        return self._correction_sql.run(
            question, schema_text, schema_linking, failed_sql, correction_plan
        )