# SQL-of-Thought Conversational Chatbot API

A FastAPI-based conversational chatbot that allows users to interact with their database using natural language. Combines SQL-of-Thought pipeline with intelligent query routing and context-aware responses.

## 🎯 Features

- **Multi-turn conversations**: Full chat history per user/session
- **Intent classification**: Automatically routes queries (NON_DB, NEW_DB, CONTEXT_DB, REJECT)
- **Context awareness**: Extracts relevant context from conversation history
- **Natural language responses**: Converts SQL results to human-readable summaries
- **Multi-user isolation**: Independent sessions per user
- **REST API**: Simple HTTP endpoints for integration
- **Persistent storage**: TinyDB-based chat history

## 📋 Architecture

### Core Components

1. **Storage Layer** (`storage.py`)
   - TinyDB-based chat history management
   - Functions: `get_chat()`, `save_chat()`, `append_message()`, `get_chat_history()`
   - Per-user, per-session isolation

2. **Triage Agent** (`triage_agent.py`)
   - Classifies incoming queries into categories:
     - **NON_DB**: General knowledge (no DB needed)
     - **NEW_DB**: DB queries without context
     - **CONTEXT_DB**: DB queries that need conversation context
     - **REJECT**: Unsafe/invalid queries
   - Uses LLM for classification

3. **Context Extractor** (`context_extractor.py`)
   - Extracts relevant entities and filters from chat history
   - Formats context for SQL engine
   - Handles implicit references ("them", "it", etc.)

4. **Summarizer Agent** (`summarizer_agent.py`)
   - Converts SQL results to natural language
   - Handles non-DB queries directly
   - Provides fallback responses

5. **Chat Router** (`chat_router.py`)
   - Routes queries to appropriate handlers
   - Orchestrates triage → extraction → execution → summarization

6. **FastAPI Application** (`main.py`)
   - REST API server with endpoints:
     - `POST /chat` - Send message and get response
     - `GET /chat/history` - Retrieve chat history
     - `DELETE /chat/session` - Clear or delete session
     - `GET /` - Health check

## 🚀 Quick Start

### 1. Install Dependencies

```bash
cd /home/dk/codebase/sql-of-thought
pip install -r requirements.txt
```

Required packages:
- `fastapi` - REST framework
- `uvicorn` - ASGI server
- `tinydb` - Document database
- `pydantic` - Data validation
- `langchain-google-genai` - LLM integration
- `numpy` - Numerical computing
- `faiss-cpu` - Vector search

### 2. Environment Setup

Set your Google API key:

```bash
export GMINI_API_KEY="your-api-key"
# or
export GOOGLE_API_KEY="your-api-key"
```

Optional:
```bash
export GMINI_MODEL="gemini-2.5-flash-lite"  # default
export PORT=8000                             # default
export HOST="0.0.0.0"                        # default
export RELOAD="true"                         # auto-reload on code changes
```

### 3. Run the Server

```bash
python chatbot/main.py
```

Server starts at `http://localhost:8000`
- API docs: `http://localhost:8000/docs`
- ReDoc: `http://localhost:8000/redoc`

## 📡 API Usage

### Send a Message

**Endpoint**: `POST /chat`

```bash
curl -X POST "http://localhost:8000/chat" \
  -H "Content-Type: application/json" \
  -d '{
    "user_id": "user123",
    "session_id": "session456",
    "message": "Show me customers from India"
  }'
```

**Response**:

```json
{
  "user_id": "user123",
  "session_id": "session456",
  "message": "Show me customers from India",
  "response": "Here are the customers from India: Alice Johnson, Bob Smith, and Eva Garcia.",
  "type": "NEW_DB",
  "sql": "SELECT * FROM customers WHERE country = 'India'",
  "columns": ["customer_id", "first_name", "last_name", "email", "city", "country"],
  "data": [[1001, "Alice", "Johnson", "alice@example.com", "Mumbai", "India"]],
  "reasoning": "Database query executed successfully"
}
```

### Get Chat History

**Endpoint**: `GET /chat/history`

```bash
curl "http://localhost:8000/chat/history?user_id=user123&session_id=session456&limit=10"
```

**Response**:

```json
{
  "user_id": "user123",
  "session_id": "session456",
  "messages": [
    {
      "role": "user",
      "content": "Show me customers from India",
      "timestamp": "2024-03-19T10:30:00"
    },
    {
      "role": "assistant",
      "content": "Here are the customers from India...",
      "timestamp": "2024-03-19T10:30:05"
    }
  ],
  "created_at": "2024-03-19T10:25:00",
  "updated_at": "2024-03-19T10:30:05"
}
```

### Clear or Delete Session

**Endpoint**: `DELETE /chat/session`

```bash
# Clear messages from session
curl -X DELETE "http://localhost:8000/chat/session?user_id=user123&session_id=session456&action=clear"

# Delete entire session
curl -X DELETE "http://localhost:8000/chat/session?user_id=user123&session_id=session456&action=delete"
```

## 🔄 Query Flow

