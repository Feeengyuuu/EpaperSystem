"""What an ESPN scoreboard's status says beyond pre / in / post."""

from collections.abc import Mapping
import re


def called_off(status):
    """A postponed, cancelled or abandoned game. ESPN puts it in state "post" with a 0-0 score and
    ``completed`` false; a postponed one is played under an entry of its own."""
    kind = (status or {}).get("type") if isinstance(status, Mapping) else None
    if not isinstance(kind, Mapping) or kind.get("completed") is True:
        return False
    text = " ".join(str(kind.get(key) or "") for key in ("name", "description", "detail"))
    return re.search(r"POSTPONED|CANCELL?ED|ABANDONED", text, re.IGNORECASE) is not None
