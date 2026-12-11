"""Inspecting a local Laravel Rust project."""

import re
import tomllib
from pathlib import Path

FRONTEND_SOURCE_DIRS = {"js", "ts", "css", "sass", "scss"}


def inspect_project(path: str) -> dict:
    info: dict = {"ok": False, "path": path, "errors": [], "warnings": [], "notes": []}
    root = Path(path or "")
    if not path or not root.is_dir():
        info["errors"].append("Project folder not found.")
        return info

    cargo = root / "Cargo.toml"
    if not cargo.is_file():
        info["errors"].append("No Cargo.toml in this folder. Choose the Laravel Rust project root.")
        return info

    try:
        manifest = tomllib.loads(cargo.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, OSError) as error:
        info["errors"].append(f"Cargo.toml can't be read: {error}")
        return info

    package = manifest.get("package", {}).get("name", "")
    bins = manifest.get("bin", [])
    binary = bins[0].get("name", package) if bins else package
    dependency = manifest.get("dependencies", {}).get("laravel-rust")
    features = dependency.get("features", []) if isinstance(dependency, dict) else []

    lock_version = ""
    lock = root / "Cargo.lock"
    if lock.is_file():
        match = re.search(r'name = "laravel-rust"\nversion = "([^"]+)"', lock.read_text(encoding="utf-8", errors="ignore"))
        lock_version = match.group(1) if match else ""

    sources = ""
    src = root / "src"
    if src.is_dir():
        sources = "\n".join(f.read_text(encoding="utf-8", errors="ignore") for f in src.rglob("*.rs"))

    migrations_dir = root / "database" / "migrations"
    migrations = len(list(migrations_dir.glob("*.rs"))) if migrations_dir.is_dir() else 0

    info.update(
        ok=True,
        package=package,
        binary=binary,
        laravel_rust=lock_version,
        features=features,
        has_lock=lock.is_file(),
        has_env=(root / ".env").is_file(),
        has_env_example=(root / ".env.example").is_file(),
        has_package_json=(root / "package.json").is_file(),
        has_manifest=(root / "public" / "build" / "manifest.json").is_file(),
        has_views=(root / "resources" / "views").is_dir(),
        has_ssr=(root / "bootstrap" / "ssr").is_dir(),
        has_public_index=(root / "public" / "index.php").is_file(),
        migrations=migrations,
        schedule="schedule::tasks" in sources,
        trusts_proxies="trust_proxies" in sources,
    )

    if not binary:
        info["errors"].append("Cargo.toml has no package name.")
        info["ok"] = False
    if "laravel-rust" not in manifest.get("dependencies", {}):
        info["warnings"].append("This project doesn't depend on laravel-rust.")
    if not lock.is_file():
        info["warnings"].append("No Cargo.lock: the build can't use --locked.")
    if not info["trusts_proxies"]:
        info["warnings"].append(
            'The app never calls trust_proxies. Behind the forwarder it will think requests are HTTP. '
            'Add middleware.trust_proxies(["127.0.0.1"]) in src/app.rs.'
        )
    if info["has_public_index"]:
        info["warnings"].append(
            "public/index.php already exists. With the PHP forwarder, LokyForDeploy replaces it on the server "
            "only if it created it."
        )
    if "database-mysql" in features:
        info["notes"].append("Uses the MySQL driver. On a MariaDB server the database URL must start with mariadb://.")
    if info["schedule"]:
        info["notes"].append("Has scheduled tasks: the scheduler cron entry will be installed.")
    return info


def iter_release_files(root: Path):
    """Yield (path on disk, path in the release) for the runtime files the server needs."""
    public = root / "public"
    if public.is_dir():
        for file in public.rglob("*"):
            relative = file.relative_to(root)
            if relative.as_posix() in {"public/hot", "public/storage"} or relative.parts[:2] == ("public", "storage"):
                continue
            if file.is_file():
                yield file, relative.as_posix()

    resources = root / "resources"
    if resources.is_dir():
        for file in resources.rglob("*"):
            relative = file.relative_to(root)
            if len(relative.parts) > 1 and relative.parts[1] in FRONTEND_SOURCE_DIRS:
                continue
            if file.is_file():
                yield file, relative.as_posix()

    ssr = root / "bootstrap" / "ssr"
    if ssr.is_dir():
        for file in ssr.rglob("*"):
            if file.is_file():
                yield file, file.relative_to(root).as_posix()
