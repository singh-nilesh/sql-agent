"""
summarizer_agent.py
Converts SQL results and LLM responses into human-readable natural language answers.
"""

import json
import os
from typing import Optional, List, Dict, Any

from dotenv import load_dotenv
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain.messages import SystemMessage, HumanMessage

load_dotenv()


def _get_client():
    """Get LLM client."""
    api_key = os.getenv("GMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    if not api_key:
        raise RuntimeError("Google API key not found. Set GMINI_API_KEY or GOOGLE_API_KEY.")
    model = os.environ.get("GMINI_MODEL", "gemini-2.5-flash-lite")
    return ChatGoogleGenerativeAI(model=model, api_key=api_key, temperature=0.7)


def _call_llm(system: str, user: str, max_tokens: int = 2048) -> str:
    """Call LLM and return response text."""
    client = _get_client()
    messages = [SystemMessage(content=system), HumanMessage(content=user)]
    resp = client.invoke(messages)
    try:
        return resp.content.strip()
    except Exception:
        return str(resp).strip()


class SummarizerAgent:
    """
    Converts database query results into natural language responses.
    """

    SYSTEM_PROMPT = """
You are a data summarization expert. Your job is to convert structured database 
query results into clear, natural language answers.

Guidelines:
1. Be concise but informative
2. Use the original user query context to frame the answer
3. If there are many rows (>10), summarize the key findings rather than listing all
4. Include key metrics (counts, totals, averages) where relevant
5. Use natural language, not table format (unless the user specifically asked for it)
6. If no results found, clearly state this
7. Avoid showing technical SQL details

Tone: Friendly, informative, helpful.
"""

    def __init__(self):
        pass

    def summarize(
        self,
        user_query: str,
        sql_result: Dict[str, Any],
        sql_query: Optional[str] = None,
    ) -> str:
        """
        Convert SQL result to natural language.
        
        Args:
            user_query: Original user question
            sql_result: Result dict with 'columns', 'data' (rows)
            sql_query: Optional SQL query for reference
            
        Returns:
            Natural language summary
        """
        # Format SQL result for LLM
        columns = sql_result.get("columns", [])
        rows = sql_result.get("data", [])

        if not rows:
            return f"No results found for your query: {user_query}"

        # Create table representation for LLM
        table_text = self._format_table(columns, rows)

        user_msg = f"""
User Question: {user_query}

Database Query Result:
{table_text}

Please provide a natural language summary of these results. Be concise and focus on answering the user's question.
"""

        if sql_query:
            user_msg += f"\n\n(Generated SQL: {sql_query})"

        try:
            return _call_llm(self.SYSTEM_PROMPT, user_msg)
        except Exception as e:
            return f"I found {len(rows)} result(s), but encountered an error summarizing: {str(e)}"

    def _format_table(self, columns: List[str], rows: List[List[Any]]) -> str:
        """Format table for LLM consumption."""
        if not columns:
            return f"{len(rows)} rows (no column information)"

        # Limit to first 20 rows to avoid token overflow
        display_rows = rows[:20]

        lines = []
        lines.append("| " + " | ".join(f"{c:20}" for c in columns) + " |")
        lines.append("|" + "|-".join("-" * 22 for _ in columns) + "|")

        for row in display_rows:
            lines.append("| " + " | ".join(f"{str(v):20}" for v in row) + " |")

        if len(rows) > 20:
            lines.append(f"\n... and {len(rows) - 20} more rows")

        return "\n".join(lines)


class DirectLLMResponder:
    """
    Generates direct LLM responses for non-database queries.
    """

    SYSTEM_PROMPT = """
You are a helpful, knowledgeable assistant. Answer the user's question 
directly and concisely. Be friendly and informative.
"""

    def respond(self, query: str) -> str:
        """
        Generate a response to a non-database query.
        
        Args:
            query: User's question
            
        Returns:
            LLM response
        """
        try:
            return _call_llm(self.SYSTEM_PROMPT, query)
        except Exception as e:
            return f"I encountered an error processing your request: {str(e)}"


class FallbackResponder:
    """
    Generates fallback responses when the system cannot process a query.
    """

    @staticmethod
    def respond(reason: Optional[str] = None) -> str:
        """
        Generate a fallback response.
        
        Args:
            reason: Optional explanation of why the query was rejected
            
        Returns:
            Fallback response
        """
        if reason:
            return (
                f"I'm sorry, I couldn't process your request because: {reason}\n"
                f"Please try rephrasing your question or ask about the database directly."
            )
        return (
            "I'm sorry, I couldn't process your request. "
            "Please try rephrasing your question and try again."
        )


def summarize_result(
    user_query: str,
    sql_result: Dict[str, Any],
    sql_query: Optional[str] = None,
) -> str:
    """
    Convenience function to summarize SQL results.
    
    Args:
        user_query: Original user question
        sql_result: Result dict with 'columns' and 'data'
        sql_query: Optional SQL query for reference
        
    Returns:
        Natural language summary
    """
    agent = SummarizerAgent()
    return agent.summarize(user_query, sql_result, sql_query)


def respond_direct(query: str) -> str:
    """
    Convenience function for non-DB queries.
    
    Args:
        query: User's question
        
    Returns:
        LLM response
    """
    responder = DirectLLMResponder()
    return responder.respond(query)


def respond_fallback(reason: Optional[str] = None) -> str:
    """
    Convenience function for fallback responses.
    
    Args:
        reason: Optional explanation
        
    Returns:
        Fallback response
    """
    return FallbackResponder.respond(reason)
