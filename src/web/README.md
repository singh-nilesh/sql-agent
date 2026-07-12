# SQL-of-Thought Web Chatbot

A modern Flask-based web application for conversational database queries using the SQL-of-Thought engine. Features a responsive UI built with Bulma CSS framework and background task processing for long-running SQL queries.

## 🎯 Features

- **Modern Web UI**: Clean, responsive chat interface with Bulma CSS
- **Background Task Processing**: Handles long-running SQL queries without freezing the UI
- **Real-time Updates**: Polling mechanism for task status updates
- **Chat History**: Persistent session-based chat history
- **Loading Indicators**: Visual feedback during query processing with elapsed time
- **Query Metadata**: Displays query type, generated SQL, columns, and reasoning
- **Mobile Responsive**: Works seamlessly on desktop, tablet, and mobile devices
- **Multi-user Support**: Independent sessions for each user

## 📁 Structure

```
web/
├── app.py                 # Flask application and backend logic
├── __init__.py           # Package initialization
├── templates/
│   └── index.html        # Main chat UI
└── static/
    ├── css/
    │   └── style.css     # Custom Bulma-based styling
    └── js/
        └── chat.js       # Frontend chat logic
```

## 🚀 Quick Start

### Prerequisites

- Python 3.8+
- All dependencies from `../requirements.txt`
- Flask and werkzeug packages

### Installation

1. Install dependencies:

```bash
cd /home/dk/codebase/sql-of-thought
pip install -r requirements.txt
```

2. Set up environment:

```bash
export FLASK_APP=web/app.py
export FLASK_ENV=development
export FLASK_HOST=0.0.0.0
export FLASK_PORT=5000
export SECRET_KEY="your-secret-key-here"
export GMINI_API_KEY="your-google-api-key"
```

3. Run the server:

```bash
python web/app.py
```

4. Open browser:

```
http://localhost:5000
```

## 🏗️ Architecture

### Backend (Flask)

**app.py** contains:

1. **Flask Application** (`create_app()`)
   - Configuration management
   - Session handling
   - Request/response processing

2. **Background Task Manager** (`BackgroundTaskManager`)
   - Simple queue-based task processing
   - No external dependencies (no Celery needed)
   - Worker thread for background tasks
   - Task status tracking and polling

3. **Initialization** (`init_chatbot()`)
   - Lazy initialization of SQL-of-Thought pipeline
   - Schema loading and vector store building
   - Chat storage setup

4. **Routes**
   - `GET /` - Main chat page
   - `POST /api/chat` - Send message (returns 202 with task_id)
   - `GET /api/task/<task_id>` - Poll task status
   - `GET /api/chat/history` - Get session history
   - `DELETE /api/chat/session` - Clear/delete session
   - `GET /api/status` - Server status

### Frontend (Vanilla JavaScript)

**chat.js** contains:

1. **ChatManager** class
   - Handles all UI interactions
   - Manages message display and formatting
   - Implements polling for background tasks
   - Manages session state

2. **Core Features**
   - `sendMessage()` - Submit user message
   - `pollTaskResult()` - Poll for task completion
   - `addUserMessage()` - Display user messages
   - `addAssistantMessage()` - Display AI responses with metadata
   - `clearChat()` - Clear chat history
   - `loadChatHistory()` - Load previous messages

3. **UI Updates**
   - Real-time message display
   - Loading indicators with elapsed time
   - Error messages
   - Metadata display (SQL, columns, type, etc.)

### Styling (Bulma + Custom CSS)

**style.css** features:

- Responsive card-based layout
- Animated message bubbles
- Custom scrollbar styling
- Loading spinner animation
- Color-coded message types
- SQL code block formatting
- Mobile-first responsive design
- Smooth transitions and animations

## 💬 User Interaction Flow

```
User Types Message
         ↓
[Send Button Click] → Disable inputs, show user message
         ↓
POST /api/chat → Get task_id (202 Accepted)
         ↓
Show Loading Message with Spinner
         ↓
Poll /api/task/<task_id> every 1 second
         ├─ Display elapsed time in loading message
         ├─ Update UI every second with progress
         ↓
Task Status Changes to "completed" or "failed"
         ↓
Remove Loading Message
         ↓
Display Assistant Response with Metadata
         ↓
Save to History (automatic)
         ↓
Re-enable Inputs
```

## 🔄 Background Task System

The `BackgroundTaskManager` provides a simple alternative to Celery:

### How It Works

