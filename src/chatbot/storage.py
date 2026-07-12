"""
storage.py
Chat history storage management using TinyDB.

Provides persistent storage for multi-turn conversations with
per-user, per-session isolation.
"""

import os
from pathlib import Path
from datetime import datetime
from typing import Dict, List, Optional, Any

from tinydb import TinyDB, Query

# Database file path
CHAT_DB_PATH = Path(__file__).parent / "chat_db.json"


class ChatStorage:
    """Manages chat history using TinyDB."""

    def __init__(self, db_path: str = str(CHAT_DB_PATH)):
        """
        Initialize chat storage.

        Args:
            db_path: Path to TinyDB database file
        """
        self.db_path = db_path
        self.db = TinyDB(db_path)
        
        # Create tables
        self.sessions = self.db.table("sessions")
        self.messages = self.db.table("messages")

    def get_chat(self, user_id: str, session_id: str) -> Optional[Dict[str, Any]]:
        """
        Get chat session with all messages.

        Args:
            user_id: User identifier
            session_id: Session identifier

        Returns:
            Session data with messages or None if not found
        """
        Session = Query()
        session_data = self.sessions.get(
            (Session.user_id == user_id) & (Session.session_id == session_id)
        )

        if not session_data:
            return None

        # Get messages for this session
        Message = Query()
        session_messages = self.messages.search(
            (Message.user_id == user_id) & (Message.session_id == session_id)
        )

        return {
            "user_id": user_id,
            "session_id": session_id,
            "messages": session_messages,
            "created_at": session_data.get("created_at"),
            "updated_at": session_data.get("updated_at"),
        }

    def get_chat_history(
        self,
        user_id: str,
        session_id: str,
        limit: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """
        Get chat history for a session.

        Args:
            user_id: User identifier
            session_id: Session identifier
            limit: Limit number of messages (None = all)

        Returns:
            List of messages
        """
        Message = Query()
        messages = self.messages.search(
            (Message.user_id == user_id) & (Message.session_id == session_id)
        )

        if limit and len(messages) > limit:
            messages = messages[-limit:]

        return messages

    def append_message(
        self,
        user_id: str,
        session_id: str,
        role: str,
        content: str,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        """
        Append a message to a session.

        Args:
            user_id: User identifier
            session_id: Session identifier
            role: Message role ("user" or "assistant")
            content: Message content
            metadata: Optional metadata (type, sql, etc.)
        """
        # Ensure session exists
        self._ensure_session(user_id, session_id)

        # Add message
        message = {
            "user_id": user_id,
            "session_id": session_id,
            "role": role,
            "content": content,
            "timestamp": datetime.utcnow().isoformat(),
            "metadata": metadata or {},
        }

        self.messages.insert(message)

        # Update session updated_at
        Session = Query()
        self.sessions.update(
            {"updated_at": datetime.utcnow().isoformat()},
            (Session.user_id == user_id) & (Session.session_id == session_id),
        )

    def clear_session(self, user_id: str, session_id: str) -> bool:
        """
        Clear all messages from a session.

        Args:
            user_id: User identifier
            session_id: Session identifier

        Returns:
            True if successful, False if session not found
        """
        Session = Query()
        session_exists = self.sessions.get(
            (Session.user_id == user_id) & (Session.session_id == session_id)
        )

        if not session_exists:
            return False

        # Delete all messages in this session
        Message = Query()
        self.messages.remove(
            (Message.user_id == user_id) & (Message.session_id == session_id)
        )

        # Update session
        self.sessions.update(
            {"updated_at": datetime.utcnow().isoformat()},
            (Session.user_id == user_id) & (Session.session_id == session_id),
        )

        return True

    def delete_session(self, user_id: str, session_id: str) -> bool:
        """
        Delete an entire session.

        Args:
            user_id: User identifier
            session_id: Session identifier

        Returns:
            True if successful, False if session not found
        """
        Session = Query()
        session_exists = self.sessions.get(
            (Session.user_id == user_id) & (Session.session_id == session_id)
        )

        if not session_exists:
            return False

        # Delete session
        self.sessions.remove(
            (Session.user_id == user_id) & (Session.session_id == session_id)
        )

        # Delete all messages in this session
        Message = Query()
        self.messages.remove(
            (Message.user_id == user_id) & (Message.session_id == session_id)
        )

        return True

    def save_chat(
        self,
        user_id: str,
        session_id: str,
        messages: List[Dict[str, Any]],
    ) -> None:
        """
        Save chat messages (for bulk operations).

        Args:
            user_id: User identifier
            session_id: Session identifier
            messages: List of message dictionaries
        """
        # Ensure session exists
        self._ensure_session(user_id, session_id)

        # Add all messages
        for msg in messages:
            self.messages.insert(
                {
                    "user_id": user_id,
                    "session_id": session_id,
                    **msg,
                }
            )

        # Update session
        Session = Query()
        self.sessions.update(
            {"updated_at": datetime.utcnow().isoformat()},
            (Session.user_id == user_id) & (Session.session_id == session_id),
        )

    def _ensure_session(self, user_id: str, session_id: str) -> None:
        """
        Ensure session exists (create if not).

        Args:
            user_id: User identifier
            session_id: Session identifier
        """
        Session = Query()
        session_exists = self.sessions.get(
            (Session.user_id == user_id) & (Session.session_id == session_id)
        )

        if not session_exists:
            now = datetime.utcnow().isoformat()
            self.sessions.insert(
                {
                    "user_id": user_id,
                    "session_id": session_id,
                    "created_at": now,
                    "updated_at": now,
                }
            )

    def close(self) -> None:
        """Close database connection."""
        self.db.close()


# Global storage instance
_storage: Optional[ChatStorage] = None


def init_storage(db_path: str = str(CHAT_DB_PATH)) -> ChatStorage:
    """
    Initialize global storage instance.

    Args:
        db_path: Path to database file

    Returns:
        ChatStorage instance
    """
    global _storage

    if _storage is None:
        _storage = ChatStorage(db_path)

    return _storage


def get_storage() -> ChatStorage:
    """
    Get global storage instance.

    Returns:
        ChatStorage instance (initializes if needed)
    """
    global _storage

    if _storage is None:
        _storage = init_storage()

    return _storage