```
User Message
    ↓
[Triage Agent] → Classify query type (NON_DB, NEW_DB, CONTEXT_DB, REJECT)
    ↓
[Chat Router] → Route to handler
    ├─ NON_DB → [Direct LLM Responder]
    ├─ NEW_DB → [SQL Engine] → [Summarizer]
    ├─ CONTEXT_DB → [Context Extractor] → [SQL Engine] → [Summarizer]
    └─ REJECT → [Fallback Responder]
    ↓
[Storage] → Save user message & response to history
    ↓
Return Response to User
```

## 📦 Database Schema

### Chat Session (TinyDB)

```json
{
  "user_id": "string",
  "session_id": "string",
  "messages": [
    {
      "role": "user|assistant",
      "content": "text",
      "timestamp": "ISO8601",
      "metadata": {}
    }
  ],
  "metadata": {},
  "created_at": "ISO8601",
  "updated_at": "ISO8601"
}
```

## 🧪 Example Queries

### Non-DB Query
```
User: "What is the capital of France?"
→ Type: NON_DB
→ Response: Direct LLM response
```

### New Database Query
```
User: "Show me all customers from India"
→ Type: NEW_DB
→ Response: SQL-of-Thought executes query, returns structured results
```

### Context-Aware Query
```
Conversation:
  User: "List premium customers"
  Assistant: [Returns list]
  User: "How many orders did they place?"
  → Type: CONTEXT_DB
  → Context: Previous "premium customers"
  → Response: SQL executed with context
```

### Rejected Query
```
User: "Delete all orders"
→ Type: REJECT
→ Response: "I cannot perform destructive operations on the database"
```

## 🔧 Configuration

### Triage Thresholds

Edit `chatbot/triage_agent.py` to adjust classification:

```python
# Default confidence threshold
if result["confidence"] < 0.5:
    # Handle low confidence
```

### History Limits

Edit `chatbot/storage.py` to change history retention:

```python
# Default: keep last 5 messages for context
history = self.storage.get_chat_history(user_id, session_id, limit=5)
```

### LLM Model

Change the default model in environment:

```bash
export GMINI_MODEL="gemini-2.5-pro"  # Use different model
```

## 📊 Logging & Debugging

### Enable Verbose Logging

```bash
export VERBOSE=1
python chatbot/main.py
```

### Check Chat Database

```bash
# TinyDB stores in JSON format
cat chatbot/chat_db.json
```

## ⚙️ Advanced Usage

### Python API

```python
from chatbot import ChatRouter, init_storage
from vectorstore_graph import SQLofThoughtGraph

# Initialize
storage = init_storage()
router = ChatRouter(storage, sql_engine)

# Route a query
result = router.route(
    user_id="user123",
    session_id="session456",
    query="Show me top products"
)

print(result["response"])
```

### Custom Prompts

Edit prompts in `prompts.json` to customize agent behavior:

```json
{
  "triage_agent": {
    "system": "...",
    "user": "..."
  }
}
```

## 🚨 Error Handling

The API handles errors gracefully:

- **Missing fields**: Returns 400 Bad Request
- **Session not found**: Returns 404 Not Found
- **Internal errors**: Returns 500 with error message
- **Query failures**: Returns fallback response

Example error response:

```json
{
  "detail": "Internal server error: Database connection failed"
}
```

## 📝 File Structure

```
chatbot/
├── __init__.py          # Package initialization
├── main.py              # FastAPI application
├── storage.py           # TinyDB chat storage
├── triage_agent.py      # Query classification
├── context_extractor.py # Context extraction
├── summarizer_agent.py  # Result summarization
├── chat_router.py       # Request routing
├── chat_db.json         # Chat history database (created at runtime)
├── notes.md             # Original project plan
└── README.md            # This file
```

## 🔐 Security Notes

1. **SQL Injection**: SQL-of-Thought uses structured generation, not string interpolation
2. **Triage Filtering**: REJECT type filters unsafe operations
3. **User Isolation**: Each user/session is independent
4. **API Keys**: Store GMINI_API_KEY securely (use environment variables)

## 🧑‍💼 Production Deployment

### Using Gunicorn

```bash
pip install gunicorn
gunicorn -w 4 -k uvicorn.workers.UvicornWorker chatbot.main:app --bind 0.0.0.0:8000
```

### Docker

```dockerfile
FROM python:3.10-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY . .
CMD ["python", "chatbot/main.py"]
```

### Database Migration

Switch from TinyDB to persistent database:

```python
# Edit storage.py to use PostgreSQL instead
from sqlalchemy import create_engine
# ... implement PostgreSQL backend
```

## 🐛 Troubleshooting

### LLM API Error
```
RuntimeError: Google API key not found
→ Set GMINI_API_KEY environment variable
```

### Database Lock Error
```
TinyDB is locked
→ Close other instances or delete chat_db.json.lock
```

### Import Errors
```
ModuleNotFoundError: No module named 'fastapi'
→ pip install -r requirements.txt
```

## 📞 Support

For issues or questions:
1. Check API docs: `http://localhost:8000/docs`
2. Review logs with `VERBOSE=1`
3. Test with `curl` before integrating
4. Check `chat_db.json` for stored history

## 📚 Related Files

- SQL-of-Thought pipeline: `../agents.py`
- Vector store: `../vectorstore_graph.py`
- Database setup: `../db_setup.py`
- Schema definition: `../schema.json`
- Prompts: `../prompts.json`
