"""Logging that can't give the bot token away."""

from __future__ import annotations

import logging


class HidingFormatter(logging.Formatter):
    """Blank out the token in the finished text, tracebacks and request addresses included."""

    def __init__(self, secret: str) -> None:
        super().__init__("%(asctime)s %(levelname)s %(name)s: %(message)s")
        self.secret = secret

    def format(self, record: logging.LogRecord) -> str:
        return super().format(record).replace(self.secret, "<token>")


def set_up_logging(token: str, *, verbose: bool = False) -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(HidingFormatter(token))
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)
    # One line for every button press is noise unless somebody is looking for a problem.
    logging.getLogger("aiogram.event").setLevel(logging.INFO if verbose else logging.WARNING)
