"""
Flask Web Application for SQL-of-Thought Chatbot

Endpoints:
  GET /                 - Render chat UI
  POST /api/chat        - Submit message (async with task_id)
  GET /api/task/<task_id> - Poll task status
  GET /api/chat/history - Get conversation history
  DELETE /api/chat/session - Clear/delete session
  GET /api/status       - Server health check
"""

import sys
import os
import uuid
import json
import threading
import queue
import time
from pathlib import Path
from datetime import datetime
from typing import Dict, Any, Optional, List
from enum import Enum

from flask import Flask, render_template, request, jsonify

# Add parent directory to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from chatbot.storage import ChatStorage, init_storage
from chatbot.chat_router import ChatRouter
from sql_graph.vectorstore_graph import SQLofThoughtGraph, load_prompts, load_schema
from sql_graph.agents import SQLofThoughtAgents
from sql_graph.db_setup import DB_PATH
from sql_graph.vectorstore_graph import SchemaVectorStore
from dotenv import load_dotenv
load_dotenv()

# ─────────────────────────────────────────────────────────────────────────────
# Configuration
# ─────────────────────────────────────────────────────────────────────────────

# Default hardcoded user
DEFAULT_USER_ID = "default-user"
DEFAULT_SESSION_ID = "default-session"

DB_PATH     = Path(os.getenv("src")) / "articacts"/ "ecommerce.db"
SCHEMA_PATH = Path(os.getenv("src")) / "articacts" / "schema.json"

class Config:
    """Flask configuration."""
    SECRET_KEY = os.getenv("SECRET_KEY", "change-this-in-production")
    MAX_CONTENT_LENGTH = 1024 * 1024  # 1MB max request size
    JSON_SORT_KEYS = False


# ─────────────────────────────────────────────────────────────────────────────
# Task Management System
# ─────────────────────────────────────────────────────────────────────────────

class TaskStatus(Enum):
    """Task lifecycle states."""
    QUEUED = "queued"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


class Task:
    """Represents a background task."""

    def __init__(self, task_id: str, task_func, args, kwargs):
        self.task_id = task_id
        self.task_func = task_func
        self.args = args
        self.kwargs = kwargs
        self.status = TaskStatus.QUEUED
        self.result = None
        self.error = None
        self.created_at = datetime.utcnow()
        self.started_at = None
        self.completed_at = None

    def to_dict(self) -> Dict[str, Any]:
        """Convert task to dictionary."""
        return {
            "task_id": self.task_id,
            "status": self.status.value,
            "result": self.result,
            "error": self.error,
            "created_at": self.created_at.isoformat(),
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "completed_at": self.completed_at.isoformat() if self.completed_at else None,
            "elapsed_time": (
                (self.completed_at or datetime.utcnow()) - self.created_at
            ).total_seconds(),
        }


