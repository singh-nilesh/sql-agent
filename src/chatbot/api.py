"""
main.py (FastAPI)
REST API for the conversational database chatbot.

Endpoints:
  POST /chat - Send a message and get response
  GET /chat/history - Retrieve chat history
  DELETE /chat/session - Clear a session
"""

import sys
from pathlib import Path
from typing import Optional, List, Dict, Any

from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel
import uvicorn

# Add parent directory to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from chatbot.storage import ChatStorage, init_storage
from chatbot.chat_router import ChatRouter
from src.sql_graph.vectorstore_graph import SQLofThoughtGraph, load_prompts, load_schema
from src.sql_graph.agents import SQLofThoughtAgents
from src.sql_graph.db_setup import DB_PATH
from src.sql_graph.vectorstore_graph import SchemaVectorStore

# ─────────────────────────────────────────────────────────────────────────────
# Pydantic Models
# ─────────────────────────────────────────────────────────────────────────────


class ChatMessage(BaseModel):
    """A single chat message."""

    role: str  # "user" or "assistant"
    content: str
    timestamp: Optional[str] = None


class ChatRequest(BaseModel):
    """Request to send a chat message."""

    user_id: str
    session_id: str
    message: str


class ChatResponse(BaseModel):
    """Response from chat endpoint."""

    user_id: str
    session_id: str
    message: str  # User's original message
    response: str  # Assistant's response
    type: str  # NON_DB, NEW_DB, CONTEXT_DB, REJECT, ERROR
    sql: Optional[str] = None
    columns: Optional[List[str]] = None
    data: Optional[List[Any]] = None
    reasoning: Optional[str] = None


class ChatHistory(BaseModel):
    """Chat history for a session."""

    user_id: str
    session_id: str
    messages: List[ChatMessage]
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class SessionInfo(BaseModel):
    """Information about clearing/deleting a session."""

    user_id: str
    session_id: str
    action: str  # "cleared" or "deleted"
    message: str


# ─────────────────────────────────────────────────────────────────────────────
# Global State
# ─────────────────────────────────────────────────────────────────────────────

_storage: Optional[ChatStorage] = None
_router: Optional[ChatRouter] = None


def init_app():
    """Initialize storage and router once."""
    global _storage, _router

    if _storage is None:
        print("[Init] Loading storage...")
        _storage = init_storage()

    if _router is None:
        print("[Init] Setting up database...")
        from src.sql_graph.db_setup import setup as setup_db

        setup_db()

        print("[Init] Loading schema and prompts...")
        schema = load_schema()
        prompts = load_prompts()

        print("[Init] Building FAISS vector index...")
        vs = SchemaVectorStore()
        vs.build_from_schema(schema)

        print("[Init] Initializing SQL agents...")
        agents = SQLofThoughtAgents(prompts)

        print("[Init] Assembling SQL-of-Thought pipeline...")
        graph = SQLofThoughtGraph(
            agents=agents,
            vector_store=vs,
            db_path=str(DB_PATH),
            prompts=prompts,
        )

        print("[Init] Setting up chat router...")
        _router = ChatRouter(storage=_storage, sql_engine=graph)

    return _storage, _router


# ─────────────────────────────────────────────────────────────────────────────
# FastAPI App
# ─────────────────────────────────────────────────────────────────────────────

app = FastAPI(
    title="SQL-of-Thought Chatbot API",
    description="Multi-user conversational chatbot with database access",
    version="1.0.0",
)


@app.on_event("startup")
async def startup_event():
    """Initialize app on startup."""
    print("\n" + "=" * 60)
    print("  SQL-of-Thought Chatbot API Starting...")
    print("=" * 60)
    try:
        init_app()
        print("✓ Application initialized successfully!")
        print("=" * 60 + "\n")
    except Exception as e:
        print(f"✗ Initialization failed: {e}")
        import traceback

        traceback.print_exc()
        raise


@app.get("/")
async def root():
    """Health check endpoint."""
    return {
        "status": "ok",
        "service": "SQL-of-Thought Chatbot API",
        "endpoints": {
            "chat": "POST /chat",
            "history": "GET /chat/history",
            "clear": "DELETE /chat/session",
            "docs": "GET /docs",
        },
    }


# ─────────────────────────────────────────────────────────────────────────────
# Chat Endpoints
# ─────────────────────────────────────────────────────────────────────────────


