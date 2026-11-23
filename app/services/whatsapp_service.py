import asyncio
import io
import os
import json
import base64
import logging
import re
import shutil
import subprocess
import requests
import qrcode
from pathlib import Path
from datetime import datetime
from typing import Dict, Any, List, Optional
from app.config import settings
from app.services.groq_service import groq_service

logger = logging.getLogger(__name__)

_EMOJI_PATTERN = re.compile(
    r"[\U00010000-\U0010ffff\u2600-\u27bf\u2300-\u23ff\u2b50\u2b05-\u2b07\u2b1b\u2b1c\u2934\u2935\u3297\u3299\u303d\u3030\u24c2\u200d\ufe0e\ufe0f\u20e3]+"
)


def format_whatsapp_message(text: str) -> str:
    """Convert common Markdown output into clean WhatsApp-supported text formatting without emojis/icons."""
    if not text:
        return ""
    # Strip emojis and pictorial symbols
    formatted = _EMOJI_PATTERN.sub("", text)
    formatted = re.sub(
        r"\[([^\]]+)\]\((https?://[^)\s]+)\)",
        r"\1 (\2)",
        formatted,
    )
    formatted = re.sub(
        r"(?m)^[ \t]*\|?[-:| ]+\|?[ \t]*(?:\r?\n|$)",
        "",
        formatted,
    )
    formatted = re.sub(
        r"(?m)^[ \t]*\|[^|\n]*\|[^|\n]*(?:\|[^|\n]*)*\|?[ \t]*$",
        lambda match: " • ".join(
            cell.strip()
            for cell in match.group(0).strip().strip("|").split("|")
            if cell.strip()
        ),
        formatted,
    )
    formatted = re.sub(r"(?m)^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$", r"*\1*", formatted)
    formatted = re.sub(r"\*\*(.+?)\*\*", r"*\1*", formatted)
    formatted = re.sub(r"__(.+?)__", r"*\1*", formatted)
    formatted = re.sub(r"~~(.+?)~~", r"~\1~", formatted)
    formatted = re.sub(r"(?m)^\s*[-+]\s+", "• ", formatted)
    formatted = re.sub(r"(?m)^\s*[-*_]{3,}\s*$", "", formatted)
    formatted = re.sub(r"[ \t]+", " ", formatted)
    formatted = re.sub(r"(?m)^[ \t]+", "", formatted)
    formatted = re.sub(r"(?m)[ \t]+$", "", formatted)
    formatted = re.sub(r"\n{3,}", "\n\n", formatted)
    return formatted.strip()


