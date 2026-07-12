"""
chat_router.py
Routes queries to appropriate handlers based on triage classification.
"""

import sys
from pathlib import Path
from typing import Dict, Any, Optional

# Add parent directory to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent))

from chatbot.triage_agent import triage_query
from chatbot.context_extractor import extract_context, format_context
from chatbot.summarizer_agent import (
    summarize_result,
    respond_direct,
    respond_fallback,
)
from chatbot.storage import ChatStorage


class ChatRouter:
    """
    Routes user queries to appropriate handlers.
    """

    def __init__(self, storage: ChatStorage, schema: Dict, sql_engine: Optional[Any] = None):
        """
        Initialize router.
        
        Args:
            storage: ChatStorage instance for history management
            sql_engine: SQLofThoughtGraph instance for DB queries
        """
        self.storage = storage
        self.sql_engine = sql_engine
        self.schema = schema

    def route(
        self,
        user_id: str,
        session_id: str,
        query: str,
    ) -> Dict[str, Any]:
        """
        Route a query to appropriate handler.
        
        Args:
            user_id: User identifier
            session_id: Session identifier
            query: User's query string
            
        Returns:
            {
                "type": "NON_DB | NEW_DB | CONTEXT_DB | REJECT",
                "response": "assistant response",
                "sql": "SQL query if applicable",
                "data": "raw database result if applicable",
                "reasoning": "explanation of routing decision"
            }
        """
        # Get recent chat history
        history = self.storage.get_chat_history(user_id, session_id, limit=5)
        history_str = self._format_history(history)

        # Triage the query
        triage = triage_query(query, recent_history=history_str)
        query_type = triage.get("type", "NEW_DB")
        processed_query = triage.get("query", query)

        # Route based on type
        try:
            if query_type == "NON_DB":
                return self._handle_non_db(query, triage)

            elif query_type == "NEW_DB":
                return self._handle_new_db(processed_query, query, triage)

            elif query_type == "CONTEXT_DB":
                return self._handle_context_db(
                    processed_query, query, history_str, triage
                )

            elif query_type == "REJECT":
                return self._handle_reject(query, triage)

            else:
                # Unknown type, default to NON_DB
                return self._handle_non_db(query, triage)

        except Exception as e:
            return {
                "type": "ERROR",
                "response": respond_fallback(str(e)),
                "error": str(e),
                "reasoning": "Query processing failed",
            }

    def _handle_non_db(self, query: str, triage: Dict) -> Dict[str, Any]:
        """Handle non-database queries using direct LLM."""
        response = respond_direct(query)
        return {
            "type": "NON_DB",
            "response": response,
            "reasoning": triage.get("reasoning", "Query does not require database access"),
        }

    def _handle_new_db(
        self, processed_query: str, original_query: str, triage: Dict
    ) -> Dict[str, Any]:
        """Handle new database queries without context."""
        if not self.sql_engine:
            return {
                "type": "ERROR",
                "response": respond_fallback("SQL engine not available"),
                "reasoning": "SQL engine not configured",
            }

        try:
            # Run SQL engine
            result = self.sql_engine.run(question=processed_query,schema=self.schema)

            # Format result
            sql_query = result.get("sql", "")
            data = result.get("data", [])
            columns = result.get("columns", [])

            # Summarize result
            sql_result = {"columns": columns, "data": data}
            response = summarize_result(original_query, sql_result, sql_query)

            return {
                "type": "NEW_DB",
                "response": response,
                "sql": sql_query,
                "data": data,
                "columns": columns,
                "reasoning": triage.get("reasoning", "Database query executed"),
            }

        except Exception as e:
            return {
                "type": "ERROR",
                "response": respond_fallback(f"Database query failed: {str(e)}"),
                "error": str(e),
                "reasoning": "SQL execution error",
            }

    def _handle_context_db(
        self,
        processed_query: str,
        original_query: str,
        history_str: str,
        triage: Dict,
    ) -> Dict[str, Any]:
        """Handle context-aware database queries."""
        if not self.sql_engine:
            return {
                "type": "ERROR",
                "response": respond_fallback("SQL engine not available"),
                "reasoning": "SQL engine not configured",
            }

        try:
            # Extract context from history
            extracted = extract_context(history_str, original_query)
            context_str = format_context(extracted)

            # Run SQL engine with context
            result = self.sql_engine.run(
                question=processed_query, context=context_str,
                schema=self.schema
            )

            # Format result
            sql_query = result.get("sql", "")
            data = result.get("data", [])
            columns = result.get("columns", [])

            # Summarize result
            sql_result = {"columns": columns, "data": data}
            response = summarize_result(original_query, sql_result, sql_query)

            return {
                "type": "CONTEXT_DB",
                "response": response,
                "sql": sql_query,
                "data": data,
                "columns": columns,
                "context": context_str,
                "reasoning": triage.get("reasoning", "Context-aware database query executed"),
            }

        except Exception as e:
            return {
                "type": "ERROR",
                "response": respond_fallback(f"Context-aware query failed: {str(e)}"),
                "error": str(e),
                "reasoning": "Context extraction or SQL execution error",
            }

    def _handle_reject(self, query: str, triage: Dict) -> Dict[str, Any]:
        """Handle rejected queries."""
        reason = triage.get("reasoning", "Query cannot be safely processed")
        response = respond_fallback(reason)
        return {
            "type": "REJECT",
            "response": response,
            "reasoning": reason,
        }

    @staticmethod
    def _format_history(history: list) -> str:
        """Format chat history for context."""
        if not history:
            return ""

        lines = []
        for msg in history:
            role = msg.get("role", "unknown").capitalize()
            content = msg.get("content", "")
            lines.append(f"{role}: {content}")

        return "\n".join(lines)
