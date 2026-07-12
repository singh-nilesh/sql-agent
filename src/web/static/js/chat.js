// chat.js - Frontend chat functionality

/**
 * ChatManager - Handles all chat interactions
 */
class ChatManager {
    constructor() {
        this.messagesContainer = document.getElementById('chat-messages');
        this.messageInput = document.getElementById('message-input');
        this.sendBtn = document.getElementById('send-btn');
        this.clearBtn = document.getElementById('clear-btn');
        this.loadingModal = document.getElementById('loading-modal');
        this.loadingMsg = document.getElementById('loading-msg');
        this.sessionIdEl = document.getElementById('session-id');
        
        this.isLoading = false;
        this.sessionId = null;
        this.taskCheckInterval = null;
        
        this.init();
    }
    
    /**
     * Initialize chat manager
     */
    init() {
        this.setupEventListeners();
        this.loadChatHistory();
        this.startStatusCheck();
    }
    
    /**
     * Setup event listeners
     */
    setupEventListeners() {
        this.sendBtn.addEventListener('click', () => this.sendMessage());
        this.messageInput.addEventListener('keypress', (e) => {
            if (e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault();
                this.sendMessage();
            }
        });
        this.clearBtn.addEventListener('click', () => this.clearChat());
    }
    
    /**
     * Load chat history from server
     */
    async loadChatHistory() {
        try {
            const response = await fetch('/api/chat/history');
            const data = await response.json();
            
            if (data.messages && data.messages.length > 0) {
                this.messagesContainer.innerHTML = '';
                data.messages.forEach(msg => this.addMessageToUI(msg));
                this.scrollToBottom();
            }
            
            // Update session ID
            if (data.session_id) {
                this.sessionId = data.session_id;
                this.updateSessionDisplay();
            }
        } catch (error) {
            console.error('Error loading chat history:', error);
        }
    }
    
    /**
     * Update session ID display
     */
    updateSessionDisplay() {
        if (this.sessionIdEl && this.sessionId) {
            this.sessionIdEl.textContent = this.sessionId.substring(0, 12) + '...';
            this.sessionIdEl.title = this.sessionId;
        }
    }
    
    /**
     * Send a message
     */
    async sendMessage() {
        const message = this.messageInput.value.trim();
        
        if (!message) {
            this.messageInput.focus();
            return;
        }
        
        if (this.isLoading) {
            return;
        }
        
        try {
            this.isLoading = true;
            this.sendBtn.disabled = true;
            this.messageInput.disabled = true;
            
            // Clear input
            this.messageInput.value = '';
            
            // Add user message to UI
            this.addUserMessage(message);
            this.scrollToBottom();
            
            // Show loading indicator
            const loadingMsgEl = this.addLoadingMessage();
            
            // Send to server
            const response = await fetch('/api/chat', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                },
                body: JSON.stringify({ message })
            });
            
            const result = await response.json();
            