@app.post("/chat", response_model=ChatResponse)
async def send_message(request: ChatRequest):
    """
    Send a message and get a response.

    Args:
        user_id: User identifier
        session_id: Session identifier
        message: User's message

    Returns:
        ChatResponse with assistant's response and metadata
    """
    storage, router = init_app()

    try:
        # Validate inputs
        if not request.user_id or not request.session_id or not request.message:
            raise HTTPException(status_code=400, detail="Missing required fields")

        if len(request.message.strip()) == 0:
            raise HTTPException(status_code=400, detail="Message cannot be empty")

        # Route the query
        route_result = router.route(
            user_id=request.user_id,
            session_id=request.session_id,
            query=request.message,
        )

        # Extract response
        response_text = route_result.get("response", "")
        query_type = route_result.get("type", "ERROR")

        # Store messages in history
        storage.append_message(
            user_id=request.user_id,
            session_id=request.session_id,
            role="user",
            content=request.message,
            metadata={"triage_type": query_type},
        )

        storage.append_message(
            user_id=request.user_id,
            session_id=request.session_id,
            role="assistant",
            content=response_text,
            metadata={"type": query_type, "sql": route_result.get("sql")},
        )

        # Build response
        return ChatResponse(
            user_id=request.user_id,
            session_id=request.session_id,
            message=request.message,
            response=response_text,
            type=query_type,
            sql=route_result.get("sql"),
            columns=route_result.get("columns"),
            data=route_result.get("data"),
            reasoning=route_result.get("reasoning"),
        )

    except HTTPException:
        raise
    except Exception as e:
        print(f"[ERROR] Chat endpoint failed: {e}")
        import traceback

        traceback.print_exc()
        raise HTTPException(
            status_code=500,
            detail=f"Internal server error: {str(e)}",
        )


@app.get("/chat/history", response_model=ChatHistory)
async def get_history(
    user_id: str = Query(..., description="User identifier"),
    session_id: str = Query(..., description="Session identifier"),
    limit: Optional[int] = Query(None, description="Limit number of messages"),
):
    """
    Retrieve chat history for a session.

    Args:
        user_id: User identifier
        session_id: Session identifier
        limit: Optional limit on number of messages

    Returns:
        ChatHistory with all messages in the session
    """
    storage, _ = init_app()

    try:
        if not user_id or not session_id:
            raise HTTPException(status_code=400, detail="Missing user_id or session_id")

        session = storage.get_chat(user_id, session_id)
        if not session:
            raise HTTPException(
                status_code=404, detail="Session not found"
            )

        messages = session.get("messages", [])
        if limit and len(messages) > limit:
            messages = messages[-limit:]

        # Convert to Pydantic models
        chat_messages = [
            ChatMessage(
                role=msg.get("role", "unknown"),
                content=msg.get("content", ""),
                timestamp=msg.get("timestamp"),
            )
            for msg in messages
        ]

        return ChatHistory(
            user_id=user_id,
            session_id=session_id,
            messages=chat_messages,
            created_at=session.get("created_at"),
            updated_at=session.get("updated_at"),
        )

    except HTTPException:
        raise
    except Exception as e:
        print(f"[ERROR] History endpoint failed: {e}")
        raise HTTPException(
            status_code=500,
            detail=f"Internal server error: {str(e)}",
        )


@app.delete("/chat/session", response_model=SessionInfo)
async def clear_session(
    user_id: str = Query(..., description="User identifier"),
    session_id: str = Query(..., description="Session identifier"),
    action: str = Query("clear", description="'clear' to clear messages or 'delete' to delete session"),
):
    """
    Clear messages from a session or delete the entire session.

    Args:
        user_id: User identifier
        session_id: Session identifier
        action: "clear" to clear messages or "delete" to delete session

    Returns:
        SessionInfo with confirmation
    """
    storage, _ = init_app()

    try:
        if not user_id or not session_id:
            raise HTTPException(status_code=400, detail="Missing user_id or session_id")

        if action == "delete":
            success = storage.delete_session(user_id, session_id)
            if not success:
                raise HTTPException(status_code=404, detail="Session not found")
            return SessionInfo(
                user_id=user_id,
                session_id=session_id,
                action="deleted",
                message=f"Session {session_id} deleted successfully",
            )
        else:  # action == "clear"
            success = storage.clear_session(user_id, session_id)
            if not success:
                raise HTTPException(status_code=404, detail="Session not found")
            return SessionInfo(
                user_id=user_id,
                session_id=session_id,
                action="cleared",
                message=f"Messages cleared from session {session_id}",
            )

    except HTTPException:
        raise
    except Exception as e:
        print(f"[ERROR] Session endpoint failed: {e}")
        raise HTTPException(
            status_code=500,
            detail=f"Internal server error: {str(e)}",
        )


# ─────────────────────────────────────────────────────────────────────────────
# Run
# ─────────────────────────────────────────────────────────────────────────────


if __name__ == "__main__":
    import os

    host = os.getenv("HOST", "0.0.0.0")
    port = int(os.getenv("PORT", "8000"))
    reload = os.getenv("RELOAD", "true").lower() == "true"

    print(f"\n[Start] Server running on http://{host}:{port}")
    print(f"[Start] API docs at http://{host}:{port}/docs\n")

    uvicorn.run(app, host=host, port=port, reload=reload)