class WhatsAppService:
    def __init__(self):
        self.status: str = "disconnected"  # disconnected | waiting_qr_scan | connected
        self.phone_number: str = settings.WHATSAPP_PHONE_NUMBER
        self.connected_number: Optional[str] = None
        self.qr_code_raw: Optional[str] = None
        self.qr_code_image_base64: Optional[str] = None
        self.last_qr_time: Optional[str] = None
        self.messages: List[Dict[str, Any]] = []
        self._bridge_proc: Optional[subprocess.Popen] = None
        self._processed_messages_file = settings.DATA_DIR / "whatsapp_processed_messages.json"
        self._processed_messages = self._load_processed_messages()

    def _load_processed_messages(self) -> Dict[str, Dict[str, Any]]:
        if not self._processed_messages_file.exists():
            return {}
        try:
            data = json.loads(self._processed_messages_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError("WhatsApp deduplication data is unreadable.") from exc
        if not isinstance(data, dict):
            raise ValueError("WhatsApp deduplication data must be a JSON object.")
        return data

    def _save_processed_messages(self) -> None:
        self._processed_messages_file.parent.mkdir(parents=True, exist_ok=True)
        temp_file = self._processed_messages_file.with_suffix(".json.tmp")
        temp_file.write_text(
            json.dumps(self._processed_messages, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        temp_file.replace(self._processed_messages_file)

    def generate_qr_image(self, qr_text: str) -> str:
        """Converts QR string data into a base64 PNG data URL."""
        qr = qrcode.QRCode(
            version=1,
            error_correction=qrcode.constants.ERROR_CORRECT_M,
            box_size=10,
            border=4,
        )
        qr.add_data(qr_text)
        qr.make(fit=True)
        img = qr.make_image(fill_color="black", back_color="white")
        buffered = io.BytesIO()
        img.save(buffered, format="PNG")
        img_str = base64.b64encode(buffered.getvalue()).decode("utf-8")
        return f"data:image/png;base64,{img_str}"

    def set_pairing_qr(self, qr_text: str):
        """Called when a WhatsApp pairing QR is produced."""
        self.qr_code_raw = qr_text
        self.qr_code_image_base64 = self.generate_qr_image(qr_text)
        self.status = "waiting_qr_scan"
        self.last_qr_time = datetime.now().isoformat()
        self._write_bridge_state({
            "status": self.status,
            "qr_raw": self.qr_code_raw,
            "qr_image": self.qr_code_image_base64,
            "connected_number": None,
            "last_qr_time": self.last_qr_time,
        })

    def set_connected(self, phone: str = ""):
        self.status = "connected"
        self.connected_number = phone or self.phone_number or "Linked WhatsApp Account"
        self.qr_code_raw = None
        self.qr_code_image_base64 = None
        self._write_bridge_state({
            "status": self.status,
            "connected_number": self.connected_number,
            "qr_raw": None,
            "qr_image": None,
        })

    def set_disconnected(self):
        if self._bridge_proc and self._bridge_proc.poll() is None:
            self._bridge_proc.terminate()
            try:
                self._bridge_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._bridge_proc.kill()
                self._bridge_proc.wait(timeout=5)
        self._bridge_proc = None
        self.status = "disconnected"
        self.connected_number = None
        self.qr_code_raw = None
        self.qr_code_image_base64 = None
        self._write_bridge_state({
            "status": self.status,
            "connected_number": None,
            "qr_raw": None,
            "qr_image": None,
        })

    @staticmethod
    def _write_bridge_state(update: Dict[str, Any]) -> None:
        state_file = settings.DATA_DIR / "whatsapp_state.json"
        state_file.parent.mkdir(parents=True, exist_ok=True)
        current: Dict[str, Any] = {}
        if state_file.exists():
            try:
                current = json.loads(state_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise ValueError("WhatsApp bridge state is unreadable.") from exc
            if not isinstance(current, dict):
                raise ValueError("WhatsApp bridge state must be a JSON object.")
        current.update(update)
        current["last_updated"] = datetime.now().isoformat()
        temp_file = state_file.with_suffix(".json.tmp")
        temp_file.write_text(json.dumps(current, indent=2), encoding="utf-8")
        temp_file.replace(state_file)

    def get_status(self) -> Dict[str, Any]:
        state_file = settings.DATA_DIR / "whatsapp_state.json"
        state_data: Dict[str, Any] = {}
        if state_file.exists():
            try:
                state_data = json.loads(state_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise ValueError("WhatsApp bridge state is unreadable.") from exc
            if not isinstance(state_data, dict):
                raise ValueError("WhatsApp bridge state must be a JSON object.")

        live_status = self._get_live_bridge_status()
        bridge_status = live_status.get("status", "disconnected") if live_status else "disconnected"
        connected_num = (
            live_status.get("connected_number")
            if bridge_status == "connected"
            else None
        )
        qr_img = None
        if bridge_status == "waiting_qr_scan":
            qr_img = state_data.get("qr_image") or self.qr_code_image_base64
            raw_qr = state_data.get("qr_raw")
            if raw_qr and not qr_img:
                qr_img = self.generate_qr_image(raw_qr)

        return {
            "status": bridge_status,
            "connected_number": connected_num,
            "has_qr": bool(qr_img),
            "qr_image": qr_img,
            "last_qr_time": state_data.get("last_qr_time") or self.last_qr_time,
            "configured_phone": self.phone_number,
            "total_messages": len(self.messages)
        }

    @staticmethod
    def _get_live_bridge_status() -> Optional[Dict[str, Any]]:
        try:
            response = requests.get("http://127.0.0.1:8081/health", timeout=1)
        except requests.RequestException:
            return None
        if response.status_code != 200:
            return None

        try:
            status = response.json()
        except ValueError as exc:
            raise ValueError("WhatsApp bridge health response is invalid.") from exc
        if (
            not isinstance(status, dict)
            or status.get("status") not in {
                "connected",
                "connecting",
                "disconnected",
                "waiting_qr_scan",
            }
        ):
            raise ValueError("WhatsApp bridge health response is invalid.")
        return status

    def start_baileys_bridge(self) -> Dict[str, Any]:
        """Ensures the background Baileys gateway bridge is running."""
        curr = self.get_status()
        bridge_running = self._bridge_proc is not None and self._bridge_proc.poll() is None
        if bridge_running and (curr.get("has_qr") or curr.get("status") == "connected"):
            return curr

        bridge_script = Path(__file__).resolve().with_name("whatsapp_bridge.mjs")
        if not bridge_script.exists():
            return {"error": "whatsapp_bridge.mjs not found"}

        # Prefer an explicit runtime, then the Windows portable runtime, then PATH.
        local_app = os.environ.get("LOCALAPPDATA", "")
        portable_node = os.path.join(local_app, "OpenClaw", "deps", "portable-node")
        env = os.environ.copy()
        portable_executable = os.path.join(
            portable_node,
            "node.exe" if os.name == "nt" else "bin/node",
        )
        node_executable = (
            os.environ.get("NODE_BINARY")
            or (portable_executable if os.path.isfile(portable_executable) else None)
            or shutil.which("node")
        )
        if not node_executable:
            return {"error": "Node.js was not found. Set NODE_BINARY or install Node.js."}
        if os.path.isdir(portable_node):
            env["PATH"] = os.pathsep.join(
                [portable_node, env.get("PATH", "")]
            )
        env["PORT"] = str(settings.PORT)
        env["DATA_DIR"] = str(settings.DATA_DIR.resolve())

        try:
            if self._bridge_proc is None or self._bridge_proc.poll() is not None:
                self._bridge_proc = subprocess.Popen(
                    [node_executable, str(bridge_script)],
                    env=env,
                    cwd=str(bridge_script.parents[2]),
                    stdin=subprocess.DEVNULL,
                )
        except OSError as e:
            return {"error": str(e)}

        return self.get_status()

    async def monitor_baileys_bridge(self, interval_seconds: float = 5) -> None:
        while True:
            await asyncio.sleep(interval_seconds)
            process = self._bridge_proc
            if process is None:
                continue
            return_code = process.poll()
            if return_code is None:
                continue

            logger.error(
                "WhatsApp bridge process exited unexpectedly (exit code %s); restarting.",
                return_code,
            )
            status = self.start_baileys_bridge()
            if status.get("error"):
                logger.error("WhatsApp bridge restart failed: %s", status["error"])

    def send_message(self, recipient: str, message: str) -> Dict[str, Any]:
        clean_recipient = re.sub(r"\D", "", recipient)
        allowed_recipients = {
            re.sub(r"\D", "", item)
            for item in os.getenv("WHATSAPP_OWNER_ALLOWLIST", "").split(",")
            if re.sub(r"\D", "", item)
        }
        clean_message = format_whatsapp_message(message)
        if not clean_recipient or clean_recipient not in allowed_recipients:
            raise PermissionError("Messages may only be sent to a configured owner number.")
        if not clean_message or len(clean_message) > 4000:
            raise ValueError("A WhatsApp message must contain 1 to 4000 characters.")

        try:
            response = requests.post(
                "http://127.0.0.1:8081/send",
                json={"recipient": clean_recipient, "message": clean_message},
                timeout=10,
            )
        except requests.RequestException as exc:
            raise RuntimeError("Unable to reach the connected WhatsApp bridge.") from exc

        try:
            result = response.json()
        except ValueError as exc:
            raise RuntimeError("WhatsApp bridge returned an invalid response.") from exc
        if response.status_code != 200 or not result.get("success"):
            raise RuntimeError(result.get("error") or "WhatsApp bridge could not send the message.")
        return result

    def simulate_qr_generation(self) -> Dict[str, Any]:
        """Test helper to generate pairing QR code."""
        sample_pairing_data = f"OPENCLAW-WHATSAPP-SESSION-{datetime.now().strftime('%Y%m%d%H%M%S')}-PAIRING-KEY"
        self.set_pairing_qr(sample_pairing_data)
        return self.get_status()

    async def handle_incoming_message(self, sender: str, text: str, message_id: Optional[str] = None) -> Dict[str, Any]:
        """Processes an incoming WhatsApp message and produces a response via Groq."""
        sender = sender.strip()
        text = text.strip()
        if not sender or not text:
            raise ValueError("WhatsApp sender and message text are required.")

        if message_id:
            message_key = f"{sender}:{message_id}"
            processed = self._processed_messages.get(message_key)
            if processed:
                previous_incoming = next(
                    (
                        item for item in self.messages
                        if item.get("direction") == "incoming"
                        and item.get("id") == message_id
                        and item.get("sender") == sender
                    ),
                    {"id": message_id, "direction": "incoming", "sender": sender},
                )
                response = processed.get("response") or (
                    "This message was already received, but its reply is unavailable. "
                    "Please send a new message."
                )
                return {
                    "incoming": previous_incoming,
                    "response": response,
                    "model": processed.get("model", "unknown"),
                    "duplicate": True,
                }
            self._processed_messages[message_key] = {"status": "processing"}
            self._save_processed_messages()

        # Record incoming
        msg_record = {
            "id": message_id or f"msg_{len(self.messages)+1}",
            "direction": "incoming",
            "sender": sender,
            "text": text,
            "timestamp": datetime.now().isoformat()
        }
        self.messages.append(msg_record)

        # Route through Groq Assistant Service
        session_id = f"wa_{sender}"
        ai_response = await asyncio.to_thread(
            groq_service.chat,
            user_message=text,
            session_id=session_id,
            source="whatsapp",
        )
        reply_text = format_whatsapp_message(ai_response.get("response") or "")
        if not reply_text:
            reply_text = "I couldn't create a reply this time. Please try again."

        # Record outgoing response
        out_record = {
            "id": f"resp_{len(self.messages)+1}",
            "direction": "outgoing",
            "recipient": sender,
            "text": reply_text,
            "model": ai_response.get("model", "unknown"),
            "reply_to": message_id,
            "timestamp": datetime.now().isoformat()
        }
        self.messages.append(out_record)
        if len(self.messages) > 500:
            self.messages = self.messages[-500:]
        if message_id:
            self._processed_messages[message_key] = {
                "status": "complete",
                "response": reply_text,
                "model": ai_response.get("model", "unknown"),
            }
            if len(self._processed_messages) > 1000:
                oldest_keys = list(self._processed_messages)[:-1000]
                for key in oldest_keys:
                    del self._processed_messages[key]
            self._save_processed_messages()

        return {
            "incoming": msg_record,
            "response": reply_text,
            "model": ai_response.get("model", "unknown")
        }

whatsapp_service = WhatsAppService()
