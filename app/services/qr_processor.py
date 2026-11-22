import os
import sys
import json
import base64
import io
from pathlib import Path
from datetime import datetime

try:
    import qrcode
except ImportError:
    print("Error: qrcode package not found in Python environment.")
    sys.exit(1)

def process_qr(qr_string: str):
    qr = qrcode.QRCode(
        version=1,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=10,
        border=4,
    )
    qr.add_data(qr_string)
    qr.make(fit=True)

    # 1. Generate base64 PNG data URL
    buf = io.BytesIO()
    img = qr.make_image(fill_color="black", back_color="white")
    img.save(buf, format="PNG")
    data_url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("utf-8")

    # 2. Persist to data/whatsapp_state.json
    data_dir = Path(os.environ.get("DATA_DIR", "data"))
    data_dir.mkdir(parents=True, exist_ok=True)
    state_file = data_dir / "whatsapp_state.json"
    
    state = {
        "status": "waiting_qr_scan",
        "qr_raw": qr_string,
        "qr_image": data_url,
        "connected_number": None,
        "last_qr_time": datetime.now().isoformat()
    }
    state_file.write_text(json.dumps(state, indent=2), encoding="utf-8")

    # 3. Print clean ASCII QR in terminal
    print("\n" + "=" * 54)
    print("  📲 OPENCLAW REAL WHATSAPP QR CODE")
    print("  1. Open WhatsApp on your mobile phone")
    print("  2. Go to Settings (or ⋮) > Linked Devices")
    print("  3. Tap 'Link a Device' and scan the QR code below:")
    print("=" * 54 + "\n")
    try:
        qr.print_ascii(invert=True)
    except Exception:
        # Fallback if console encoding doesn't support blocks
        print(f"QR Token: {qr_string}")
    print("\n" + "-" * 54)
    port = os.environ.get("PORT", "8080")
    print(f"  Waiting for scan... (Also visible on http://localhost:{port})")
    print("-" * 54 + "\n")

if __name__ == "__main__":
    if len(sys.argv) > 1:
        process_qr(sys.argv[1])
    else:
        print("Usage: python qr_processor.py <qr_string>")
