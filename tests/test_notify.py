import unittest
from unittest.mock import patch

from fastapi import HTTPException

from app.routers.notify import NotifyRequest, send_notification


class NotifyRouterTests(unittest.IsolatedAsyncioTestCase):
    async def test_send_notification_formats_and_sends_to_owner(self):
        payload = NotifyRequest(
            source="external-service",
            subject="Backup Complete",
            body="**Status:** All checks passed 🚀",
        )
        with (
            patch("app.routers.notify.settings.NOTIFY_SECRET", ""),
            patch("app.routers.notify.settings.WHATSAPP_OWNER_ID", "15550109999"),
            patch("app.routers.notify.whatsapp_service.send_message", return_value={"success": True, "message_id": "msg-1"}) as mock_send,
        ):
            result = await send_notification(payload, x_notify_secret=None)

        self.assertTrue(result["success"])
        self.assertEqual(result["recipient"], "15550109999")
        self.assertEqual(result["message_id"], "msg-1")
        self.assertEqual(
            result["formatted_message"],
            "*[external-service] Backup Complete*\n\n*Status:* All checks passed",
        )
        mock_send.assert_called_once_with(
            "15550109999",
            "*[external-service] Backup Complete*\n\n*Status:* All checks passed",
        )

    async def test_send_notification_enforces_secret_when_configured(self):
        payload = NotifyRequest(message="Server alert")
        with patch("app.routers.notify.settings.NOTIFY_SECRET", "top-secret"):
            with self.assertRaises(HTTPException) as ctx:
                await send_notification(payload, x_notify_secret="wrong")
            self.assertEqual(ctx.exception.status_code, 403)

    async def test_send_notification_rejects_empty_payload(self):
        payload = NotifyRequest(message="   ", subject=None, body="")
        with patch("app.routers.notify.settings.NOTIFY_SECRET", ""):
            with self.assertRaises(HTTPException) as ctx:
                await send_notification(payload, x_notify_secret=None)
            self.assertEqual(ctx.exception.status_code, 422)

    async def test_send_notification_truncates_long_messages(self):
        payload = NotifyRequest(message="A" * 4500)
        with (
            patch("app.routers.notify.settings.NOTIFY_SECRET", ""),
            patch("app.routers.notify.settings.WHATSAPP_OWNER_ID", "15550109999"),
            patch("app.routers.notify.whatsapp_service.send_message", return_value={"success": True, "message_id": "msg-2"}) as mock_send,
        ):
            result = await send_notification(payload, x_notify_secret=None)

        self.assertEqual(len(result["formatted_message"]), 4000)
        self.assertTrue(result["formatted_message"].endswith("..."))
        mock_send.assert_called_once()
