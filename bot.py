import asyncio
import aiohttp
import logging
import os
import subprocess
from datetime import datetime
from telegram import Update
from telegram.ext import Application, CommandHandler, MessageHandler, filters, ContextTypes

# Enable logging
logging.basicConfig(format='%(asctime)s - %(name)s - %(levelname)s - %(message)s', level=logging.INFO)

# === CAU HINH ===
# Lay tu environment variables de bao mat
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "")
CLAUDE_API_URL = os.getenv("CLAUDE_API_URL", "https://proxy.micro-tech.com.vn/v1/messages")
CLAUDE_API_KEY = os.getenv("CLAUDE_API_KEY", "")
MODEL = os.getenv("MODEL", "claude-sonnet-4.5")

# Luu lich su chat va project path cho moi user
chat_histories = {}
user_projects = {}  # user_id -> project_path

# =============== TOOLS ===============

def tool_read_file(file_path: str, project_path: str) -> str:
    """Doc file trong project"""
    full_path = os.path.join(project_path, file_path) if not os.path.isabs(file_path) else file_path
    try:
        with open(full_path, 'r', encoding='utf-8') as f:
            content = f.read()
        lines = content.split('\n')
        numbered = '\n'.join([f"{i+1}: {line}" for i, line in enumerate(lines)])
        return f"File: {full_path}\n\n{numbered}"
    except Exception as e:
        return f"Error reading file: {str(e)}"

def tool_write_file(file_path: str, content: str, project_path: str) -> str:
    """Ghi file trong project"""
    full_path = os.path.join(project_path, file_path) if not os.path.isabs(file_path) else file_path
    try:
        os.makedirs(os.path.dirname(full_path), exist_ok=True)
        with open(full_path, 'w', encoding='utf-8') as f:
            f.write(content)
        return f"Successfully wrote to {full_path}"
    except Exception as e:
        return f"Error writing file: {str(e)}"

def tool_list_files(path: str, project_path: str) -> str:
    """List files trong thu muc"""
    full_path = os.path.join(project_path, path) if path and not os.path.isabs(path) else (path or project_path)
    try:
        items = os.listdir(full_path)
        result = []
        for item in sorted(items):
            item_path = os.path.join(full_path, item)
            if os.path.isdir(item_path):
                result.append(f"{item}/")
            else:
                result.append(item)
        return f"Contents of {full_path}:\n" + '\n'.join(result)
    except Exception as e:
        return f"Error listing directory: {str(e)}"

def tool_run_command(command: str, project_path: str) -> str:
    """Chay command trong project"""
    try:
        result = subprocess.run(
            command,
            shell=True,
            cwd=project_path,
            capture_output=True,
            text=True,
            timeout=60
        )
        output = result.stdout + result.stderr
        return f"Command: {command}\nExit code: {result.returncode}\n\n{output[:3000]}"
    except subprocess.TimeoutExpired:
        return "Command timed out after 60 seconds"
    except Exception as e:
        return f"Error running command: {str(e)}"

def tool_search_files(pattern: str, project_path: str) -> str:
    """Tim file theo pattern"""
    import glob
    try:
        matches = glob.glob(os.path.join(project_path, '**', pattern), recursive=True)
        if matches:
            return f"Found {len(matches)} files:\n" + '\n'.join(matches[:50])
        return f"No files matching '{pattern}'"
    except Exception as e:
        return f"Error searching: {str(e)}"

def tool_edit_file(file_path: str, old_string: str, new_string: str, project_path: str) -> str:
    """Sua file: thay the old_string bang new_string"""
    full_path = os.path.join(project_path, file_path) if not os.path.isabs(file_path) else file_path
    try:
        with open(full_path, 'r', encoding='utf-8') as f:
            content = f.read()
        if old_string not in content:
            return f"Error: oldString not found in {full_path}"
        if content.count(old_string) > 1:
            return f"Error: Found multiple matches for oldString. Provide more context."
        new_content = content.replace(old_string, new_string, 1)
        with open(full_path, 'w', encoding='utf-8') as f:
            f.write(new_content)
        return f"Successfully edited {full_path}"
    except Exception as e:
        return f"Error editing file: {str(e)}"

# =============== TOOL DEFINITIONS FOR CLAUDE ===============

TOOLS = [
    {
        "name": "read_file",
        "description": "Read content of a file in the project. Returns numbered lines.",
        "input_schema": {
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "Path to the file (relative to project root)"}
            },
            "required": ["file_path"]
        }
    },
    {
        "name": "write_file",
        "description": "Write content to a file. Creates directories if needed.",
        "input_schema": {
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "Path to the file"},
                "content": {"type": "string", "description": "Content to write"}
            },
            "required": ["file_path", "content"]
        }
    },
    {
        "name": "edit_file",
        "description": "Edit a file by replacing old_string with new_string.",
        "input_schema": {
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "Path to the file"},
                "old_string": {"type": "string", "description": "Text to replace"},
                "new_string": {"type": "string", "description": "New text"}
            },
            "required": ["file_path", "old_string", "new_string"]
        }
    },
    {
        "name": "list_files",
        "description": "List files and directories in a path.",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Directory path (relative to project root, empty for root)"}
            },
            "required": []
        }
    },
    {
        "name": "search_files",
        "description": "Search for files matching a glob pattern (e.g., '*.py', '**/*.js').",
        "input_schema": {
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "Glob pattern to match"}
            },
            "required": ["pattern"]
        }
    },
    {
        "name": "run_command",
        "description": "Run a shell command in the project directory.",
        "input_schema": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "Command to run"}
            },
            "required": ["command"]
        }
    }
]

