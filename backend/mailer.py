"""Wysyłka maili przez SMTP.

Konfiguracja (zmienne środowiskowe, np. w backend/.env):
    SMTP_HOST, SMTP_PORT (587 = STARTTLS, 465 = SSL), SMTP_USER, SMTP_PASSWORD, SMTP_FROM

Bez SMTP_HOST maile nie są wysyłane, tylko wypisywane w konsoli serwera (tryb deweloperski).
"""

import logging
import os
import smtplib
import ssl
from email.message import EmailMessage

logger = logging.getLogger("mailer")


def smtp_configured() -> bool:
    return bool(os.getenv("SMTP_HOST"))


def send_email(to: str, subject: str, body: str) -> None:
    if not smtp_configured():
        print(f"\n[MAIL – tryb deweloperski, nie wysłano]\nDo: {to}\nTemat: {subject}\n\n{body}\n", flush=True)
        return

    host = os.environ["SMTP_HOST"]
    port = int(os.getenv("SMTP_PORT", "587"))
    user = os.getenv("SMTP_USER")
    password = os.getenv("SMTP_PASSWORD")

    message = EmailMessage()
    message["From"] = os.getenv("SMTP_FROM", user or "no-reply@localhost")
    message["To"] = to
    message["Subject"] = subject
    message.set_content(body)

    context = ssl.create_default_context()
    try:
        if port == 465:
            with smtplib.SMTP_SSL(host, port, context=context, timeout=20) as smtp:
                if user:
                    smtp.login(user, password or "")
                smtp.send_message(message)
        else:
            with smtplib.SMTP(host, port, timeout=20) as smtp:
                smtp.starttls(context=context)
                if user:
                    smtp.login(user, password or "")
                smtp.send_message(message)
    except (smtplib.SMTPException, OSError):
        # nie zdradzamy użytkownikowi szczegółów; błąd trafia do logów serwera
        logger.exception("Nie udało się wysłać maila do %s", to)
