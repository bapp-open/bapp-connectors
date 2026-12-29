"""The copy of a sent email in the mailbox's own Sent folder."""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable
    from email.message import EmailMessage

logger = logging.getLogger(__name__)

#: Some servers save what they send by themselves, a moment after accepting it.
WAIT_SECONDS = 1


def is_in_sent(open_mailbox: Callable, rfc_message_id: str) -> bool:
    try:
        with open_mailbox() as box:
            folder = box.folder_with_role("sent")
            return bool(folder and box.find(folder.name, rfc_message_id))
    except Exception:  # not finding out is not a reason to report a failed send
        return False


def keep_sent_copy(open_mailbox: Callable, message: EmailMessage, rfc_message_id: str) -> str:
    """"saved", "existing" (the server did it), "no_folder" or "failed". The email is already sent."""
    try:
        with open_mailbox() as box:
            folder = box.folder_with_role("sent")
            if folder is None:
                return "no_folder"
            if box.find(folder.name, rfc_message_id):
                return "existing"
            time.sleep(WAIT_SECONDS)
            if box.find(folder.name, rfc_message_id):
                return "existing"
            box.append(folder.name, message.as_bytes(), flags="(\\Seen)")
            return "saved"
    except Exception as exc:  # whatever went wrong here, the email was sent
        logger.warning("The sent email could not be copied to Sent (%s)", type(exc).__name__)
        return "failed"