1. **Task Submission**
   ```python
   task_id = task_manager.submit_task(task_func)
   ```

2. **Worker Thread**
   - Runs continuously in background
   - Processes tasks from queue
   - Updates task status
   - Handles errors gracefully

3. **Task States**
   - `queued` → Task waiting in queue
   - `processing` → Task currently executing
   - `completed` → Task finished successfully
   - `failed` → Task failed with error

4. **Polling**
   - Frontend polls `/api/task/<task_id>` every 1 second
   - Updates loading message with elapsed time
   - Displays result when complete

### Benefits

- ✅ No external task queue needed
- ✅ Simple and lightweight
- ✅ Suitable for modest workloads
- ✅ Perfect for development and small deployments
- ⚠️ Not suitable for high-concurrency or distributed systems

## 🎨 UI Features

### Chat Messages

- **User Messages**: Right-aligned with gradient background
- **Assistant Messages**: Left-aligned with white background
- **Loading State**: Animated spinner with elapsed time
- **Error Messages**: Red background with warning icon

### Message Metadata

When displaying database responses:

```
Query Type: [Badge] (NON_DB, NEW_DB, CONTEXT_DB, REJECT, ERROR)
SQL: [Code Block] with syntax highlighting
Fields: List of returned columns
Rows: Number of returned records
Reason: Explanation of query classification
```

### Interactive Elements

- **Send Button**: Submit queries (disabled while loading)
- **Message Input**: Clear, focused input with help text
- **Clear Button**: Reset chat history with confirmation
- **Session Display**: Shows active session ID

## 📱 Responsive Design

Tested breakpoints:

- **Desktop** (>768px): 6-column layout, optimal sizing
- **Tablet** (768px): 9-column layout, adjusted spacing
- **Mobile** (<768px): Full-width layout, touch-friendly buttons

## 🔐 Security

- **Session Management**: Flask sessions for user isolation
- **CSRF Protection**: Automatic CSRF tokens in forms
- **Input Validation**: All inputs sanitized before processing
- **Error Handling**: Safe error messages without exposing internals

## 🛠️ Configuration

### Environment Variables

```bash
FLASK_APP=web/app.py          # Flask app entry point
FLASK_ENV=development          # development or production
FLASK_HOST=0.0.0.0            # Bind address
FLASK_PORT=5000               # Port number
SECRET_KEY=...                # Session secret key
GMINI_API_KEY=...             # Google Gemini API key
GMINI_MODEL=gemini-2.5-flash  # LLM model to use
```

## 📝 API Endpoints

### Chat

**POST /api/chat**

Submit a message for processing.

```bash
curl -X POST http://localhost:5000/api/chat \
  -H "Content-Type: application/json" \
  -d '{"message": "Show me customers from India"}'
```

Response (202 Accepted):

```json
{
  "status": "processing",
  "task_id": "uuid-string",
  "message": "Request is being processed"
}
```

### Task Status

**GET /api/task/<task_id>**

Get current task status and result.

```bash
curl http://localhost:5000/api/task/uuid-string
```

### History

**GET /api/chat/history**

Get chat history for current session.

```bash
curl http://localhost:5000/api/chat/history?limit=10
```

### Clear Session

**DELETE /api/chat/session**

Clear or delete current session.

```bash
curl -X DELETE "http://localhost:5000/api/chat/session?action=clear"
```

## 🚀 Deployment

### Development

```bash
python web/app.py
```

### Production with Gunicorn

```bash
pip install gunicorn
gunicorn -w 4 -b 0.0.0.0:8000 "web.app:app"
```

### Docker

```dockerfile
FROM python:3.10-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt && pip install gunicorn
COPY . .
CMD ["gunicorn", "-w", "4", "-b", "0.0.0.0:8000", "web.app:app"]
```

## 🐛 Troubleshooting

### Server Won't Start

```bash
# Check Python version
python --version  # Need 3.8+

# Check port availability
lsof -i :5000  # See what's using port 5000

# Check dependencies
pip list | grep -E "flask|werkzeug"
```

### Chat Not Loading History

- Check browser console for JavaScript errors
- Verify `/api/chat/history` endpoint is working
- Check `chat_db.json` exists in chatbot directory

### Long Queries Timing Out

- Default timeout is 5 minutes (300 seconds)
- Increase in `chat.js` `pollTaskResult()` maxAttempts
- Check SQL query performance in main CLI

## 📄 License

This code is part of the SQL-of-Thought project.
