"""Reading and writing `.env` files while keeping their comments and order."""

import base64
import os
import re
import secrets
import string

_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$")
SECRET_KEY = re.compile(r"PASSWORD|SECRET|KEY|TOKEN|DATABASE_URL", re.IGNORECASE)


def parse(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in text.splitlines():
        match = _LINE.match(line)
        if match:
            values[match.group(1)] = _unquote(match.group(2).strip())
    return values


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def format_value(value: str) -> str:
    if value == "":
        return ""
    if re.search(r"[\s#]", value):
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return value


def set_values(text: str, values: dict[str, str]) -> str:
    """Replace each key's existing line, or append it, keeping everything else as is."""
    lines = text.replace("\r\n", "\n").split("\n")
    remaining = dict(values)
    for i, line in enumerate(lines):
        match = _LINE.match(line)
        if match and match.group(1) in remaining:
            key = match.group(1)
            lines[i] = f"{key}={format_value(remaining.pop(key))}"
    while lines and lines[-1].strip() == "":
        lines.pop()
    if remaining:
        lines.append("")
        lines.append("# Added by LokyForDeploy")
        lines.extend(f"{key}={format_value(value)}" for key, value in remaining.items())
    return "\n".join(lines) + "\n"


def parse_extra(text: str) -> dict[str, str]:
    """Extra variables typed in the app, one KEY=VALUE per line."""
    return parse(text or "")


def mask(text: str) -> str:
    out = []
    for line in text.splitlines():
        match = _LINE.match(line)
        if match and SECRET_KEY.search(match.group(1)) and match.group(2).strip():
            out.append(f"{match.group(1)}=••••••••")
        else:
            out.append(line)
    return "\n".join(out) + "\n"


def generate_app_key() -> str:
    return "base64:" + base64.b64encode(os.urandom(32)).decode()


def generate_password(length: int = 28) -> str:
    alphabet = string.ascii_letters + string.digits
    while True:
        value = "".join(secrets.choice(alphabet) for _ in range(length))
        if any(c.islower() for c in value) and any(c.isupper() for c in value) and any(c.isdigit() for c in value):
            return value
