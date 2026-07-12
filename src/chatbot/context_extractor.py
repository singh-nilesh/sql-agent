"""
context_extractor.py
Extracts relevant context from chat history for context-aware database queries.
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


class ContextExtractor:
    """
    Extracts relevant context from chat history for database queries.
    """

    SYSTEM_PROMPT = """
You are a context extraction assistant. Your job is to analyze the conversation history 
and the current query, then extract the most relevant context that would help generate 
a correct database query.

Focus on:
- Previously mentioned entities (e.g., customer names, product names, categories)
- Previously applied filters (e.g., "from India", "in stock")
- Previous results or aggregations that might be refined
- Implicit references like "them", "it", "those"

Respond ONLY with a valid JSON object:
{
  "relevant_entities": ["list of relevant entities from history"],
  "implicit_references": {
    "reference": "what it likely refers to",
    ...
  },
  "previous_filters": ["list of filters applied in previous queries"],
  "context_summary": "1-2 sentence summary of relevant context"
}
"""

    def __init__(self, chat_history: str):
        """
        Initialize context extractor.
        
        Args:
            chat_history: Recent conversation as formatted string
        """
        self.chat_history = chat_history

    def extract(self, current_query: str) -> dict:
        """
        Extract context from chat history relevant to current query.
        
        Returns:
            {
                "relevant_entities": [...],
                "implicit_references": {...},
                "previous_filters": [...],
                "context_summary": "..."
            }
        """
        user_msg = f"""
Chat History:
{self.chat_history}

Current Query: {current_query}

Extract relevant context from the history that helps understand the current query.
"""

        try:
            raw = _call_llm(self.SYSTEM_PROMPT, user_msg)
            result = _parse_json(raw)

            # Ensure required fields exist
            for key in ["relevant_entities", "implicit_references", "previous_filters", "context_summary"]:
                if key not in result:
                    if key == "relevant_entities" or key == "previous_filters":
                        result[key] = []
                    elif key == "implicit_references":
                        result[key] = {}
                    else:
                        result[key] = ""

            return result

        except Exception as e:
            # Return empty context on error
            return {
                "relevant_entities": [],
                "implicit_references": {},
                "previous_filters": [],
                "context_summary": f"Context extraction error: {str(e)}",
                "error": str(e),
            }


class ContextFormatter:
    """
    Formats extracted context into a string suitable for passing to SQL engine.
    """

    @staticmethod
    def format_context(extracted: dict) -> str:
        """
        Format extracted context as a string.
        
        Args:
            extracted: Output from ContextExtractor.extract()
            
        Returns:
            Formatted context string
        """
        lines = []

        # Add context summary
        summary = extracted.get("context_summary", "")
        if summary:
            lines.append(f"Context: {summary}")

        # Add relevant entities
        entities = extracted.get("relevant_entities", [])
        if entities:
            lines.append(f"Relevant entities: {', '.join(entities)}")

        # Add previous filters
        filters = extracted.get("previous_filters", [])
        if filters:
            lines.append(f"Previous filters: {', '.join(filters)}")

        # Add implicit references
        refs = extracted.get("implicit_references", {})
        if refs:
            ref_lines = [f"  • '{k}' refers to: {v}" for k, v in refs.items()]
            lines.append("Implicit references:\n" + "\n".join(ref_lines))

        return "\n".join(lines) if lines else ""


def extract_context(chat_history: str, current_query: str) -> dict:
    """
    Convenience function to extract context.
    
    Args:
        chat_history: Recent conversation as formatted string
        current_query: User's current query
        
    Returns:
        Extracted context dict
    """
    extractor = ContextExtractor(chat_history)
    return extractor.extract(current_query)


def format_context(extracted: dict) -> str:
    """
    Convenience function to format context.
    
    Args:
        extracted: Output from extract_context()
        
    Returns:
        Formatted context string
    """
    return ContextFormatter.format_context(extracted)