class BackgroundTaskManager:
    """Manages background task execution without external dependencies."""

    def __init__(self, max_workers: int = 1):
        """
        Initialize task manager.

        Args:
            max_workers: Number of worker threads (default: 1)
        """
        self.task_queue: queue.Queue = queue.Queue()
        self.tasks: Dict[str, Task] = {}
        self.max_workers = max_workers
        self.workers = []
        self.running = True

        # Start worker threads
        for _ in range(max_workers):
            worker = threading.Thread(target=self._worker, daemon=True)
            worker.start()
            self.workers.append(worker)

    def _worker(self):
        """Worker thread that processes tasks from the queue."""
        while self.running:
            try:
                task = self.task_queue.get(timeout=1)
                if task is None:  # Shutdown signal
                    break

                task.status = TaskStatus.PROCESSING
                task.started_at = datetime.utcnow()

                try:
                    # Execute task
                    result = task.task_func(*task.args, **task.kwargs)
                    task.result = result
                    task.status = TaskStatus.COMPLETED
                except Exception as e:
                    print(f"[Task {task.task_id}] Error: {str(e)}")
                    task.error = str(e)
                    task.status = TaskStatus.FAILED

                task.completed_at = datetime.utcnow()

            except queue.Empty:
                continue
            except Exception as e:
                print(f"[Worker] Unexpected error: {e}")

    def submit_task(self, task_func, *args, **kwargs) -> str:
        """
        Submit a task for background execution.

        Args:
            task_func: Function to execute
            *args: Positional arguments
            **kwargs: Keyword arguments

        Returns:
            task_id: Unique task identifier
        """
        task_id = str(uuid.uuid4())
        task = Task(task_id, task_func, args, kwargs)
        self.tasks[task_id] = task
        self.task_queue.put(task)
        return task_id

    def get_task_status(self, task_id: str) -> Optional[Dict[str, Any]]:
        """
        Get status of a task.

        Args:
            task_id: Task identifier

        Returns:
            Task status dictionary or None if not found
        """
        if task_id not in self.tasks:
            return None
        return self.tasks[task_id].to_dict()

    def cleanup_old_tasks(self, older_than_seconds: int = 3600):
        """
        Clean up completed tasks older than specified time.

        Args:
            older_than_seconds: Remove tasks older than this many seconds
        """
        now = datetime.utcnow()
        to_remove = []

        for task_id, task in self.tasks.items():
            if task.status in [TaskStatus.COMPLETED, TaskStatus.FAILED]:
                age = (now - task.completed_at).total_seconds()
                if age > older_than_seconds:
                    to_remove.append(task_id)

        for task_id in to_remove:
            del self.tasks[task_id]

    def shutdown(self):
        """Shutdown task manager."""
        self.running = False
        for _ in range(self.max_workers):
            self.task_queue.put(None)
        for worker in self.workers:
            worker.join(timeout=5)


# ─────────────────────────────────────────────────────────────────────────────
# Flask Application
# ─────────────────────────────────────────────────────────────────────────────

def create_app(config: type = Config) -> Flask:
    """
    Create and configure Flask application.

    Args:
        config: Configuration class

    Returns:
        Configured Flask app
    """
    app = Flask(
        __name__,
        template_folder=os.path.join(os.path.dirname(__file__), "templates"),
        static_folder=os.path.join(os.path.dirname(__file__), "static"),
        static_url_path="/static",
    )
    app.config.from_object(config)
    return app


app = create_app()
task_manager = BackgroundTaskManager(max_workers=1)

# Global state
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
        from sql_graph.db_setup import setup as setup_db

        setup_db()

        print("[Init] Loading schema and prompts...")
        # Use environment-derived SCHEMA_PATH and a prompts path relative to the src dir.
        # This avoids hardcoded absolute paths that may not exist on other machines.
        schema = load_schema(SCHEMA_PATH)
        prompts_path = Path(os.getenv("src")) / "sql_graph" / "prompts.json"
        prompts = load_prompts(prompts_path)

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
        _router = ChatRouter(storage=_storage, schema=schema, sql_engine=graph)

    return _storage, _router


# ─────────────────────────────────────────────────────────────────────────────
# Helper Functions
# ─────────────────────────────────────────────────────────────────────────────


def _get_or_create_session_id() -> str:
    """Get default session ID."""
    return DEFAULT_SESSION_ID


def _get_user_id() -> str:
    """Get default user ID."""
    return DEFAULT_USER_ID


def _process_chat_message(
    user_id: str, session_id: str, message: str
) -> Dict[str, Any]:
    """
    Process a chat message.

    Args:
        user_id: User identifier
        session_id: Session identifier
        message: User message

    Returns:
        Response dictionary with metadata
    """
    storage, router = init_app()

    try:
        # Route the query
        route_result = router.route(user_id=user_id, session_id=session_id, query=message)

        response_text = route_result.get("response", "")
        query_type = route_result.get("type", "ERROR")

        # Store messages in history
        storage.append_message(
            user_id=user_id,
            session_id=session_id,
            role="user",
            content=message,
            metadata={"triage_type": query_type},
        )

        storage.append_message(
            user_id=user_id,
            session_id=session_id,
            role="assistant",
            content=response_text,
            metadata={"type": query_type, "sql": route_result.get("sql")},
        )

        # Build response
        return {
            "success": True,
            "user_id": user_id,
            "session_id": session_id,
            "message": message,
            "response": response_text,
            "type": query_type,
            "sql": route_result.get("sql"),
            "columns": route_result.get("columns"),
            "data": route_result.get("data"),
            "reasoning": route_result.get("reasoning"),
        }

    except Exception as e:
        print(f"[ERROR] Chat processing failed: {e}")
        import traceback

        traceback.print_exc()
        return {
            "success": False,
            "error": str(e),
            "type": "ERROR",
        }


