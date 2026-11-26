import re
from dataclasses import dataclass


@dataclass(frozen=True)
class _Rule:
    regex: re.Pattern[str]
    negated: bool
    dir_only: bool
    source: str

def _segment_to_regex(seg: str) -> str:
    """Convert a single segment of a gitignore-style pattern to a regex."""
    out: list[str] = []
    i, n = 0, len(seg)
    while i < n:
        ch = seg[i]
        if ch == "\\" and i + 1 < n:
            out.append(re.escape(seg[i + 1]))
            i += 2
        elif ch == "*":
            while i < n and seg[i] == "*":
                i += 1
            out.append("[^/]*")
        elif ch == "?":
            out.append("[^/]")
            i += 1
        elif ch == "[":
            j = i + 1
            if j < n and seg[j] in "!^":
                j += 1
            if j < n and seg[j] == "]":
                j += 1
            while j < n and seg[j] != "]":
                j += 1
            if j >= n:  # unterminated, treat as literal
                out.append(re.escape(ch))
                i += 1
                continue
            body = seg[i + 1:j]
            negate = body[:1] in ("!", "^")
            if negate:
                body = body[1:]
            body = body.replace("\\", "\\\\")
            out.append("[" + ("^" if negate else "") + body + "]")
            i = j + 1
        else:
            out.append(re.escape(ch))
            i += 1
    return "".join(out)


def _compile(pattern: str) -> _Rule | None:
    source = pattern
    # Unescaped trailing whitespace is not significant
    pattern = re.sub(r"(?<!\\)\s+$", "", pattern)
    if not pattern or pattern.startswith("#"):
        return None

    negated = False
    if pattern.startswith("!"):
        negated = True
        pattern = pattern[1:]
    elif pattern.startswith(("\\!", "\\#")):
        pattern = pattern[1:]

    dir_only = pattern.endswith("/")
    pattern = pattern.rstrip("/")
    if not pattern:
        return None

    anchored = "/" in pattern
    pattern = pattern.lstrip("/")
    segments = pattern.split("/")

    regex = "" if anchored else "(?:.*/)?"
    for idx, seg in enumerate(segments):
        last = idx == len(segments) - 1
        if seg == "**":
            regex += ".+" if last else "(?:.*/)?"
        else:
            regex += _segment_to_regex(seg)
            if not last:
                regex += "/"
    return _Rule(re.compile(regex + r"\Z", re.DOTALL), negated, dir_only, source)


class IgnoreMatcher:
    """Decides whether a path (relative to the plugin root) should be left out."""

    def __init__(self, patterns: list[str]) -> None:
        self.__rules = [rule for p in patterns if (rule := _compile(p)) is not None]

    def _match_single(self, rel_path: str, *, is_dir: bool) -> bool:
        ignored = False
        for rule in self.__rules:
            if rule.dir_only and not is_dir:
                continue
            if rule.regex.match(rel_path):
                ignored = not rule.negated
        return ignored

    def is_ignored(self, rel_path: str, *, is_dir: bool = False) -> bool:
        """Return True if the path should be ignored."""
        parts = rel_path.replace("\\", "/").strip("/").split("/")
        # A parent directory that is ignored takes everything below it along
        for depth in range(1, len(parts)):
            if self._match_single("/".join(parts[:depth]), is_dir=True):
                return True
        return self._match_single("/".join(parts), is_dir=is_dir)