            if (response.status === 202 && result.task_id) {
                // Long-running task - poll for result
                this.pollTaskResult(result.task_id, loadingMsgEl);
            } else if (response.ok && !result.error) {
                // Immediate response
                this.removeLoadingMessage(loadingMsgEl);
                this.addAssistantMessage(result);
                this.scrollToBottom();
            } else {
                // Error
                this.removeLoadingMessage(loadingMsgEl);
                this.addErrorMessage(result.error || 'Failed to get response');
            }
        } catch (error) {
            console.error('Error sending message:', error);
            this.addErrorMessage('Network error: ' + error.message);
        } finally {
            this.isLoading = false;
            this.sendBtn.disabled = false;
            this.messageInput.disabled = false;
            this.messageInput.focus();
        }
    }
    
    /**
     * Poll for task result
     */
    async pollTaskResult(taskId, loadingMsgEl) {
        const maxAttempts = 300; // 5 minutes with 1-second intervals
        let attempts = 0;
        
        const poll = async () => {
            try {
                const response = await fetch(`/api/task/${taskId}`);
                const task = await response.json();
                
                if (task.status === 'completed') {
                    this.removeLoadingMessage(loadingMsgEl);
                    if (task.result && !task.result.error) {
                        this.addAssistantMessage(task.result);
                    } else {
                        this.addErrorMessage(task.result?.error || 'Request failed');
                    }
                    this.scrollToBottom();
                    return true;
                } else if (task.status === 'failed') {
                    this.removeLoadingMessage(loadingMsgEl);
                    this.addErrorMessage(task.error || 'Task failed');
                    this.scrollToBottom();
                    return true;
                } else if (task.status === 'processing') {
                    // Update loading message
                    if (loadingMsgEl) {
                        const timeDiff = new Date() - new Date(task.started_at);
                        const seconds = Math.floor(timeDiff / 1000);
                        this.updateLoadingMessage(loadingMsgEl, 
                            `Processing your query... (${seconds}s)`);
                    }
                }
                
                return false;
            } catch (error) {
                console.error('Error polling task:', error);
                return false;
            }
        };
        
        const pollInterval = setInterval(async () => {
            attempts++;
            const isComplete = await poll();
            
            if (isComplete || attempts >= maxAttempts) {
                clearInterval(pollInterval);
                if (attempts >= maxAttempts) {
                    this.removeLoadingMessage(loadingMsgEl);
                    this.addErrorMessage('Request timeout - the query took too long to process');
                    this.scrollToBottom();
                }
            }
        }, 1000);
    }
    
    /**
     * Add user message to UI
     */
    addUserMessage(text) {
        const messageEl = document.createElement('div');
        messageEl.className = 'message user';
        
        const bubble = document.createElement('div');
        bubble.className = 'message-bubble';
        bubble.textContent = text;
        
        const timestamp = this.formatTime(new Date());
        const timeEl = document.createElement('div');
        timeEl.className = 'message-timestamp';
        timeEl.textContent = timestamp;
        
        messageEl.appendChild(bubble);
        messageEl.appendChild(timeEl);
        
        this.messagesContainer.appendChild(messageEl);
    }
    
    /**
     * Add assistant message to UI with metadata
     */
    addAssistantMessage(data) {
        const messageEl = document.createElement('div');
        messageEl.className = 'message assistant';
        
        const bubble = document.createElement('div');
        bubble.className = 'message-bubble';
        
        // Main response text
        const textEl = document.createElement('div');
        textEl.textContent = data.response || 'No response';
        bubble.appendChild(textEl);
        
        // Metadata
        if (data.type) {
            const metadata = document.createElement('div');
            metadata.className = 'message-metadata';
            
            // Query type badge
            const typeItem = document.createElement('div');
            typeItem.className = 'metadata-item';
            const typeBadge = document.createElement('span');
            typeBadge.className = `metadata-badge type-${data.type.toLowerCase()}`;
            typeBadge.textContent = data.type;
            typeItem.appendChild(document.createElement('strong').appendChild(
                document.createTextNode('Type: ')
            ) || document.createElement('strong'));
            typeItem.lastChild.textContent = 'Type: ';
            typeItem.appendChild(typeBadge);
            metadata.appendChild(typeItem);
            
            // SQL if available
            if (data.sql) {
                const sqlItem = document.createElement('div');
                sqlItem.className = 'metadata-item';
                const sqlLabel = document.createElement('strong');
                sqlLabel.textContent = 'SQL:';
                sqlItem.appendChild(sqlLabel);
                const sqlCode = document.createElement('div');
                sqlCode.className = 'sql-block';
                sqlCode.textContent = data.sql;
                sqlCode.style.margin = '8px 0';
                sqlItem.appendChild(sqlCode);
                metadata.appendChild(sqlItem);
            }
            
            // Columns info
            if (data.columns && data.columns.length > 0) {
                const colsItem = document.createElement('div');
                colsItem.className = 'metadata-item';
                const colsLabel = document.createElement('strong');
                colsLabel.textContent = 'Fields:';
                colsItem.appendChild(colsLabel);
                const colsText = document.createElement('span');
                colsText.textContent = data.columns.join(', ');
                colsItem.appendChild(colsText);
                metadata.appendChild(colsItem);
            }
            
            // Row count
            if (data.data && data.data.length > 0) {
                const rowsItem = document.createElement('div');
                rowsItem.className = 'metadata-item';
                const rowsLabel = document.createElement('strong');
                rowsLabel.textContent = 'Rows:';
                rowsItem.appendChild(rowsLabel);
                const rowsText = document.createElement('span');
                rowsText.textContent = data.data.length;
                rowsItem.appendChild(rowsText);
                metadata.appendChild(rowsItem);
            }
            
            // Reasoning
            if (data.reasoning) {
                const reasonItem = document.createElement('div');
                reasonItem.className = 'metadata-item';
                const reasonLabel = document.createElement('strong');
                reasonLabel.textContent = 'Reason:';
                reasonItem.appendChild(reasonLabel);
                const reasonText = document.createElement('span');
                reasonText.textContent = data.reasoning;
                reasonItem.appendChild(reasonText);
                metadata.appendChild(reasonItem);
            }
            
            bubble.appendChild(metadata);
        }
        
        const timestamp = this.formatTime(new Date());
        const timeEl = document.createElement('div');
        timeEl.className = 'message-timestamp';
        timeEl.textContent = timestamp;
        
        messageEl.appendChild(bubble);
        messageEl.appendChild(timeEl);
        
        this.messagesContainer.appendChild(messageEl);
    }
    
    /**
     * Add error message
     */
    addErrorMessage(text) {
        const messageEl = document.createElement('div');
        messageEl.className = 'message assistant';
        
        const bubble = document.createElement('div');
        bubble.className = 'message-bubble';
        bubble.style.background = '#fee2e2';
        bubble.style.color = '#991b1b';
        bubble.style.borderColor = '#fecaca';
        
        const textEl = document.createElement('div');
        const iconEl = document.createElement('span');
        iconEl.innerHTML = '<i class="fas fa-exclamation-circle"></i> ';
        const errorText = document.createTextNode(text);
        textEl.appendChild(iconEl);
        textEl.appendChild(errorText);
        bubble.appendChild(textEl);
        
        const timestamp = this.formatTime(new Date());
        const timeEl = document.createElement('div');
        timeEl.className = 'message-timestamp';
        timeEl.textContent = timestamp;
        
        messageEl.appendChild(bubble);
        messageEl.appendChild(timeEl);
        
        this.messagesContainer.appendChild(messageEl);
    }
    
    /**
     * Add loading message
     */
    addLoadingMessage() {
        const messageEl = document.createElement('div');
        messageEl.className = 'message assistant';
        
        const bubble = document.createElement('div');
        bubble.className = 'message-bubble';
        bubble.style.display = 'flex';
        bubble.style.alignItems = 'center';
        bubble.style.gap = '8px';
        
        const spinner = document.createElement('span');
        spinner.className = 'loader';
        spinner.style.width = '20px';
        spinner.style.height = '20px';
        spinner.style.borderWidth = '2px';
        
        const text = document.createElement('span');
        text.textContent = 'Processing...';
        text.id = 'loading-text';
        
        bubble.appendChild(spinner);
        bubble.appendChild(text);
        messageEl.appendChild(bubble);
        
        this.messagesContainer.appendChild(messageEl);
        return messageEl;
    }
    
    /**
     * Update loading message
     */
    updateLoadingMessage(messageEl, text) {
        const textEl = messageEl.querySelector('#loading-text');
        if (textEl) {
            textEl.textContent = text;
        }
    }
    
    /**
     * Remove loading message
     */
    removeLoadingMessage(messageEl) {
        if (messageEl && messageEl.parentNode) {
            messageEl.parentNode.removeChild(messageEl);
        }
    }
    
    /**
     * Add message from history
     */
    addMessageToUI(msg) {
        if (msg.role === 'user') {
            this.addUserMessage(msg.content);
        } else if (msg.role === 'assistant') {
            // Try to parse metadata if it's a JSON-like response
            const bubble = document.createElement('div');
            bubble.className = 'message assistant';
            
            const msgBubble = document.createElement('div');
            msgBubble.className = 'message-bubble';
            msgBubble.textContent = msg.content;
            
            const timestamp = this.formatTime(new Date(msg.timestamp));
            const timeEl = document.createElement('div');
            timeEl.className = 'message-timestamp';
            timeEl.textContent = timestamp;
            
            bubble.appendChild(msgBubble);
            bubble.appendChild(timeEl);
            
            this.messagesContainer.appendChild(bubble);
        }
    }
    
    /**
     * Clear chat
     */
    async clearChat() {
        if (!confirm('Are you sure you want to clear the chat history?')) {
            return;
        }
        
        try {
            const response = await fetch('/api/chat/session?action=clear', {
                method: 'DELETE'
            });
            
            if (response.ok) {
                this.messagesContainer.innerHTML = '';
                const emptyState = document.createElement('div');
                emptyState.className = 'has-text-centered';
                emptyState.style.padding = '40px 20px';
                emptyState.style.color = '#999';
                emptyState.innerHTML = `
                    <div class="mb-5">
                        <i class="fas fa-comments" style="font-size: 2.5em; color: #ddd;"></i>
                    </div>
                    <p class="is-size-5 has-text-weight-light">Chat cleared</p>
                    <p class="is-size-7 has-text-grey-light mt-2">Start a new conversation</p>
                `;
                this.messagesContainer.appendChild(emptyState);
                
                // Show notification
                this.showNotification('Chat history cleared', 'success');
            } else {
                this.showNotification('Failed to clear chat', 'error');
            }
        } catch (error) {
            console.error('Error clearing chat:', error);
            this.showNotification('Error clearing chat: ' + error.message, 'error');
        }
    }
    
    /**
     * Show notification
     */
    showNotification(message, type = 'info') {
        // Simple toast-like notification
        const notification = document.createElement('div');
        notification.className = `notification is-${type}`;
        notification.style.position = 'fixed';
        notification.style.bottom = '80px';
        notification.style.right = '20px';
        notification.style.zIndex = '999';
        notification.style.animation = 'slideIn 0.3s ease-out';
        notification.textContent = message;
        
        document.body.appendChild(notification);
        
        setTimeout(() => {
            notification.style.animation = 'slideOut 0.3s ease-in';
            setTimeout(() => {
                notification.remove();
            }, 300);
        }, 3000);
    }
    
    /**
     * Format time
     */
    formatTime(date) {
        const hours = String(date.getHours()).padStart(2, '0');
        const minutes = String(date.getMinutes()).padStart(2, '0');
        return `${hours}:${minutes}`;
    }
    
    /**
     * Scroll to bottom of messages
     */
    scrollToBottom() {
        setTimeout(() => {
            this.messagesContainer.scrollTop = this.messagesContainer.scrollHeight;
        }, 0);
    }
    
    /**
     * Start status check
     */
    startStatusCheck() {
        // Periodically check server status
        setInterval(() => {
            fetch('/api/status')
                .catch(err => {
                    console.log('Server unreachable');
                });
        }, 30000); // Every 30 seconds
    }
}

/**
 * Initialize when DOM is ready
 */
document.addEventListener('DOMContentLoaded', () => {
    console.log('Initializing SQL-of-Thought Chatbot...');
    window.chatManager = new ChatManager();
});
