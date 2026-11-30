import os
import json
import imaplib
import email
import re
from email.header import decode_header
from pathlib import Path
from datetime import datetime
from typing import List, Dict, Any, Optional
import xml.etree.ElementTree as ET
import requests

from app.config import settings

class EmailService:
    def __init__(self):
        self.data_dir = settings.DATA_DIR
        self.emails_file = self.data_dir / "emails.json"
        self.config_file = self.data_dir / "email_config.json"
        self.cookies_file = self.data_dir / "gmail_cookies.json"
        self._init_files()

    def _init_files(self):
        if not self.emails_file.exists():
            self.emails_file.write_text("[]", encoding="utf-8")
        if not self.config_file.exists():
            default_config = {
                "host": os.getenv("EMAIL_HOST", "imap.gmail.com"),
                "port": int(os.getenv("EMAIL_PORT", "993")),
                "username": os.getenv("EMAIL_USER", ""),
                "password": os.getenv("EMAIL_PASS", ""),
                "use_ssl": os.getenv("EMAIL_SSL", "true").lower() == "true",
                "connected": self.cookies_file.exists()
            }
            self.config_file.write_text(json.dumps(default_config, indent=2), encoding="utf-8")

    def _read_emails(self) -> List[Dict[str, Any]]:
        try:
            data = json.loads(self.emails_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError("Unable to read valid cached email data.") from exc
        if not isinstance(data, list):
            raise ValueError("Invalid cached email data: expected a JSON list.")
        return data

    def _write_emails(self, data: List[Dict[str, Any]]):
        temp_file = self.emails_file.with_suffix(".json.tmp")
        temp_file.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        temp_file.replace(self.emails_file)

    def get_config(self) -> Dict[str, Any]:
        try:
            cfg = json.loads(self.config_file.read_text(encoding="utf-8"))
            if self.cookies_file.exists():
                cfg["connected"] = True
                cfg["auth_method"] = "Google Session Cookies (Atom Feed)"
                cfg["username"] = cfg.get("username") or os.getenv("EMAIL_USER", "")
            return cfg
        except Exception:
            return {"host": "imap.gmail.com", "port": 993, "username": os.getenv("EMAIL_USER", ""), "connected": self.cookies_file.exists()}

    def update_config(self, host: str, port: int, username: str, password: str, use_ssl: bool = True) -> Dict[str, Any]:
        cfg = {
            "host": host,
            "port": port,
            "username": username,
            "password": password,
            "use_ssl": use_ssl,
            "connected": False
        }
        connected = False
        error_msg = ""
        if username and password:
            try:
                mail = imaplib.IMAP4_SSL(host, port, timeout=5) if use_ssl else imaplib.IMAP4(host, port, timeout=5)
                mail.login(username, password)
                mail.logout()
                connected = True
            except Exception as e:
                error_msg = str(e)

        cfg["connected"] = connected
        if error_msg:
            cfg["last_error"] = error_msg
        self.config_file.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        return cfg

    def get_cookie_status(self) -> Dict[str, Any]:
        """Returns the health, presence, and expiration of university cookies."""
        if not self.cookies_file.exists():
            return {
                "configured": False,
                "status": "not_configured",
                "message": "No cookies configured yet."
            }
        
        try:
            cookies = json.loads(self.cookies_file.read_text(encoding="utf-8"))
            has_sid = any(c.get("name") == "SID" and c.get("value") for c in cookies)
            has_hsid = any(c.get("name") == "HSID" and c.get("value") for c in cookies)
            total_cookies = len(cookies)
            
            exp_timestamp = None
            for c in cookies:
                if c.get("name") in ["SID", "__Secure-1PSID"] and c.get("expirationDate"):
                    exp_timestamp = c.get("expirationDate")
                    break
            
            days_remaining = None
            if exp_timestamp:
                days_remaining = round((exp_timestamp - datetime.now().timestamp()) / 86400, 1)

            session = requests.Session()
            session.headers.update({
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                "Accept": "application/atom+xml,application/xml,text/xml;q=0.9,*/*;q=0.8"
            })
            for c in cookies:
                session.cookies.set(
                    c["name"],
                    c["value"],
                    domain=c.get("domain", ".google.com"),
                    path=c.get("path", "/")
                )
            
            res = session.get("https://mail.google.com/mail/feed/atom", timeout=6)
            if res.status_code == 200:
                unread_count = 0
                try:
                    root = ET.fromstring(res.text)
                    for elem in root.iter():
                        if "}" in elem.tag:
                            elem.tag = elem.tag.split("}", 1)[1]
                    fc = root.find("fullcount")
                    if fc is not None and fc.text:
                        unread_count = int(fc.text)
                except Exception:
                    pass

                return {
                    "configured": True,
                    "status": "connected",
                    "email": os.getenv("EMAIL_USER", ""),
                    "unread_count": unread_count,
                    "days_remaining": days_remaining,
                    "has_sid": has_sid,
                    "has_hsid": has_hsid,
                    "total_cookies": total_cookies,
                    "message": "Connected and synchronized with Google Mail!"
                }
            else:
                return {
                    "configured": True,
                    "status": "expired",
                    "email": os.getenv("EMAIL_USER", ""),
                    "unread_count": 0,
                    "days_remaining": days_remaining,
                    "has_sid": has_sid,
                    "has_hsid": has_hsid,
                    "total_cookies": total_cookies,
                    "error_code": res.status_code,
                    "message": f"Session expired or rejected by Google (HTTP {res.status_code}). Please refresh cookies."
                }
        except Exception as e:
            return {
                "configured": True,
                "status": "error",
                "error": str(e),
                "message": f"Error validating cookies: {str(e)}"
            }

    def update_cookies(self, raw_json: Optional[str] = None, sid: Optional[str] = None, hsid: Optional[str] = None) -> Dict[str, Any]:
        """Parses, tests, and saves fresh Google cookies."""
        parsed_cookies = []
        if raw_json and raw_json.strip():
            try:
                data = json.loads(raw_json.strip())
                if isinstance(data, list):
                    parsed_cookies = data
                elif isinstance(data, dict):
                    parsed_cookies = data.get("cookies", [data])
            except Exception as e:
                return {"success": False, "error": f"Invalid JSON format: {str(e)}"}
        elif self.cookies_file.exists():
            try:
                parsed_cookies = json.loads(self.cookies_file.read_text(encoding="utf-8"))
            except Exception:
                parsed_cookies = []

        if sid and sid.strip():
            sid_val = sid.strip()
            found = False
            for c in parsed_cookies:
                if c.get("name") == "SID":
                    c["value"] = sid_val
                    found = True
                    break
            if not found:
                parsed_cookies.append({
                    "domain": ".google.com",
                    "name": "SID",
                    "value": sid_val,
                    "path": "/",
                    "secure": False,
                    "httpOnly": False,
                    "expirationDate": datetime.now().timestamp() + (400 * 86400)
                })

        if hsid and hsid.strip():
            hsid_val = hsid.strip()
            found = False
            for c in parsed_cookies:
                if c.get("name") == "HSID":
                    c["value"] = hsid_val
                    found = True
                    break
            if not found:
                parsed_cookies.append({
                    "domain": ".google.com",
                    "name": "HSID",
                    "value": hsid_val,
                    "path": "/",
                    "secure": False,
                    "httpOnly": True,
                    "expirationDate": datetime.now().timestamp() + (400 * 86400)
                })

        if not parsed_cookies:
            return {"success": False, "error": "No cookies provided. Please paste the Cookie-Editor JSON array."}

        session = requests.Session()
        session.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Accept": "application/atom+xml,application/xml,text/xml;q=0.9,*/*;q=0.8"
        })
        for c in parsed_cookies:
            session.cookies.set(
                c["name"],
                c["value"],
                domain=c.get("domain", ".google.com"),
                path=c.get("path", "/")
            )

        try:
            test_res = session.get("https://mail.google.com/mail/feed/atom", timeout=8)
            if test_res.status_code == 200:
                unread = 0
                try:
                    root = ET.fromstring(test_res.text)
                    for elem in root.iter():
                        if "}" in elem.tag:
                            elem.tag = elem.tag.split("}", 1)[1]
                    fc = root.find("fullcount")
                    if fc is not None and fc.text:
                        unread = int(fc.text)
                except Exception:
                    pass

                self.cookies_file.write_text(json.dumps(parsed_cookies, indent=2), encoding="utf-8")
                
                alt_path = Path("assistant/data/gmail_cookies.json")
                if alt_path.parent.exists():
                    alt_path.write_text(json.dumps(parsed_cookies, indent=2), encoding="utf-8")

                self._fetch_live_gmail_atom()

                return {
                    "success": True,
                    "message": f"Verified successfully! Connected to {os.getenv('EMAIL_USER', 'configured email')} ({unread} unread emails).",
                    "unread_count": unread,
                    "total_cookies": len(parsed_cookies)
                }
            else:
                has_sid = any(c.get("name") == "SID" for c in parsed_cookies)
                has_hsid = any(c.get("name") == "HSID" for c in parsed_cookies)
                missing = []
                if not has_sid: missing.append("SID")
                if not has_hsid: missing.append("HSID")
                hint = f" Missing keys: {', '.join(missing)}." if missing else " Make sure SID & HSID were copied correctly."
                return {
                    "success": False,
                    "error": f"Google returned HTTP {test_res.status_code} (Unauthorized).{hint}"
                }
        except Exception as e:
            return {"success": False, "error": f"Connection test failed: {str(e)}"}

    def get_emails(self, unread_only: bool = False, limit: int = 20) -> List[Dict[str, Any]]:
        """Returns live emails via Google Session cookies or IMAP, fallback to cached."""
        # 1. Try Google Atom Feed with Cookies
        if self.cookies_file.exists():
            live_emails = self._fetch_live_gmail_atom(limit=limit)
            if live_emails:
                # Merge into persistent emails.json
                existing = self._read_emails()
                existing_ids = {e.get("id") for e in existing}
                for le in live_emails:
                    if le["id"] not in existing_ids:
                        existing.insert(0, le)
                self._write_emails(existing[:50])
                if unread_only:
                    return [e for e in live_emails if e.get("unread")][:limit]
                return live_emails[:limit]

        # 2. Try IMAP if configured
        cfg = self.get_config()
        if cfg.get("connected") and cfg.get("username") and cfg.get("password"):
            live_emails = self._fetch_live_imap(cfg, limit=limit)
            if live_emails:
                return live_emails

        # 3. Fallback to cached
        emails = self._read_emails()
        if unread_only:
            emails = [e for e in emails if e.get("unread")]
        return emails[:limit]

    def search_recent_emails(self, query: str, limit: int = 20) -> Dict[str, Any]:
        terms = [term.casefold() for term in re.findall(r"[\w'-]+", query) if len(term) > 1]
        available = self.get_emails(limit=max(limit, 20))
        matches = []
        for item in available:
            searchable = " ".join(
                str(item.get(field) or "")
                for field in ("sender_name", "from", "subject", "snippet")
            ).casefold()
            if terms and all(term in searchable for term in terms):
                matches.append(item)
        return {
            "results": matches[:limit],
            "searched_count": len(available),
            "scope": "currently available recent inbox feed/cache; full-mailbox search is not available",
            "full_mailbox_searched": False,
        }

    def _fetch_live_gmail_atom(self, limit: int = 20) -> List[Dict[str, Any]]:
        """Fetches live university emails via Gmail Atom Feed using active cookies."""
        try:
            with open(self.cookies_file, "r", encoding="utf-8") as f:
                cookies = json.load(f)

            session = requests.Session()
            session.headers.update({
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
                "Accept": "application/atom+xml,application/xml,text/xml;q=0.9,*/*;q=0.8"
            })
            for c in cookies:
                session.cookies.set(
                    c["name"],
                    c["value"],
                    domain=c.get("domain", ".google.com"),
                    path=c.get("path", "/")
                )

            res = session.get("https://mail.google.com/mail/feed/atom", timeout=8)
            if res.status_code != 200:
                print(f"Gmail Atom fetch returned HTTP {res.status_code}")
                return []

            root = ET.fromstring(res.text)
            for elem in root.iter():
                if "}" in elem.tag:
                    elem.tag = elem.tag.split("}", 1)[1]

            results = []
            entries = root.findall("entry")
            for idx, entry in enumerate(entries[:limit]):
                title = entry.find("title").text if entry.find("title") is not None else "(No Subject)"
                summary = entry.find("summary").text if entry.find("summary") is not None else ""
                author_elem = entry.find("author")
                author_name = author_elem.find("name").text if author_elem is not None and author_elem.find("name") is not None else "Unknown"
                email_elem = author_elem.find("email") if author_elem is not None else None
                from_email = email_elem.text if email_elem is not None and email_elem.text else author_name
                issued = entry.find("issued").text if entry.find("issued") is not None else datetime.now().isoformat()
                entry_id = entry.find("id").text if entry.find("id") is not None else f"atom_{idx}_{issued}"

                # Format readable date
                try:
                    dt = datetime.fromisoformat(issued.replace("Z", "+00:00"))
                    date_display = dt.strftime("%b %d, %I:%M %p")
                except Exception:
                    date_display = issued

                category = "university" if any(k in (from_email + " " + author_name + " " + title).lower() for k in ["au.edu", "students", "prof", "class", "air", "exam", "assignment", "lecture"]) else "general"

                results.append({
                    "id": entry_id,
                    "from": from_email,
                    "sender_name": author_name,
                    "subject": title,
                    "snippet": summary[:180].strip() + ("..." if len(summary) > 180 else ""),
                    "date": date_display,
                    "unread": True,
                    "category": category
                })

            return results
        except Exception as e:
            print("Error in _fetch_live_gmail_atom:", e)
            return []

    def _fetch_live_imap(self, cfg: Dict[str, Any], limit: int = 15) -> List[Dict[str, Any]]:
        """Fetches live emails from real IMAP server."""
        results = []
        try:
            mail = imaplib.IMAP4_SSL(cfg["host"], cfg["port"], timeout=6) if cfg.get("use_ssl", True) else imaplib.IMAP4(cfg["host"], cfg["port"], timeout=6)
            mail.login(cfg["username"], cfg["password"])
            mail.select("INBOX")
            status, messages = mail.search(None, "ALL")
            if status == "OK" and messages[0]:
                msg_ids = messages[0].split()[-limit:]
                for m_id in reversed(msg_ids):
                    res, data = mail.fetch(m_id, "(FLAGS BODY.PEEK[])")
                    if res != "OK":
                        continue
                    raw_email = None
                    flags = b""
                    for part in data:
                        if not isinstance(part, tuple):
                            continue
                        header, body = part
                        raw_email = body
                        flags_match = re.search(rb"FLAGS\s+\(([^)]*)\)", header)
                        if flags_match:
                            flags = flags_match.group(1)
                    if raw_email is None:
                        continue
                    msg = email.message_from_bytes(raw_email)
                    
                    subject, encoding = decode_header(msg.get("Subject", ""))[0]
                    if isinstance(subject, bytes):
                        subject = subject.decode(encoding or "utf-8", errors="ignore")
                    
                    sender = msg.get("From", "")
                    date_str = msg.get("Date", "")
                    
                    body = ""
                    if msg.is_multipart():
                        for part in msg.walk():
                            if part.get_content_type() == "text/plain":
                                body = part.get_payload(decode=True).decode(errors="ignore")
                                break
                    else:
                        body = msg.get_payload(decode=True).decode(errors="ignore")

                    results.append({
                        "id": f"imap_{m_id.decode()}",
                        "from": sender,
                        "sender_name": sender.split("<")[0].strip().replace('"', ''),
                        "subject": subject or "(No Subject)",
                        "snippet": body[:180].strip().replace("\n", " ") + "...",
                        "date": date_str,
                        "unread": b"\\Seen" not in flags,
                        "category": "university" if any(w in sender.lower() for w in ["edu", "univ", "prof", "class"]) else "general"
                    })
            mail.logout()
        except Exception as e:
            print("IMAP Fetch Warning:", e)
        return results

    def mark_as_read(self, email_id: str) -> bool:
        emails = self._read_emails()
        found = False
        for e in emails:
            if str(e.get("id")) == str(email_id):
                e["unread"] = False
                found = True
                break
        if found:
            self._write_emails(emails)
        return found

    def format_email_summary(self) -> str:
        """Summarize cached emails; live mailbox access is reserved for explicit email actions."""
        emails = self._read_emails()[:5]
        if not emails:
            return "No recent university emails found."
        lines = ["📬 Recent University / Student Emails:"]
        for e in emails:
            status_tag = "🔴 [UNREAD]" if e.get("unread") else "⚪ [READ]"
            lines.append(f"• {status_tag} From: {e.get('sender_name', e.get('from'))} | Subj: {e.get('subject')}")
        return "\n".join(lines)

email_service = EmailService()
