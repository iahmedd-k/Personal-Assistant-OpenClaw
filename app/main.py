"""ASGI entry point for uvicorn app.main:app"""
import sys
from pathlib import Path

# Add project root to sys.path so imports work seamlessly
root_dir = Path(__file__).resolve().parent.parent
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))

from main import app
