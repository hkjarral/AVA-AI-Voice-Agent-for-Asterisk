"""Interpret explicit note references as indexed identifiers inside the caller's grant."""
from dataclasses import dataclass
from itertools import islice
import re
from urllib.parse import unquote

from .vault import GENERAL, VaultPathError, validate_name


_LINK = re.compile(r"(?<!!)\[\[([^\[\]\n]{1,220})\]\]|(?<!!)\[[^\[\]\n]{0,160}\]\(([^()\n]{1,240})\)")
MAX_LINKS_PER_HIT = 4


@dataclass(frozen=True)
class NoteLink:
    preferred: str
    filename: str
    unqualified_wiki: bool

    def candidates(self, folders):
        candidates = [self.preferred]
        if self.unqualified_wiki:
            candidates.extend(folder + "/" + self.filename for folder in folders)
            if GENERAL in folders:
                candidates.append(self.filename)
        return tuple(dict.fromkeys(candidates))

    def resolve(self, matches):
        if self.preferred in matches:
            return self.preferred
        return next(iter(matches)) if len(matches) == 1 else None


def links_in(hit, folders):
    """At most four explicit local references. No URL or filesystem resolution."""
    result = []
    for match in islice(_LINK.finditer(hit.text[:8192]), 16):
        wiki, markdown = match.groups()
        raw = (wiki.split("|", 1)[0] if wiki is not None else markdown.strip("<>")).split("#", 1)[0]
        if markdown is not None:
            raw = unquote(raw)
        root_relative = markdown is not None and raw.startswith("../") and "/" in hit.note_path
        if root_relative:
            raw = raw[3:]
            if "/" not in raw and GENERAL not in folders:
                continue
        if markdown is not None and raw.startswith("./"):
            raw = raw[2:]
        parts = raw.split("/")
        if len(parts) not in (1, 2) or not parts[-1] or len(parts) == 2 and parts[0] not in folders:
            continue
        name = parts[-1]
        if wiki is not None and not name.endswith(".md"):
            name += ".md"
        try:
            name = validate_name(name)
            if len(parts) == 2:
                validate_name(parts[0])
        except VaultPathError:
            continue
        if not name.endswith(".md") or not name[:-3].strip():
            continue
        folder = "" if root_relative else hit.note_path.rpartition("/")[0]
        if len(parts) == 2:
            folder = parts[0]
        preferred = folder + "/" + name if folder else name
        if preferred == hit.note_path:
            continue
        ref = NoteLink(preferred, name, wiki is not None and len(parts) == 1)
        if ref not in result:
            result.append(ref)
        if len(result) == MAX_LINKS_PER_HIT:
            break
    return result
