"""Payment concept sanitizer.

Pey sanitizes `concept` itself (docs/reference/pey-api.md §10, gotcha 3), so we send what survives.
"""

import re
import unicodedata

MAX_CONCEPT = 40  # /codi/qr maxLength; we apply it to /codi/pn too
_NOT_ALLOWED = re.compile(r"[^A-Za-z0-9 ]+")
_SPACES = re.compile(r" {2,}")


def sanitize_concept(text: str) -> str:
    """ASCII letters, digits and single spaces, at most 40 chars. Accents are folded ("Café" -> "Cafe")."""
    folded = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    cleaned = _SPACES.sub(" ", _NOT_ALLOWED.sub("", folded)).strip()
    return cleaned[:MAX_CONCEPT].rstrip()
