"""Deployment profiles, kept as JSON. Passwords never go into these files."""

import json
import os
import re
import sys
from pathlib import Path

try:
    import keyring
    from keyring.errors import KeyringError
except ImportError:  # keyring is optional
    keyring = None
    KeyringError = Exception

SERVICE = "LokyForDeploy"
SECRET_FIELDS = ("password", "db_password")

DEFAULTS: dict = {
    "name": "",
    # Project
    "project_path": "",
    "build_mode": "wsl" if os.name == "nt" else "native",
    "wsl_distro": "",
    "cargo_jobs": 4,
    "build_frontend": True,
    "frontend_command": "npm run build",
    # Server
    "ssh_command": "",
    "host": "",
    "port": 22,
    "username": "",
    "key_path": "",
    "remember_secrets": False,
    # Deploy
    "deploy_kind": "new",
    # Application
    "domain": "",
    "create_subdomain": True,
    "app_url": "",
    "remote_dir": "",
    "binary_name": "",
    "app_port": 18080,
    "worker_threads": 4,
    "proxy_mode": "php",
    "install_scheduler": True,
    "run_migrations": True,
    "backup_before_migrate": True,
    # Database
    "db_mode": "existing",
    "db_driver": "auto",
    "db_host": "127.0.0.1",
    "db_port": 3306,
    "db_name": "",
    "db_user": "",
    # Environment
    "replace_env": False,
    "env_extra": "",
    # History
    "last_deploy": None,
}


def data_dir() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
        return base / "LokyForDeploy"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "LokyForDeploy"
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "lokyfordeploy"


def cache_dir() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
        return base / "LokyForDeploy"
    return Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "lokyfordeploy"


def stage_dir() -> Path:
    """Where releases are packaged. Outside AppData so WSL sees it even under the Microsoft Store Python,
    which redirects AppData writes into its own sandbox."""
    return Path.home() / ".lokyfordeploy" / "stage"


def known_hosts_path() -> str:
    return str(data_dir() / "known_hosts")


def slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")
    return slug or "project"


def _profiles_dir() -> Path:
    path = data_dir() / "profiles"
    path.mkdir(parents=True, exist_ok=True)
    return path


def list_profiles() -> list[dict]:
    items = []
    for file in sorted(_profiles_dir().glob("*.json")):
        try:
            data = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        items.append({"slug": file.stem, "name": data.get("name") or file.stem, "domain": data.get("domain", "")})
    return items


def load_profile(slug: str) -> dict:
    file = _profiles_dir() / f"{slugify(slug)}.json"
    data = dict(DEFAULTS)
    if file.is_file():
        data.update(json.loads(file.read_text(encoding="utf-8")))
    if data.get("remember_secrets"):
        for field in SECRET_FIELDS:
            data[field] = get_secret(slugify(data.get("name") or slug), field)
    return data


def save_profile(profile: dict) -> str:
    slug = slugify(profile.get("name", ""))
    clean = {key: profile.get(key, default) for key, default in DEFAULTS.items()}
    clean["name"] = profile.get("name") or slug
    (_profiles_dir() / f"{slug}.json").write_text(json.dumps(clean, indent=2), encoding="utf-8")
    for field in SECRET_FIELDS:
        if profile.get("remember_secrets") and profile.get(field):
            set_secret(slug, field, profile[field])
        elif not profile.get("remember_secrets"):
            delete_secret(slug, field)
    return slug


def delete_profile(slug: str) -> None:
    slug = slugify(slug)
    file = _profiles_dir() / f"{slug}.json"
    if file.is_file():
        file.unlink()
    for field in SECRET_FIELDS:
        delete_secret(slug, field)


def record_deploy(profile: dict, status: str, when: str, kind: str = "") -> None:
    slug = slugify(profile.get("name", ""))
    file = _profiles_dir() / f"{slug}.json"
    if not file.is_file():
        return
    data = json.loads(file.read_text(encoding="utf-8"))
    data["last_deploy"] = {"status": status, "time": when, "kind": kind}
    if status == "ok" and kind == "new":
        data["deploy_kind"] = "update"  # the next deploy of this project is an update
    file.write_text(json.dumps(data, indent=2), encoding="utf-8")


def get_secret(slug: str, field: str) -> str:
    if not keyring:
        return ""
    try:
        return keyring.get_password(SERVICE, f"{slug}:{field}") or ""
    except KeyringError:
        return ""


def set_secret(slug: str, field: str, value: str) -> None:
    if not keyring:
        return
    try:
        keyring.set_password(SERVICE, f"{slug}:{field}", value)
    except KeyringError:
        pass


def delete_secret(slug: str, field: str) -> None:
    if not keyring:
        return
    try:
        keyring.delete_password(SERVICE, f"{slug}:{field}")
    except Exception:
        pass
