README: Conversational Database Chatbot using SQL-of-Thought + FastAPI + TinyDB

## ✅ IMPLEMENTATION COMPLETE

This document describes the fully implemented chatbot system. See below for API usage and architecture details.

1. Project Overview

You are building a multi-user conversational chatbot that allows users to interact with their database using natural language.

The system combines:

A SQL-of-Thought pipeline (already implemented) for structured query generation and execution

A chat orchestration layer for handling conversation, intent, and context

A lightweight storage system (TinyDB) for maintaining chat history per user/session

A FastAPI backend to expose chat endpoints

2. System Goal

Convert user natural language into:

Either a direct response (non-DB)

Or a database query (via SQL-of-Thought)

While supporting:

Multi-turn conversations

Context-aware queries

Multi-user isolation

3. Core Components
3.1 SQL-of-Thought Engine (Already Built)

This is your execution engine.

Interface:

result = obj.run(query, context=None)

Behavior:

Takes natural language query (+ optional context)

Runs through state machine:

schema_linker

subproblem decomposition

query planning

SQL generation

execution

correction loop

Returns:

{
    "sql": "...",
    "data": [...],  # rows
    "columns": [...]
}
3.2 Chatbot Layer (To Be Built)

This layer wraps the SQL engine and manages:

intent detection

context extraction

routing

response generation

3.3 Storage Layer (TinyDB)

Use TinyDB JSON storage for chat history.

Structure:

{
  "user_id": "string",
  "session_id": "string",
  "messages": [
    {"role": "user", "content": "..."},
    {"role": "assistant", "content": "..."}
  ],
  "created_at": "...",
  "updated_at": "..."
}
3.4 API Layer (FastAPI)

Expose endpoints for:

sending messages

retrieving chat history

4. End-to-End Flow

User sends message via API

System loads chat history from TinyDB

Triage Agent classifies query

Router decides execution path:

NON_DB → direct LLM response

NEW_DB → SQL-of-Thought(query)

CONTEXT_DB → SQL-of-Thought(query, context)

REJECT → fallback response

SQL results are summarized

Response is returned to user

Chat history is updated in TinyDB

5. Step-by-Step Implementation
Step 1: Setup TinyDB Storage

Create a TinyDB instance (e.g., chat_db.json)

Implement helper functions:

get_chat(user_id, session_id)
save_chat(user_id, session_id, messages)
append_message(user_id, session_id, message)
Step 2: Define Chat Schema

Each message:

{
  "role": "user" | "assistant",
  "content": "text"
}
Step 3: Build Triage Agent

Purpose: Classify incoming query

Input:

user query

recent chat history

Output (STRICT JSON):

{
  "type": "NON_DB | NEW_DB | CONTEXT_DB | REJECT",
  "query": "processed query",
  "context": "optional context"
}
Step 4: Build Context Extractor (for CONTEXT_DB)

Extract relevant info from chat history.

Output:

{
  "query": "...",
  "context": "..."
}
Step 5: Build Router Logic
if type == "NON_DB":
    response = llm(query)

elif type == "NEW_DB":
    result = sql_engine.run(query)

elif type == "CONTEXT_DB":
    result = sql_engine.run(query, context)

elif type == "REJECT":
    response = fallback
Step 6: Build Summarizer Agent

Input:

original query

SQL result

Output:

clean natural language answer

Step 7: FastAPI Endpoints
POST /chat

Request:

{
  "user_id": "...",
  "session_id": "...",
  "message": "..."
}

Flow:

load chat history

run triage

route request

generate response

store messages

return response

GET /chat/history

Request:

{
  "user_id": "...",
  "session_id": "..."
}

Response:

full message list

Step 8: Chat History Handling

Store only last N messages (e.g., 5–10)

Avoid passing full history to SQL agents

Use history only for:

triage

context extraction

Step 9: Modify SQL-of-Thought Input

Update agents to accept optional context:

if context:
    prompt += f"\nContext:\n{context}"
Step 10: Error Handling

Handle:

invalid JSON from LLM

empty SQL results

execution errors

Fallback:

"Sorry, I couldn't process your request. Please try again."
6. Prompt Design Guidelines
Triage Prompt

enforce strict JSON output

define clear categories

include examples

Context Prompt

extract only relevant entities

avoid full conversation dump

Summarizer Prompt

convert table → insight

avoid raw data unless needed

7. Multi-User Handling

identify user via user_id

isolate sessions via session_id

each session has independent chat history

8. Constraints and Best Practices

Do NOT pass full chat to SQL agents

Always validate LLM JSON output

Keep SQL execution deterministic

Limit history size

Log all steps for debugging

9. Minimal Working Flow
User Query
→ Load History
→ Triage
→ Route
→ SQL Engine (if needed)
→ Summarize
→ Save Chat
→ Return Response
10. Future Enhancements

Redis instead of TinyDB

Streaming responses

Query/result caching

Role-based access control

UI chat interface

Final Objective

Build a system that behaves like:

A conversational assistant that understands user intent, remembers context, safely queries the database using SQL-of-Thought, and returns human-readable insights.