def execute_tool(tool_name: str, tool_input: dict, project_path: str) -> str:
    """Thuc thi tool va tra ve ket qua"""
    if tool_name == "read_file":
        return tool_read_file(tool_input.get("file_path", ""), project_path)
    elif tool_name == "write_file":
        return tool_write_file(tool_input.get("file_path", ""), tool_input.get("content", ""), project_path)
    elif tool_name == "edit_file":
        return tool_edit_file(
            tool_input.get("file_path", ""),
            tool_input.get("old_string", ""),
            tool_input.get("new_string", ""),
            project_path
        )
    elif tool_name == "list_files":
        return tool_list_files(tool_input.get("path", ""), project_path)
    elif tool_name == "search_files":
        return tool_search_files(tool_input.get("pattern", ""), project_path)
    elif tool_name == "run_command":
        return tool_run_command(tool_input.get("command", ""), project_path)
    return f"Unknown tool: {tool_name}"

# =============== CLAUDE API ===============

def get_system_prompt(project_path: str = None):
    """Tao system prompt"""
    now = datetime.now()
    weekdays = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    date_str = f"{weekdays[now.weekday()]} {now.strftime('%b %d %Y')}"
    
    base = f"""You are Claude, an AI coding assistant. Today is {date_str}.
You have access to tools to read, write, edit files and run commands.
Always respond in the same language as the user."""
    
    if project_path:
        base += f"\n\nCurrent project directory: {project_path}"
    
    return base

async def call_claude_with_tools(user_id: int, message: str, project_path: str = None) -> str:
    """Goi Claude API voi tools"""
    
    if user_id not in chat_histories:
        chat_histories[user_id] = []
    
    chat_histories[user_id].append({"role": "user", "content": message})
    
    if len(chat_histories[user_id]) > 30:
        chat_histories[user_id] = chat_histories[user_id][-30:]
    
    headers = {
        "Content-Type": "application/json",
        "x-api-key": CLAUDE_API_KEY,
        "anthropic-version": "2023-06-01"
    }
    
    payload = {
        "model": MODEL,
        "max_tokens": 4096,
        "system": get_system_prompt(project_path),
        "messages": chat_histories[user_id]
    }
    
    # Chi add tools neu co project
    if project_path:
        payload["tools"] = TOOLS
    
    try:
        async with aiohttp.ClientSession() as session:
            while True:  # Loop de xu ly tool calls
                async with session.post(CLAUDE_API_URL, json=payload, headers=headers) as response:
                    if response.status != 200:
                        error_text = await response.text()
                        return f"API Error ({response.status}): {error_text}"
                    
                    data = await response.json()
                    
                    # Kiem tra stop_reason
                    stop_reason = data.get("stop_reason")
                    content = data.get("content", [])
                    
                    if stop_reason == "tool_use" and project_path:
                        # Co tool call, xu ly
                        assistant_msg = {"role": "assistant", "content": content}
                        chat_histories[user_id].append(assistant_msg)
                        
                        tool_results = []
                        for block in content:
                            if block.get("type") == "tool_use":
                                tool_name = block.get("name")
                                tool_input = block.get("input", {})
                                tool_id = block.get("id")
                                
                                result = execute_tool(tool_name, tool_input, project_path)
                                tool_results.append({
                                    "type": "tool_result",
                                    "tool_use_id": tool_id,
                                    "content": result
                                })
                        
                        # Them tool results vao messages
                        chat_histories[user_id].append({"role": "user", "content": tool_results})
                        payload["messages"] = chat_histories[user_id]
                        
                    else:
                        # Khong con tool call, lay text response
                        text_parts = []
                        for block in content:
                            if block.get("type") == "text":
                                text_parts.append(block.get("text", ""))
                        
                        final_response = '\n'.join(text_parts)
                        chat_histories[user_id].append({"role": "assistant", "content": final_response})
                        return final_response
                        
    except Exception as e:
        return f"Error: {str(e)}"

# =============== TELEGRAM HANDLERS ===============

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    project = user_projects.get(user_id, "Not set")
    await update.message.reply_text(
        f"Claude AI Coding Bot\n\n"
        f"Current project: {project}\n\n"
        f"Commands:\n"
        f"/project <path> - Set project directory\n"
        f"/clear - Clear chat history\n"
        f"/status - Show current project\n\n"
        f"Send any message to chat!"
    )

async def set_project(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    
    if not context.args:
        await update.message.reply_text("Usage: /project <path>\nExample: /project C:\\Users\\Admin\\myproject")
        return
    
    path = ' '.join(context.args)
    
    if os.path.isdir(path):
        user_projects[user_id] = path
        # List files in project
        files = os.listdir(path)[:20]
        file_list = '\n'.join(files)
        await update.message.reply_text(f"Project set to: {path}\n\nFiles:\n{file_list}")
    else:
        await update.message.reply_text(f"Directory not found: {path}")

async def status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    project = user_projects.get(user_id)
    if project:
        await update.message.reply_text(f"Current project: {project}")
    else:
        await update.message.reply_text("No project set. Use /project <path> to set one.")

async def clear(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if user_id in chat_histories:
        chat_histories[user_id] = []
    await update.message.reply_text("Chat history cleared!")

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    user_message = update.message.text
    project_path = user_projects.get(user_id)
    
    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action="typing")
    
    response = await call_claude_with_tools(user_id, user_message, project_path)
    
    # Split long messages
    if len(response) > 4000:
        for i in range(0, len(response), 4000):
            await update.message.reply_text(response[i:i+4000])
    else:
        await update.message.reply_text(response)

def main():
    print("Starting Claude Coding Bot...")
    
    app = Application.builder().token(TELEGRAM_TOKEN).build()
    
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("project", set_project))
    app.add_handler(CommandHandler("status", status))
    app.add_handler(CommandHandler("clear", clear))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    
    print("Bot is ready!")
    app.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == "__main__":
    main()
