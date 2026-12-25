"""Run script for Dental Clinic MCP Server from project root."""

import os
import sys
from pathlib import Path

# Ensure src is on Python search path
ROOT_DIR = Path(__file__).resolve().parent
SRC_DIR = ROOT_DIR / "apps" / "mcp" / "src"

sys.path.insert(0, str(SRC_DIR))

# Load .env file
from dotenv import load_dotenv
env_path = ROOT_DIR / "apps" / "mcp" / ".env"
if env_path.exists():
    load_dotenv(dotenv_path=env_path)
else:
    load_dotenv()

from dental_mcp.app.server import main

if __name__ == "__main__":
    main()
