"""Optional alerts for fills, errors and halts, posted to a Discord or Telegram webhook.

* Discord: ALERT_WEBHOOK_URL=https://discord.com/api/webhooks/<id>/<token>
* Telegram: ALERT_WEBHOOK_URL=https://api.telegram.org/bot<token>/sendMessage and TELEGRAM_CHAT_ID
* Anything else receives JSON {"text": ...}.

Alerts are sent from a background thread and never raise into trading code.
"""
from __future__ import annotations

import json
import logging
import threading
import urllib.request

log = logging.getLogger("orb_bot.alerts")


class Alerter:
    def __init__(self, url: str = "", telegram_chat_id: str = "", prefix: str = "[ORB]") -> None:
        self.url = url.strip()
        self.chat_id = telegram_chat_id.strip()
        self.prefix = prefix
        self.sent: list[str] = []          # kept for tests and the session log

    def payload(self, text: str) -> dict:
        if "discord.com" in self.url or "discordapp.com" in self.url:
            return {"content": text}
        if "api.telegram.org" in self.url:
            return {"chat_id": self.chat_id, "text": text}
        return {"text": text}

    def send(self, text: str) -> None:
        msg = f"{self.prefix} {text}"
        self.sent.append(msg)
        log.info("ALERT %s", msg)
        if not self.url:
            return
        threading.Thread(target=self._post, args=(msg,), daemon=True).start()

    def _post(self, msg: str) -> None:
        try:
            req = urllib.request.Request(self.url, data=json.dumps(self.payload(msg)).encode(),
                                         headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=10).close()
        except Exception as e:  # noqa: BLE001 - alerts must never break trading
            log.warning("Alert delivery failed: %s", e)


NULL_ALERTER = Alerter()