# ─────────────────────────────────────────────────────────────────────────────
# Routes
# ─────────────────────────────────────────────────────────────────────────────


@app.route("/", methods=["GET"])
def index():
    """Render chat UI."""
    user_id = _get_user_id()
    session_id = _get_or_create_session_id()
    return render_template(
        "index.html", user_id=user_id, session_id=session_id
    )


@app.route("/api/chat", methods=["POST"])
def api_chat():
    """
    Submit a message for processing.

    Returns 202 Accepted with task_id for polling.
    """
    try:
        data = request.get_json()

        if not data or "message" not in data:
            return jsonify({"error": "Missing message"}), 400

        message = data.get("message", "").strip()
        if not message:
            return jsonify({"error": "Message cannot be empty"}), 400

        if len(message) > 2000:
            return jsonify({"error": "Message too long (max 2000 characters)"}), 400

        user_id = _get_user_id()
        session_id = _get_or_create_session_id()

        # Submit background task
        task_id = task_manager.submit_task(
            _process_chat_message, user_id, session_id, message
        )

        return (
            jsonify(
                {
                    "task_id": task_id,
                    "status": "queued",
                    "message": f"Processing message... Track status with task_id: {task_id}",
                }
            ),
            202,
        )

    except Exception as e:
        print(f"[ERROR] Chat endpoint failed: {e}")
        return jsonify({"error": str(e)}), 500


@app.route("/api/task/<task_id>", methods=["GET"])
def api_task_status(task_id: str):
    """Get status of a background task."""
    try:
        task_status = task_manager.get_task_status(task_id)

        if task_status is None:
            return jsonify({"error": "Task not found"}), 404

        return jsonify(task_status), 200

    except Exception as e:
        print(f"[ERROR] Task status endpoint failed: {e}")
        return jsonify({"error": str(e)}), 500


@app.route("/api/chat/history", methods=["GET"])
def api_chat_history():
    """Get chat history for current session."""
    try:
        user_id = request.args.get("user_id") or _get_user_id()
        session_id = request.args.get("session_id") or _get_or_create_session_id()
        limit = request.args.get("limit", type=int)

        if not user_id or not session_id:
            return jsonify({"error": "Missing user_id or session_id"}), 400

        storage, _ = init_app()
        session_data = storage.get_chat(user_id, session_id)

        if not session_data:
            return (
                jsonify(
                    {
                        "user_id": user_id,
                        "session_id": session_id,
                        "messages": [],
                        "created_at": None,
                        "updated_at": None,
                    }
                ),
                200,
            )

        messages = session_data.get("messages", [])
        if limit and len(messages) > limit:
            messages = messages[-limit:]

        return (
            jsonify(
                {
                    "user_id": user_id,
                    "session_id": session_id,
                    "messages": messages,
                    "created_at": session_data.get("created_at"),
                    "updated_at": session_data.get("updated_at"),
                }
            ),
            200,
        )

    except Exception as e:
        print(f"[ERROR] History endpoint failed: {e}")
        return jsonify({"error": str(e)}), 500


