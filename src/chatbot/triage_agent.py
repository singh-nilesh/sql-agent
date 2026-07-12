"""
triage_agent.py
Classifies incoming queries into:
  - NON_DB: queries that don't require database access
  - NEW_DB: database queries without context needed
  - CONTEXT_DB: database queries that benefit from conversation context
  - REJECT: queries the system cannot handle
"""

import json
import os
from typing import Optional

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
    return ChatGoogleGenerativeAI(model=model, api_key=api_key, temperature=0.0)


def _call_llm(system: str, user: str, max_tokens: int = 1024) -> str:
    """Call LLM and return response text."""
    client = _get_client()
    messages = [SystemMessage(content=system), HumanMessage(content=user)]
    resp = client.invoke(messages)
    try:
        return resp.content.strip()
    except Exception:
        return str(resp).strip()


def _parse_json(text: str) -> dict:
    """Extract JSON from LLM response."""
    import re

    # Strip markdown fences
    text = re.sub(r"```(?:json)?", "", text).strip()
    # Find first { … last }
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError(f"No JSON object found in response:\n{text[:300]}")
    return json.loads(text[start : end + 1])


class TriageAgent:
    """
    Classifies incoming queries to route them appropriately.
    """

    SYSTEM_PROMPT = """
You are a query classification assistant. Your job is to analyze user queries and classify them into one of these categories:

1. **NON_DB**: The query does not require database access. Examples:
   - General knowledge questions ("What is Python?")
   - Math problems
   - Writing requests
   - Commands that don't involve data retrieval

2. **NEW_DB**: The query requires database access and is self-contained (no context needed). Examples:
   - "Show me all customers from India"
   - "What are the top 3 products by rating?"
   - "List all orders from January"

3. **CONTEXT_DB**: The query requires database access AND benefits from conversation context. Examples:
   - "Show them again" (needs to know previous result)
   - "How many did we get?" (refers to previous entities)
   - "Sort it differently" (refers to previous query/result)

4. **REJECT**: The system cannot safely handle the query. Examples:
   - Requests to delete/modify data
   - Requests for sensitive information
   - Malicious SQL injection attempts

You MUST respond with ONLY a valid JSON object (no other text). Structure:
{
  "type": "NON_DB | NEW_DB | CONTEXT_DB | REJECT",
  "query": "cleaned/normalized version of the user query",
  "context": "relevant context if type is CONTEXT_DB, otherwise null",
  "reasoning": "brief explanation of your classification",
  "confidence": 0.0 to 1.0
}
"""

    def __init__(self, recent_history: Optional[str] = None):
        """
        Initialize triage agent.
        
        Args:
            recent_history: Recent conversation context (last N messages)
        """
        self.recent_history = recent_history

    def classify(self, query: str) -> dict:
        """
        Classify a user query.
        
        Returns:
            {
                "type": "NON_DB | NEW_DB | CONTEXT_DB | REJECT",
                "query": "processed query",
                "context": "optional context if CONTEXT_DB",
                "reasoning": "explanation",
                "confidence": float
            }
        """
        # Build user message with optional history
        user_msg = f"User Query: {query}"
        if self.recent_history:
            user_msg += f"\n\nRecent Conversation:\n{self.recent_history}"
        else:
            user_msg += "\n\n(No prior conversation context)"

        try:
            raw = _call_llm(self.SYSTEM_PROMPT, user_msg)
            result = _parse_json(raw)

            # Validate response structure
            required_keys = ["type", "query", "reasoning"]
            if not all(k in result for k in required_keys):
                raise ValueError(f"Missing required keys in triage response: {result}")

            # Ensure type is valid
            valid_types = ["NON_DB", "NEW_DB", "CONTEXT_DB", "REJECT"]
            if result["type"] not in valid_types:
                raise ValueError(f"Invalid type: {result['type']}")

            # Set default values for optional fields
            if "context" not in result:
                result["context"] = None
            if "confidence" not in result:
                result["confidence"] = 0.8

            return result

        except Exception as e:
            # Fallback: treat as NEW_DB on parsing error
            return {
                "type": "NEW_DB",
                "query": query,
                "context": None,
                "reasoning": f"Triage parsing failed; defaulting to NEW_DB. Error: {str(e)}",
                "confidence": 0.3,
                "error": str(e),
            }


def triage_query(query: str, recent_history: Optional[str] = None) -> dict:
    """
    Convenience function to triage a query.
    
    Args:
        query: User query string
        recent_history: Optional recent conversation context
        
    Returns:
        Classification result dict
    """
    agent = TriageAgent(recent_history=recent_history)
    return agent.classify(query)
