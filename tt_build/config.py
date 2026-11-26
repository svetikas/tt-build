import json
import os
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

CONFIG_FILENAME = "tt-build.jsonc"
TEMPLATE_PATH = Path(__file__).resolve().parent / "templates" / CONFIG_FILENAME


class ConfigError(Exception):
    """Raised when a tt-build.jsonc file cannot be read or is invalid."""


class BuildConfig(BaseModel):
    """Schema of tt-build.jsonc. Unknown options are rejected so typos are caught."""

    model_config = ConfigDict(extra="forbid", strict=True)

    # gitignore-style patterns, matched against paths relative to the plugin root
    ignore: list[str] = Field(default_factory=list)


def strip_jsonc(text: str) -> str:
    """
    Convert JSONC to plain JSON by removing comments and trailing commas.

    Comments are replaced by whitespace and newlines are preserved, so line numbers
    in JSON parse errors still match the original file.
    """
    out: list[str] = []
    i, n = 0, len(text)
    in_str = False
    while i < n:
        ch = text[i]
        if in_str:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == '"':
                in_str = False
            i += 1
        elif ch == '"':
            in_str = True
            out.append(ch)
            i += 1
        elif text.startswith("//", i):
            while i < n and text[i] != "\n":
                i += 1
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            if end == -1:
                raise ConfigError("unterminated /* comment")
            out.extend("\n" if c == "\n" else " " for c in text[i:end + 2])
            i = end + 2
        else:
            out.append(ch)
            i += 1

    # Second pass: drop trailing commas (comments are already gone).
    cleaned = "".join(out)
    result: list[str] = []
    in_str = False
    i, n = 0, len(cleaned)
    while i < n:
        ch = cleaned[i]
        if in_str:
            result.append(ch)
            if ch == "\\" and i + 1 < n:
                result.append(cleaned[i + 1])
                i += 2
                continue
            if ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
            result.append(ch)
        elif ch == ",":
            j = i + 1
            while j < n and cleaned[j] in " \t\r\n":
                j += 1
            if j < n and cleaned[j] in "]}":
                pass  # trailing comma, skip it
            else:
                result.append(ch)
        else:
            result.append(ch)
        i += 1
    return "".join(result)


def load_config_file(path: str) -> BuildConfig:
    """Read and validate a tt-build.jsonc file. Raises ConfigError on any problem."""
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            raw = f.read()
    except OSError as e:
        raise ConfigError(f"could not read {path}: {e.strerror or e}") from e

    try:
        data = json.loads(strip_jsonc(raw))
    except (json.JSONDecodeError, ConfigError) as e:
        raise ConfigError(f"{path} is not valid JSONC: {e}") from e

    if not isinstance(data, dict):
        raise ConfigError(f"{path} must contain a JSON object at the top level")

    try:
        return BuildConfig.model_validate(data)
    except ValidationError as e:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in err['loc']) or 'config'}: {err['msg']}" for err in e.errors()
        )
        raise ConfigError(f"{path} is invalid: {problems}") from e


def find_config_file(plugin_dir: str) -> str | None:
    """Return the path of tt-build.jsonc in plugin_dir, or None if it doesn't exist."""
    candidate = os.path.join(plugin_dir, CONFIG_FILENAME)
    return candidate if os.path.isfile(candidate) else None


def write_template(plugin_dir: str, force: bool = False) -> str:
    """Copy the default tt-build.jsonc template into plugin_dir and return its path."""
    target = os.path.join(plugin_dir, CONFIG_FILENAME)
    if os.path.exists(target) and not force:
        raise ConfigError(f"{target} already exists (use --force to overwrite)")
    try:
        content = TEMPLATE_PATH.read_text(encoding="utf-8")
        with open(target, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)
    except OSError as e:
        raise ConfigError(f"could not write {target}: {e.strerror or e}") from e
    return target
