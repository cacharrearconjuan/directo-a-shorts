"""Aviso opcional por Telegram (solo si están los secretos TELEGRAM_TOKEN y TELEGRAM_CHAT_ID)."""
import os

from . import red


def activo():
    return bool(os.environ.get("TELEGRAM_TOKEN") and os.environ.get("TELEGRAM_CHAT_ID"))


def avisar(texto):
    if not activo():
        return False
    r = red.pedir(f"https://api.telegram.org/bot{os.environ['TELEGRAM_TOKEN']}/sendMessage",
                  datos={"chat_id": os.environ["TELEGRAM_CHAT_ID"], "text": texto[:4000],
                         "disable_web_page_preview": True}, metodo="POST", timeout=20)
    if not r.ok:
        print(f"[telegram] no se pudo avisar ({r.error or r.status})")
    return r.ok
