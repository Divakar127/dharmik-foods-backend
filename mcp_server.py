"""MCP host entry point, runnable by absolute path from any directory."""
from app.mcp_server import create_server

if __name__ == "__main__":
    create_server().run(transport="stdio")
