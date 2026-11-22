import socket
import sys
import uvicorn
from app.config import settings

def find_available_port(host: str, starting_port: int) -> int:
    port = starting_port
    while port < 65535:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind((host, port))
                return port
            except OSError:
                port += 1
    return starting_port

if __name__ == "__main__":
    active_port = find_available_port(settings.HOST, settings.PORT)
    settings.PORT = active_port

    print("==================================================================", flush=True)
    print(f"🚀 Starting {settings.ASSISTANT_NAME} (Headless Backend)...", flush=True)
    print(f"👤 Assistant Owner: {settings.ASSISTANT_OWNER}", flush=True)
    print(f"⚡ Groq Inference: Model {settings.GROQ_MODEL}", flush=True)
    print(f"📲 WhatsApp Webhook: http://localhost:{active_port}/api/whatsapp/webhook", flush=True)
    print(f"🔗 Headless API:     http://localhost:{active_port}/", flush=True)
    print("==================================================================", flush=True)

    # Use direct server startup without StatReload process spawning
    uvicorn.run(
        "main:app",
        host=settings.HOST,
        port=active_port,
        reload=False,
        log_level="info"
    )
