import os
import shutil
import subprocess
import json
from pathlib import Path
from typing import Dict, Any, Optional
from app.config import settings

class OpenClawService:
    def __init__(self):
        self.config_path = Path(settings.OPENCLAW_CONFIG_PATH)
        self.gateway_process: Optional[subprocess.Popen] = None
        self._ensure_config()

    def find_openclaw_executable(self) -> Optional[str]:
        """Locates openclaw.cmd or openclaw executable."""
        candidates = [
            shutil.which("openclaw"),
            shutil.which("openclaw.cmd"),
            str(Path(os.environ.get("APPDATA", "")) / "npm" / "openclaw.cmd"),
            str(Path(os.environ.get("LOCALAPPDATA", "")) / "OpenClaw" / "deps" / "portable-node" / "openclaw.cmd"),
        ]
        for c in candidates:
            if c and Path(c).exists():
                return c
        return None

    def is_installed(self) -> bool:
        return self.find_openclaw_executable() is not None

    def get_version(self) -> Optional[str]:
        exe = self.find_openclaw_executable()
        if not exe:
            return None
        try:
            res = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=10)
            return res.stdout.strip() if res.returncode == 0 else None
        except Exception:
            return None

    def _ensure_config(self):
        """Creates openclaw.json with Groq and WhatsApp configurations if missing."""
        if not self.config_path.exists():
            default_config = {
                "name": settings.ASSISTANT_NAME,
                "version": "1.0.0",
                "env": {
                    "GROQ_API_KEY": settings.GROQ_API_KEY
                },
                "providers": {
                    "groq": {
                        "type": "groq",
                        "apiKey": settings.GROQ_API_KEY,
                        "defaultModel": settings.GROQ_MODEL,
                        "fallbackModel": settings.FALLBACK_MODEL
                    }
                },
                "agents": {
                    "defaults": {
                        "model": {
                            "primary": f"groq/{settings.GROQ_MODEL}"
                        },
                        "persona": f"Personal Assistant for {settings.ASSISTANT_OWNER}"
                    }
                },
                "channels": {
                    "whatsapp": {
                        "enabled": True,
                        "mode": "baileys_qr",
                        "phoneNumber": settings.WHATSAPP_PHONE_NUMBER,
                        "groupPolicy": "mention"
                    }
                },
                "gateway": {
                    "port": settings.OPENCLAW_GATEWAY_PORT,
                    "host": "127.0.0.1"
                }
            }
            self.config_path.write_text(json.dumps(default_config, indent=2), encoding="utf-8")

    def get_config(self) -> Dict[str, Any]:
        self._ensure_config()
        try:
            return json.loads(self.config_path.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def get_status(self) -> Dict[str, Any]:
        installed = self.is_installed()
        version = self.get_version() if installed else None
        gateway_running = (self.gateway_process is not None and self.gateway_process.poll() is None)

        return {
            "installed": installed,
            "version": version or ("Installing..." if not installed else "Unknown"),
            "executable": self.find_openclaw_executable(),
            "config_file": str(self.config_path.resolve()),
            "groq_configured": bool(settings.GROQ_API_KEY),
            "groq_model": settings.GROQ_MODEL,
            "gateway_running": gateway_running,
            "gateway_port": settings.OPENCLAW_GATEWAY_PORT
        }

    def start_gateway(self) -> Dict[str, Any]:
        if not self.is_installed():
            return {"success": False, "message": "OpenClaw CLI is not installed or not yet finished installing."}
        if self.gateway_process and self.gateway_process.poll() is None:
            return {"success": True, "message": "OpenClaw Gateway is already active."}

        exe = self.find_openclaw_executable()
        try:
            self.gateway_process = subprocess.Popen(
                [exe, "gateway", "start"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True
            )
            return {"success": True, "message": "OpenClaw Gateway started successfully."}
        except Exception as e:
            return {"success": False, "message": str(e)}

    def stop_gateway(self) -> Dict[str, Any]:
        if self.gateway_process and self.gateway_process.poll() is None:
            self.gateway_process.terminate()
            self.gateway_process = None
            return {"success": True, "message": "OpenClaw Gateway stopped."}
        return {"success": True, "message": "OpenClaw Gateway was not running."}

openclaw_service = OpenClawService()
