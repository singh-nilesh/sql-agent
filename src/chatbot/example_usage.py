"""
example_usage.py
Example usage of the chatbot API without running the server.

Run:
    python chatbot/example_usage.py
"""

import sys
from pathlib import Path

# Add parent directory to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from chatbot.storage import ChatStorage, init_storage
from chatbot.chat_router import ChatRouter
from src.sql_graph.vectorstore_graph import SQLofThoughtGraph, load_prompts, load_schema, SchemaVectorStore
from src.sql_graph.agents import SQLofThoughtAgents
from src.sql_graph.db_setup import setup as setup_db, DB_PATH


def main():
    print("\n" + "=" * 70)
    print("  SQL-of-Thought Chatbot - Example Usage")
    print("=" * 70 + "\n")

    # Initialize
    print("[1] Setting up database...")
    setup_db()

    print("[2] Loading schema and prompts...")
    schema = load_schema()
    prompts = load_prompts()

    print("[3] Building vector store...")
    vs = SchemaVectorStore()
    vs.build_from_schema(schema)

    print("[4] Initializing SQL agents...")
    agents = SQLofThoughtAgents(prompts)

    print("[5] Setting up SQL-of-Thought pipeline...")
    graph = SQLofThoughtGraph(
        agents=agents,
        vector_store=vs,
        db_path=str(DB_PATH),
        prompts=prompts,
    )

    print("[6] Initializing chat storage...")
    storage = init_storage()

    print("[7] Setting up chat router...")
    router = ChatRouter(storage=storage, sql_engine=graph)

    print("\n" + "=" * 70)
    print("  Ready! Starting example conversations...")
    print("=" * 70 + "\n")

    # Example user and session
    user_id = "demo_user"
    session_id = "demo_session"

    # Example queries
    example_queries = [
        "What is Python?",  # NON_DB
        "Show me all customers from India",  # NEW_DB
        "How many of them are premium customers?",  # CONTEXT_DB
        "Delete all orders",  # REJECT
    ]

    for i, query in enumerate(example_queries, 1):
        print(f"\n{'─' * 70}")
        print(f"  Example {i}: {query}")
        print("─" * 70)

        try:
            # Route the query
            result = router.route(
                user_id=user_id,
                session_id=session_id,
                query=query,
            )

            # Display result
            query_type = result.get("type", "UNKNOWN")
            response = result.get("response", "No response")
            reasoning = result.get("reasoning", "")
            sql = result.get("sql")

            print(f"\n  Type: {query_type}")
            print(f"  Reasoning: {reasoning}")

            if sql:
                print(f"\n  SQL Generated:\n  {sql}")

            print(f"\n  Response:\n  {response}")

        except Exception as e:
            print(f"\n  ERROR: {e}")
            import traceback

            traceback.print_exc()

    # Display final chat history
    print(f"\n{'─' * 70}")
    print("  Chat History")
    print("─" * 70)

    history = storage.get_chat_history(user_id, session_id)
    for i, msg in enumerate(history, 1):
        role = msg.get("role", "unknown").upper()
        content = msg.get("content", "")
        timestamp = msg.get("timestamp", "")[:19]  # Remove milliseconds

        print(f"\n  [{i}] {role} ({timestamp})")
        print(f"      {content[:100]}{'...' if len(content) > 100 else ''}")

    print(f"\n\n  Total messages: {len(history)}")
    print(f"  Created: {storage.get_chat(user_id, session_id).get('created_at', '')[:19]}")
    print(f"  Updated: {storage.get_chat(user_id, session_id).get('updated_at', '')[:19]}")

    # Cleanup
    print(f"\n{'─' * 70}")
    print("  Cleanup")
    print("─" * 70)
    print(f"\n  Chat database: chatbot/chat_db.json")
    print(f"  User sessions: {len(storage.get_all_user_sessions(user_id))}")

    print("\n" + "=" * 70)
    print("  Example Complete!")
    print("=" * 70 + "\n")

    storage.close()


if __name__ == "__main__":
    main()