@app.route("/api/chat/session", methods=["DELETE"])
def api_delete_session():
    """Clear or delete a session."""
    try:
        user_id = request.args.get("user_id") or _get_user_id()
        session_id = request.args.get("session_id") or _get_or_create_session_id()
        action = request.args.get("action", "clear")

        if not user_id or not session_id:
            return jsonify({"error": "Missing user_id or session_id"}), 400

        if action not in ["clear", "delete"]:
            return jsonify({"error": "Invalid action (clear or delete)"}), 400

        storage, _ = init_app()

        if action == "delete":
            success = storage.delete_session(user_id, session_id)
            if not success:
                return jsonify({"error": "Session not found"}), 404

            return (
                jsonify(
                    {
                        "action": "deleted",
                        "message": f"Session {session_id} deleted successfully",
                    }
                ),
                200,
            )
        else:  # action == "clear"
            success = storage.clear_session(user_id, session_id)
            if not success:
                return jsonify({"error": "Session not found"}), 404

            return (
                jsonify(
                    {
                        "action": "cleared",
                        "message": f"Messages cleared from session {session_id}",
                    }
                ),
                200,
            )

    except Exception as e:
        print(f"[ERROR] Session endpoint failed: {e}")
        return jsonify({"error": str(e)}), 500


@app.route("/api/status", methods=["GET"])
def api_status():
    """Server health check."""
    try:
        storage, router = init_app()
        return (
            jsonify(
                {
                    "status": "ok",
                    "service": "SQL-of-Thought Chatbot",
                    "version": "1.0.0",
                    "timestamp": datetime.utcnow().isoformat(),
                    "tasks": {
                        "queued": sum(
                            1
                            for t in task_manager.tasks.values()
                            if t.status == TaskStatus.QUEUED
                        ),
                        "processing": sum(
                            1
                            for t in task_manager.tasks.values()
                            if t.status == TaskStatus.PROCESSING
                        ),
                        "completed": sum(
                            1
                            for t in task_manager.tasks.values()
                            if t.status == TaskStatus.COMPLETED
                        ),
                        "failed": sum(
                            1
                            for t in task_manager.tasks.values()
                            if t.status == TaskStatus.FAILED
                        ),
                    },
                }
            ),
            200,
        )

    except Exception as e:
        return (
            jsonify({"status": "error", "error": str(e)}),
            500,
        )


# ─────────────────────────────────────────────────────────────────────────────
# Error Handlers
# ─────────────────────────────────────────────────────────────────────────────


@app.errorhandler(404)
def not_found(error):
    """Handle 404 errors."""
    return jsonify({"error": "Not found"}), 404


@app.errorhandler(500)
def internal_error(error):
    """Handle 500 errors."""
    return jsonify({"error": "Internal server error"}), 500


@app.errorhandler(413)
def request_entity_too_large(error):
    """Handle request too large."""
    return jsonify({"error": "Request too large (max 1MB)"}), 413


# ─────────────────────────────────────────────────────────────────────────────
# Application Startup
# ─────────────────────────────────────────────────────────────────────────────

_app_initialized = False

def _initialize_app():
    """Initialize app on first request."""
    global _app_initialized
    
    if _app_initialized:
        return
    
    _app_initialized = True
    print("\n" + "=" * 60)
    print("  SQL-of-Thought Chatbot Web Starting...")
    print("=" * 60)
    try:
        init_app()
        print("✓ Application initialized successfully!")
        print("=" * 60 + "\n")
    except Exception as e:
        print(f"✗ Initialization failed: {e}")
        import traceback

        traceback.print_exc()


@app.before_request
def before_request_init():
    """Initialize app before first request."""
    _initialize_app()


# ─────────────────────────────────────────────────────────────────────────────
# Run
# ─────────────────────────────────────────────────────────────────────────────


if __name__ == "__main__":
    host = os.getenv("FLASK_HOST", "0.0.0.0")
    port = int(os.getenv("FLASK_PORT", "5000"))
    debug = os.getenv("FLASK_ENV", "development") == "development"

    print(f"\n[Start] Server running on http://{host}:{port}")
    print(f"[Start] Open http://localhost:{port} in your browser\n")

    try:
        app.run(host=host, port=port, debug=debug, use_reloader=False)
    finally:
        task_manager.shutdown()
