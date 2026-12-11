"""The deployment pipeline and the server tools, run in a background thread as a Job."""

import hashlib
import io
import json
import tarfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from . import build, config, envfile, templates
from .project import inspect_project, iter_release_files
from .remote import Cancelled, Remote, RemoteError, q

STEPS = [
    ("connect", "Connect to the server"),
    ("domain", "Subdomain and SSL"),
    ("frontend", "Build the frontend"),
    ("build", "Build the Linux binary"),
    ("package", "Package the release"),
    ("upload", "Upload and unpack"),
    ("database", "Prepare the database"),
    ("env", "Production .env"),
    ("install", "Install binary, supervisor and cron"),
    ("migrate", "Run migrations"),
    ("restart", "Start the server"),
    ("verify", "Check the live site"),
]

TOOLS = {
    "test": "Test the connection",
    "status": "Server status",
    "start": "Start the server",
    "restart": "Restart the server",
    "stop": "Stop the server",
    "logs": "Application logs",
    "migrate": "Run migrations",
    "backup_db": "Back up the database",
    "rollback": "Roll back to the previous binary",
    "subdomain": "Create the subdomain",
}


class DeployError(Exception):
    pass


class Job:
    def __init__(self, kind: str, title: str, steps: list[tuple[str, str]] | None = None):
        self.id = uuid.uuid4().hex
        self.kind = kind
        self.title = title
        self.lock = threading.Lock()
        self.logs: list[dict] = []
        self.steps = [{"id": sid, "label": label, "status": "pending", "detail": ""} for sid, label in (steps or [])]
        self.running = True
        self.cancel_requested = False
        self.status = "running"
        self.summary = ""
        self.data: dict = {}
        self.started = time.time()

    def log(self, level: str, text: str) -> None:
        with self.lock:
            self.logs.append({"t": datetime.now().strftime("%H:%M:%S"), "level": level, "text": text})

    def step(self, sid: str, status: str, detail: str = "") -> None:
        with self.lock:
            for step in self.steps:
                if step["id"] == sid:
                    step["status"] = status
                    step["detail"] = detail

    def finish(self, status: str, summary: str) -> None:
        with self.lock:
            self.status = status
            self.summary = summary
            self.running = False

    def snapshot(self, cursor: int) -> dict:
        with self.lock:
            return {
                "id": self.id,
                "kind": self.kind,
                "title": self.title,
                "logs": self.logs[cursor:],
                "cursor": len(self.logs),
                "steps": [dict(step) for step in self.steps],
                "running": self.running,
                "status": self.status,
                "summary": self.summary,
                "data": dict(self.data),
                "elapsed": round(time.time() - self.started),
            }


# ---------------------------------------------------------------- validation


KINDS = {"update": "Update an existing app", "new": "New project"}


def validate(profile: dict, for_deploy: bool) -> list[str]:
    errors = []
    if not profile.get("host") or not profile.get("username"):
        errors.append("Server: fill in the SSH host and username.")
    if not profile.get("password") and not profile.get("key_path"):
        errors.append("Server: enter the SSH password or choose a private key.")
    if not for_deploy:
        return errors
    if not profile.get("project_path"):
        errors.append("Project: choose the Laravel Rust project folder.")
    if not profile.get("domain"):
        errors.append("Application: enter the domain, e.g. api.example.com.")
    if not profile.get("remote_dir"):
        errors.append("Application: enter the app folder on the server, e.g. ~/apps/my-api.")
    try:
        port = int(profile.get("app_port") or 0)
        if not 1024 <= port <= 65535:
            errors.append("Application: the local port must be between 1024 and 65535.")
    except ValueError:
        errors.append("Application: the local port must be a number.")
    if profile.get("deploy_kind") == "update":
        return errors  # the server .env already holds the database settings
    if profile.get("db_mode") in {"existing", "create"} and not profile.get("db_name"):
        errors.append("Database: enter the database name, or choose 'No database'.")
    if profile.get("db_mode") in {"existing", "create"} and not profile.get("db_user"):
        errors.append("Database: enter the database user.")
    if profile.get("db_mode") == "existing" and not profile.get("db_password"):
        errors.append("Database: enter the password of the existing database user.")
    return errors


def app_url(profile: dict) -> str:
    url = (profile.get("app_url") or "").strip().rstrip("/")
    return url or f"https://{profile.get('domain', '').strip()}"


# ---------------------------------------------------------------- shared helpers


def connect(job: Job, profile: dict) -> Remote:
    job.log("info", f"Connecting to {profile['username']}@{profile['host']}:{profile.get('port') or 22}")
    remote = Remote(
        profile["host"],
        int(profile.get("port") or 22),
        profile["username"],
        password=profile.get("password") or None,
        key_path=profile.get("key_path") or None,
        known_hosts=config.known_hosts_path(),
        log=job.log,
        cancelled=lambda: job.cancel_requested,
    )
    remote.connect()
    job.log("ok", f"Connected. Home folder: {remote.home}")
    return remote


FACTS_SCRIPT = r"""
echo "user=$(id -un)"
echo "arch=$(uname -m)"
echo "glibc=$(ldd --version 2>/dev/null | head -1 | grep -oE '[0-9]+\.[0-9]+$')"
echo "nproc=$(nproc 2>/dev/null)"
for t in uapi crontab curl php flock setsid tar sha256sum; do
  if command -v "$t" >/dev/null 2>&1; then echo "has_$t=1"; else echo "has_$t=0"; fi
done
if command -v mariadb >/dev/null 2>&1; then echo "db_client=$(mariadb --version 2>/dev/null | head -1)";
elif command -v mysql >/dev/null 2>&1; then echo "db_client=$(mysql --version 2>/dev/null | head -1)"; fi
"""


def uapi(remote: Remote, module: str, function: str, **args) -> dict:
    parts = " ".join(f"{key}={q(quote(str(value), safe=''))}" for key, value in args.items())
    result = remote.run(f"uapi --output=json {module} {function} {parts}", check=False, timeout=120)
    try:
        payload = json.loads(result.out)["result"]
    except (ValueError, KeyError, TypeError) as error:
        raise RemoteError(f"cPanel UAPI {module}::{function} gave no JSON answer: {result.err.strip()[:200]}") from error
    return payload


def server_facts(remote: Remote, domain: str) -> dict:
    facts: dict = {"home": remote.home}
    for line in remote.run(FACTS_SCRIPT, check=False).out.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            facts[key.strip()] = value.strip()
    facts["mariadb"] = "mariadb" in facts.get("db_client", "").lower()
    facts["docroot"] = ""
    facts["domain_found"] = None
    if facts.get("has_uapi") == "1" and domain:
        try:
            data = uapi(remote, "DomainInfo", "single_domain_data", domain=domain)
            if data.get("status") == 1 and data.get("data"):
                facts["docroot"] = data["data"].get("documentroot", "")
                facts["domain_found"] = True
            else:
                facts["domain_found"] = False
        except RemoteError:
            pass
    return facts


def describe_facts(job: Job, facts: dict) -> None:
    job.log("info", f"Server: {facts.get('arch', '?')}, glibc {facts.get('glibc', '?')}, {facts.get('nproc', '?')} CPU cores")
    if facts.get("db_client"):
        job.log("info", f"Database client: {facts['db_client']}")
    missing = [t for t in ("crontab", "curl", "flock", "setsid", "tar") if facts.get(f"has_{t}") == "0"]
    if missing:
        job.log("warn", "Missing on the server: " + ", ".join(missing))
    if facts.get("docroot"):
        job.log("info", f"Document root of the domain: {facts['docroot']}")
    elif facts.get("domain_found") is False:
        job.log("warn", "This domain doesn't exist in the cPanel account yet. A New project deploy creates it as a subdomain (or use Server tools).")


def wait_for_health(remote: Remote, port: int, domain: str, seconds: int = 25) -> str:
    script = f"""
for i in $(seq 1 {seconds}); do
  code=$(curl -s -o /dev/null -m 3 -w '%{{http_code}}' -H {q('Host: ' + domain)} http://127.0.0.1:{int(port)}/up || true)
  if [ "$code" = "200" ]; then echo "200"; exit 0; fi
  sleep 1
done
echo "${{code:-000}}"
"""
    return remote.run(script, check=False, timeout=seconds + 30).out.strip().splitlines()[-1:] or ["000"]


def app_paths(remote: Remote, profile: dict, binary: str) -> dict:
    app = remote.resolve(profile["remote_dir"])
    if app in {remote.home, "/", ""}:
        raise DeployError("The app folder can't be your home folder. Use something like ~/apps/my-api.")
    return {"app": app, "bin": binary, "supervise": f"{app}/supervise.sh"}


def binary_name(profile: dict) -> str:
    name = (profile.get("binary_name") or "").strip()
    if name:
        return name
    info = inspect_project(profile.get("project_path", ""))
    if not info.get("ok"):
        raise DeployError("Can't read the binary name: " + "; ".join(info.get("errors", [])))
    return info["binary"]


def remote_binary(profile: dict) -> str:
    """The installed binary's name on the server; set on the Application page or read from the project."""
    try:
        return binary_name(profile)
    except DeployError:
        return "app"


BACKUP_DB_SCRIPT = r"""
set -e
cd "$APP"
[ -f .env ] || { echo "No .env in $APP"; exit 2; }
URL=$(grep -E '^DATABASE_URL=' .env | tail -n1 | cut -d= -f2- | sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//")
case "$URL" in mysql://*|mariadb://*) ;; *) echo "DATABASE_URL is not a MySQL/MariaDB URL; nothing to back up."; exit 0;; esac
re='^[a-z]+://([^:@/]+)(:([^@]*))?@([^:/]+)(:([0-9]+))?/([^?]+)'
if [[ ! $URL =~ $re ]]; then echo "Can't read DATABASE_URL"; exit 2; fi
dec() { printf '%b' "${1//%/\\x}"; }
U=$(dec "${BASH_REMATCH[1]}"); P=$(dec "${BASH_REMATCH[3]}"); H="${BASH_REMATCH[4]}"; PORT="${BASH_REMATCH[6]:-3306}"; D=$(dec "${BASH_REMATCH[7]}")
DUMP=$(command -v mariadb-dump || command -v mysqldump)
mkdir -p "$HOME/db-backups"; chmod 700 "$HOME/db-backups"
F="$HOME/db-backups/$D-$(date +%F-%H%M%S).sql"
MYSQL_PWD="$P" "$DUMP" -h "$H" -P "$PORT" -u "$U" --single-transaction --routines --no-tablespaces "$D" > "$F"
gzip -f "$F"
echo "Backup saved: $F.gz ($(du -h "$F.gz" | cut -f1))"
"""


def backup_database(job: Job, remote: Remote, app: str) -> None:
    job.log("info", "Backing up the database before touching it")
    remote.run(f"APP={q(app)}\n" + BACKUP_DB_SCRIPT, on_line=lambda line: job.log("out", line), timeout=1800)


# ---------------------------------------------------------------- environment


def compose_env(profile: dict, database_url: str | None, existing_key: str | None = None) -> tuple[str, list[str]]:
    """The production .env built from the project's .env (or .env.example) plus the deployment settings."""
    notes = []
    root = Path(profile.get("project_path") or ".")
    template = ""
    for name in (".env", ".env.example"):
        file = root / name
        if file.is_file():
            template = file.read_text(encoding="utf-8", errors="replace")
            notes.append(f"Based on the project's {name}.")
            break
    if not template:
        notes.append("The project has no .env or .env.example; starting from an empty file.")

    values = {
        "APP_ENV": "production",
        "APP_DEBUG": "false",
        "APP_URL": app_url(profile),
        "APP_KEY": existing_key or envfile.generate_app_key(),
        "SERVER_HOST": "127.0.0.1",
        "SERVER_PORT": str(int(profile.get("app_port") or 18080)),
        "TOKIO_WORKER_THREADS": str(int(profile.get("worker_threads") or 4)),
    }
    if database_url:
        values["DATABASE_URL"] = database_url
    values.update(envfile.parse_extra(profile.get("env_extra", "")))
    return envfile.set_values(template, values), notes


def database_url(profile: dict, mariadb: bool, password: str) -> str:
    driver = profile.get("db_driver") or "auto"
    if driver == "auto":
        driver = "mariadb" if mariadb else "mysql"
    user = quote(profile["db_user"], safe="")
    secret = quote(password, safe="")
    host = profile.get("db_host") or "127.0.0.1"
    port = int(profile.get("db_port") or 3306)
    return f"{driver}://{user}:{secret}@{host}:{port}/{quote(profile['db_name'], safe='')}"


# ---------------------------------------------------------------- deploy


class Deployment:
    def __init__(self, job: Job, profile: dict):
        self.job = job
        self.p = profile
        self.slug = config.slugify(profile.get("name") or "project")
        self.stage = config.stage_dir() / self.slug
        self.remote: Remote | None = None
        self.facts: dict = {}
        self.info: dict = {}
        self.binary = ""
        self.paths: dict = {}
        self.sha = ""
        self.build_facts: dict = {}
        self.database_url: str | None = None
        self.port = int(profile.get("app_port") or 18080)
        self.kind = profile.get("deploy_kind") if profile.get("deploy_kind") in KINDS else "update"

    def log(self, level: str, text: str) -> None:
        self.job.log(level, text)

    def check_cancel(self) -> None:
        if self.job.cancel_requested:
            raise Cancelled()

    def run(self) -> None:
        handlers = {
            "connect": self.step_connect,
            "domain": self.step_domain,
            "frontend": self.step_frontend,
            "build": self.step_build,
            "package": self.step_package,
            "upload": self.step_upload,
            "database": self.step_database,
            "env": self.step_env,
            "install": self.step_install,
            "migrate": self.step_migrate,
            "restart": self.step_restart,
            "verify": self.step_verify,
        }
        current = ""
        try:
            for sid, label in STEPS:
                current = sid
                self.check_cancel()
                self.job.step(sid, "running")
                self.log("step", label)
                outcome = handlers[sid]()
                status, detail = outcome if isinstance(outcome, tuple) else ("done", outcome or "")
                self.job.step(sid, status, detail)
            url = app_url(self.p)
            self.job.finish("ok", f"{'Updated' if self.kind == 'update' else 'Deployed'} {url}")
            self.log("ok", f"Deployment finished. {url} is live.")
        except Cancelled:
            self.job.step(current, "failed", "Cancelled")
            self.job.finish("cancelled", "Deployment cancelled.")
            self.log("warn", "Cancelled.")
        except (DeployError, RemoteError, build.BuildError, OSError) as error:
            self.job.step(current, "failed", str(error))
            self.job.finish("failed", str(error))
            self.log("error", str(error))
        finally:
            for step in self.job.steps:
                if step["status"] == "pending":
                    step["status"] = "skipped"
            if self.remote:
                self.remote.close()
            config.record_deploy(self.p, self.job.status, datetime.now().strftime("%Y-%m-%d %H:%M"), self.kind)

    # -- steps

    def step_connect(self):
        errors = validate(self.p, for_deploy=True)
        if errors:
            raise DeployError(" ".join(errors))
        self.info = inspect_project(self.p["project_path"])
        if not self.info.get("ok"):
            raise DeployError("Project: " + " ".join(self.info.get("errors", [])))
        for warning in self.info.get("warnings", []):
            self.log("warn", warning)
        self.binary = (self.p.get("binary_name") or "").strip() or self.info["binary"]

        self.remote = connect(self.job, self.p)
        self.facts = server_facts(self.remote, self.p["domain"])
        describe_facts(self.job, self.facts)
        if self.facts.get("arch") and self.facts["arch"] != "x86_64":
            raise DeployError(f"The server is {self.facts['arch']}; this tool builds x86_64 binaries.")
        self.paths = app_paths(self.remote, self.p, self.binary)
        app = self.paths["app"]
        self.log("info", f"App folder: {app}")
        if "/public_html" in app:
            self.log("warn", "The app folder is inside public_html. Keep it outside so .env can't be downloaded.")
        docroot = self.facts.get("docroot")
        if docroot and docroot.rstrip("/") != f"{app}/public":
            self.log(
                "warn",
                f"The domain serves {docroot}, not {app}/public. Point the document root to {app}/public "
                "in cPanel (Domains), or change the app folder to match.",
            )

        deployed = self.remote.exists(f"{app}/.env") and self.remote.exists(f"{app}/{self.binary}")
        if self.kind == "update":
            if not deployed:
                raise DeployError(
                    f"Nothing is deployed in {app} yet (no .env or {self.binary}). Choose 'New project' for the first deploy."
                )
            self.log("info", "Update: the server .env, storage and database are kept as they are.")
        else:
            if deployed:
                self.log("warn", f"{app} already holds a deployed app; it will be updated and its .env kept.")
            else:
                free = find_free_port(self.remote, self.port)
                if free != self.port:
                    self.log("info", f"Port {self.port} is taken on the server; this app will use {free}.")
                    self.port = free
                    self.p["app_port"] = free
                    self.job.data["app_port"] = free
        return f"{self.p['username']}@{self.p['host']}"

    def step_domain(self):
        if self.kind == "update":
            return "skipped", "Update keeps the domain"
        if not self.p.get("create_subdomain"):
            return "skipped", "Turned off"
        if self.facts.get("has_uapi") != "1":
            raise DeployError("This server has no cPanel uapi command, so the subdomain can't be created here.")
        created = create_subdomain(self.job, self.remote, self.p, self.paths["app"])
        if created:
            request_ssl(self.job, self.remote)
            return "Created, SSL requested"
        return "Already exists"

    def step_frontend(self):
        if not self.p.get("build_frontend"):
            if not self.info.get("has_manifest"):
                self.log("warn", "Frontend build is off and public/build/manifest.json is missing.")
            return "skipped", "Turned off"
        if not self.info.get("has_package_json"):
            return "skipped", "No package.json"
        build.build_frontend(
            self.p["project_path"],
            self.p.get("frontend_command") or "npm run build",
            lambda line: self.log("out", line),
            lambda: self.job.cancel_requested,
        )
        return "Assets built"

    def step_build(self):
        output = self.stage / self.binary
        # Cargo's binary name; it's installed on the server as self.binary (the "Binary name" setting).
        self.build_facts = build.build_rust(
            project=self.p["project_path"],
            binary=self.info["binary"],
            slug=self.slug,
            mode=self.p.get("build_mode") or "wsl",
            distro=self.p.get("wsl_distro") or "",
            jobs=int(self.p.get("cargo_jobs") or 4),
            output=output,
            on_line=lambda line: self.log("out", line),
            cancelled=lambda: self.job.cancel_requested,
        )
        built = build.version_tuple(self.build_facts.get("glibc", ""))
        server = build.version_tuple(self.facts.get("glibc", ""))
        if built and server and built > server:
            raise DeployError(
                f"The binary was built against glibc {self.build_facts['glibc']} but the server has glibc "
                f"{self.facts['glibc']}. Build in an older Linux (WSL distribution) matching the server."
            )
        self.sha = hashlib.sha256(output.read_bytes()).hexdigest()
        size = output.stat().st_size / 1_048_576
        return f"{self.binary} · {size:.1f} MB"

    def step_package(self):
        root = Path(self.p["project_path"])
        mode = self.p.get("proxy_mode") or "php"
        injected: dict[str, tuple[str, int]] = {
            "supervise.sh": (templates.render(templates.SUPERVISE, app=self.paths["app"], bin=self.binary), 0o755),
        }
        port, domain = self.port, self.p["domain"]
        if mode == "php":
            injected["public/index.php"] = (templates.render(templates.FORWARDER, port=port, domain=domain), 0o644)
            injected["public/.htaccess"] = (templates.HTACCESS_PHP, 0o644)
        elif mode == "htaccess":
            injected["public/.htaccess"] = (templates.render(templates.HTACCESS_PROXY, port=port), 0o644)

        for name in ("public/index.php", "public/.htaccess"):
            local = root / name
            if name in injected and local.is_file() and templates.MARKER not in local.read_text(errors="ignore"):
                raise DeployError(
                    f"The project has its own {name}, which the chosen proxy mode would replace. "
                    "Remove it or choose 'No proxy files' on the Application page."
                )

        self.stage.mkdir(parents=True, exist_ok=True)
        archive = self.stage / "release.tgz"
        count = 0
        with tarfile.open(archive, "w:gz") as tar:
            for file, name in iter_release_files(root):
                if name in injected:
                    continue
                self.check_cancel()
                _add_bytes(tar, name, file.read_bytes(), 0o644)
                count += 1
            for name, (text, mode_bits) in injected.items():
                _add_bytes(tar, name, text.encode("utf-8"), mode_bits)
            with open(self.stage / self.binary, "rb") as handle:
                info = tarfile.TarInfo(f"{self.binary}.new")
                info.size = (self.stage / self.binary).stat().st_size
                info.mode = 0o755
                info.mtime = int(time.time())
                tar.addfile(info, handle)
        size = archive.stat().st_size / 1_048_576
        self.log("info", f"{count} app files + binary, {size:.1f} MB compressed")
        return f"{size:.1f} MB"

    def step_upload(self):
        app = self.paths["app"]
        self.remote.run(
            f"mkdir -p {q(app)}/storage/app/public {q(app)}/storage/logs {q(app)}/.lokyfordeploy && chmod 700 {q(app)}/.lokyfordeploy"
        )
        archive = self.stage / "release.tgz"
        target = f"{app}/.lokyfordeploy/release.tgz"
        total = archive.stat().st_size
        marks = {"next": 0}

        def progress(sent: int, size: int):
            percent = int(sent * 100 / max(size, 1))
            if percent >= marks["next"]:
                self.log("info", f"Uploading… {percent}%")
                marks["next"] = percent + 20
            if self.job.cancel_requested:
                raise Cancelled()

        self.log("info", f"Uploading {total / 1_048_576:.1f} MB to {target}")
        self.remote.put_file(str(archive), target, progress)
        result = self.remote.run(
            f"""
set -e
cd {q(app)}
rm -rf public/build
tar -xzf .lokyfordeploy/release.tgz -C {q(app)}
rm -f .lokyfordeploy/release.tgz
sha256sum {q(self.binary + '.new')} | cut -d' ' -f1
"""
        )
        remote_sha = result.out.strip().splitlines()[-1]
        if remote_sha != self.sha:
            raise DeployError("The uploaded binary's checksum doesn't match. Try deploying again.")
        self.log("ok", "Checksum verified")
        return "Unpacked and verified"

    def step_database(self):
        if self.kind == "update":
            return "skipped", "Using the server .env"
        mode = self.p.get("db_mode") or "none"
        if mode == "none":
            return "skipped", "No database"
        password = self.p.get("db_password") or ""
        name, user = self.p["db_name"].strip(), self.p["db_user"].strip()

        if mode == "create":
            if self.facts.get("has_uapi") != "1":
                raise DeployError("This server has no cPanel uapi command, so the database can't be created here.")
            restrictions = uapi(self.remote, "Mysql", "get_restrictions")
            prefix = (restrictions.get("data") or {}).get("prefix", "")
            if prefix and not name.startswith(prefix):
                name = prefix + name
            if prefix and not user.startswith(prefix):
                user = prefix + user
            self.p["db_name"], self.p["db_user"] = name, user
            self.job.data["db_name"], self.job.data["db_user"] = name, user

            databases = uapi(self.remote, "Mysql", "list_databases").get("data") or []
            if any(item.get("database") == name for item in databases):
                self.log("info", f"Database {name} already exists; keeping it and its data.")
            else:
                self._uapi_ok(uapi(self.remote, "Mysql", "create_database", name=name), "create the database")
                self.log("ok", f"Created database {name}")

            users = uapi(self.remote, "Mysql", "list_users").get("data") or []
            if any(item.get("user") == user for item in users):
                self.log("info", f"Database user {user} already exists; keeping its password.")
                if not password:
                    raise DeployError(f"The user {user} exists: enter its password on the Database page.")
            else:
                if not password:
                    password = envfile.generate_password()
                    self.p["db_password"] = password
                    self.job.data["db_password"] = password
                    self.log("info", "Generated a strong password for the new database user.")
                self._uapi_ok(uapi(self.remote, "Mysql", "create_user", name=user, password=password), "create the user")
                self.log("ok", f"Created database user {user}")
            self._uapi_ok(
                uapi(self.remote, "Mysql", "set_privileges_on_database", user=user, database=name, privileges="ALL PRIVILEGES"),
                "grant privileges",
            )

        self.p["db_password"] = password
        client = "mariadb" if self.facts.get("mariadb") else "mysql"
        check = self.remote.run(
            f"MYSQL_PWD={q(password)} {client} -h {q(self.p.get('db_host') or '127.0.0.1')} "
            f"-P {int(self.p.get('db_port') or 3306)} -u {q(user)} {q(name)} -N -e 'SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = DATABASE()'",
            check=False,
        )
        if check.code != 0:
            raise DeployError(f"Can't log in to database {name} as {user}: {check.err.strip()[:200]}")
        tables = check.out.strip() or "0"
        self.log("ok", f"Database {name} reachable ({tables} tables)")
        self.database_url = database_url(self.p, bool(self.facts.get("mariadb")), password)
        return f"{name} · {tables} tables"

    @staticmethod
    def _uapi_ok(result: dict, action: str) -> None:
        if result.get("status") != 1:
            errors = "; ".join(result.get("errors") or []) or "unknown error"
            raise DeployError(f"cPanel couldn't {action}: {errors}")

    def step_env(self):
        app = self.paths["app"]
        target = f"{app}/.env"
        existing = self.remote.run(f"cat {q(target)} 2>/dev/null || true", check=False).out
        existing_values = envfile.parse(existing) if existing.strip() else {}

        if existing.strip() and (self.kind == "update" or not self.p.get("replace_env")):
            additions = {}
            for key, value in (
                ("SERVER_HOST", "127.0.0.1"),
                ("SERVER_PORT", str(self.port)),
                ("TOKIO_WORKER_THREADS", str(int(self.p.get("worker_threads") or 4))),
            ):
                if key not in existing_values:
                    additions[key] = value
            if self.database_url and "DATABASE_URL" not in existing_values:
                additions["DATABASE_URL"] = self.database_url
            if additions:
                self.remote.put_text(target, envfile.set_values(existing, additions), 0o600)
                self.log("info", "Added to the server .env: " + ", ".join(additions))
            server_port = existing_values.get("SERVER_PORT")
            if server_port and server_port.isdigit() and int(server_port) != self.port:
                self.log("warn", f"The server .env uses port {server_port}; using it instead of {self.port}.")
                self.port = int(server_port)
                self._rewrite_proxy_files()
            url = existing_values.get("DATABASE_URL", "")
            if url.startswith("mysql://") and self.facts.get("mariadb"):
                self.log("warn", "The server .env uses mysql:// on a MariaDB server. Use mariadb:// or sessions may fail.")
            if existing_values.get("APP_DEBUG", "").lower() == "true":
                self.log("warn", "APP_DEBUG is true on the server. Set it to false in production.")
            return "Kept the server .env"

        if existing.strip():
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            self.remote.run(f"cp -p {q(target)} {q(target + '.backup-' + stamp)}")
            self.log("info", f"Backed up the old .env to .env.backup-{stamp}")
        text, notes = compose_env(self.p, self.database_url, existing_values.get("APP_KEY"))
        for note in notes:
            self.log("info", note)
        self.remote.put_text(target, text, 0o600)
        self.log("ok", "Wrote the production .env (only you can read it)")
        return "Created" if not existing.strip() else "Replaced (backup kept)"

    def _rewrite_proxy_files(self) -> None:
        app, mode = self.paths["app"], self.p.get("proxy_mode") or "php"
        if mode == "php":
            text = templates.render(templates.FORWARDER, port=self.port, domain=self.p["domain"])
            self.remote.put_text(f"{app}/public/index.php", text, 0o644)
        elif mode == "htaccess":
            self.remote.put_text(f"{app}/public/.htaccess", templates.render(templates.HTACCESS_PROXY, port=self.port), 0o644)

    def step_install(self):
        app, binary = self.paths["app"], self.binary
        marker = f"lokyfordeploy:{self.slug}"
        schedule_line = (
            f"* * * * * cd {app} && ./{binary} schedule:run >> storage/logs/schedule.log 2>&1 # {marker}"
            if self.p.get("install_scheduler")
            else ""
        )
        script = f"""
set -e
cd {q(app)}
find public resources -type d -exec chmod 755 {{}} + 2>/dev/null || true
find public resources -type f -exec chmod 644 {{}} + 2>/dev/null || true
chmod 755 supervise.sh
if [ -f {q(binary)} ]; then cp -p {q(binary)} {q(binary + '.previous')}; echo "Kept the previous binary as {binary}.previous"; fi
mv -f {q(binary + '.new')} {q(binary)}
chmod 755 {q(binary)}
TMP=$(mktemp)
crontab -l 2>/dev/null | grep -v '^Backup of' | grep -v -F {q(marker)} | grep -v -F {q(app + '/supervise.sh')} | grep -v -F {q('cd ' + app + ' && ./' + binary + ' schedule:run')} > "$TMP" || true
echo {q(f'@reboot {app}/supervise.sh >/dev/null 2>&1 # {marker}')} >> "$TMP"
echo {q(f'* * * * * {app}/supervise.sh >/dev/null 2>&1 # {marker}')} >> "$TMP"
{('echo ' + q(schedule_line) + ' >> "$TMP"') if schedule_line else ''}
crontab "$TMP"
rm -f "$TMP"
echo "Cron entries installed"
"""
        self.remote.run(script, on_line=lambda line: self.log("out", line))
        return "Installed"

    def step_migrate(self):
        if not self.p.get("run_migrations"):
            return "skipped", "Turned off"
        app = self.paths["app"]
        if self.p.get("backup_before_migrate") and (self.kind == "update" or self.p.get("db_mode") != "none"):
            backup_database(self.job, self.remote, app)
        self.log("info", f"$ ./{self.binary} migrate --force")
        self.remote.run(
            f"cd {q(app)} && ./{q(self.binary)} migrate --force 2>&1",
            on_line=lambda line: self.log("out", line),
            timeout=1800,
        )
        return "Migrated"

    def step_restart(self):
        app = self.paths["app"]
        busy = self.remote.run(
            f"""
cd {q(app)}
if ! ./supervise.sh status | grep -q running; then
  code=$(curl -s -o /dev/null -m 3 -w '%{{http_code}}' http://127.0.0.1:{self.port}/ || true)
  [ "$code" != "000" ] && echo "busy"
fi
true
""",
            check=False,
        ).out
        if "busy" in busy:
            raise DeployError(
                f"Another program already answers on port {self.port}. Choose a different local port on the Application page."
            )
        self.remote.run(f"cd {q(app)} && ./supervise.sh restart")
        code = wait_for_health(self.remote, self.port, self.p["domain"])[0]
        if code != "200":
            tail = self.remote.run(f"tail -n 25 {q(app)}/storage/logs/server.log 2>/dev/null", check=False).out
            for line in tail.splitlines():
                self.log("out", line)
            raise DeployError(f"The server didn't answer /up (got {code}). See the log lines above.")
        status = self.remote.run(f"cd {q(app)} && ./supervise.sh status", check=False).out.strip()
        self.log("ok", f"Running: {status}")
        return status.replace("running ", "")

    def step_verify(self):
        url = app_url(self.p) + "/up"
        code = http_status(url)
        if code == 200:
            self.log("ok", f"{url} → 200")
            return "Live"
        hint = ""
        if code in (403, 404):
            hint = f" The domain probably doesn't point to {self.paths['app']}/public yet."
        elif code in (500, 502, 503):
            hint = " The app runs locally; check the proxy mode and the application logs."
        self.log("warn", f"{url} → {code or 'no answer'}.{hint}")
        return "warn", f"HTTP {code or 'no answer'}"


def _add_bytes(tar: tarfile.TarFile, name: str, data: bytes, mode: int) -> None:
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mode = mode
    info.mtime = int(time.time())
    tar.addfile(info, io.BytesIO(data))


def http_status(url: str) -> int:
    request = urllib.request.Request(url, headers={"User-Agent": "LokyForDeploy"})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code
    except (urllib.error.URLError, OSError):
        return 0


# ---------------------------------------------------------------- tools


def run_tool(job: Job, profile: dict, tool: str) -> None:
    remote = None
    try:
        errors = validate(profile, for_deploy=False)
        if tool != "test" and not profile.get("remote_dir"):
            errors.append("Application: enter the app folder on the server.")
        if errors:
            raise DeployError(" ".join(errors))
        remote = connect(job, profile)
        if tool == "test":
            facts = server_facts(remote, profile.get("domain", ""))
            describe_facts(job, facts)
            job.data["facts"] = facts
            if facts.get("docroot", "").endswith("/public"):
                job.data["suggested_dir"] = "~" + facts["docroot"][len(remote.home):-len("/public")] if facts["docroot"].startswith(remote.home) else facts["docroot"][: -len("/public")]
            job.finish("ok", "Connection works.")
            return

        binary = remote_binary(profile)
        paths = app_paths(remote, profile, binary)
        app = paths["app"]
        out = lambda line: job.log("out", line)  # noqa: E731

        if tool == "status":
            remote.run(
                f"""
cd {q(app)} 2>/dev/null || {{ echo "The app folder {app} doesn't exist yet."; exit 0; }}
echo "Process:  $(./supervise.sh status 2>/dev/null || echo 'not installed')"
echo "Binary:   $(ls -la --time-style=+%F\\ %T {q(binary)} 2>/dev/null | awk '{{print $5" bytes, "$6" "$7}}')"
[ -f {q(binary + '.previous')} ] && echo "Previous: kept for rollback"
echo "Disk:     $(du -sh . 2>/dev/null | cut -f1)"
echo "Cron:"
crontab -l 2>/dev/null | grep -F {q(app)} | sed 's/^/  /'
echo "Last log lines:"
tail -n 15 storage/logs/server.log 2>/dev/null | sed 's/^/  /'
""",
                on_line=out,
            )
            code = http_status(app_url(profile) + "/up")
            job.log("ok" if code == 200 else "warn", f"{app_url(profile)}/up → {code or 'no answer'}")
        elif tool in {"start", "restart", "stop"}:
            remote.run(f"cd {q(app)} && ./supervise.sh {tool if tool != 'start' else ''} && ./supervise.sh status", on_line=out)
        elif tool == "logs":
            remote.run(f"tail -n 200 {q(app)}/storage/logs/server.log 2>/dev/null || echo 'No log yet.'", on_line=out)
        elif tool == "backup_db":
            backup_database(job, remote, app)
        elif tool == "migrate":
            if profile.get("backup_before_migrate", True):
                backup_database(job, remote, app)
            remote.run(f"cd {q(app)} && ./{q(binary)} migrate --force 2>&1", on_line=out, timeout=1800)
        elif tool == "rollback":
            remote.run(
                f"""
set -e
cd {q(app)}
[ -f {q(binary + '.previous')} ] || {{ echo "There is no previous binary to roll back to."; exit 2; }}
cp -p {q(binary)} {q(binary + '.rolled-back')}
cp -p {q(binary + '.previous')} {q(binary)}
./supervise.sh restart
sleep 3
./supervise.sh status
echo "Rolled back. The replaced binary is kept as {binary}.rolled-back"
""",
                on_line=out,
            )
        elif tool == "subdomain":
            if create_subdomain(job, remote, profile, app):
                request_ssl(job, remote)
        job.finish("ok", TOOLS.get(tool, tool) + " — done.")
    except Cancelled:
        job.finish("cancelled", "Cancelled.")
    except (DeployError, RemoteError, OSError) as error:
        job.log("error", str(error))
        job.finish("failed", str(error))
    finally:
        if remote:
            remote.close()


def create_subdomain(job: Job, remote: Remote, profile: dict, app: str) -> None:
    domain = profile.get("domain", "").strip().lower()
    if not domain:
        raise DeployError("Enter the domain first.")
    listing = uapi(remote, "DomainInfo", "list_domains").get("data") or {}
    owned = [listing.get("main_domain", "")] + list(listing.get("addon_domains") or []) + list(listing.get("parked_domains") or [])
    if domain in owned or domain in (listing.get("sub_domains") or []):
        job.log("info", f"{domain} already exists in this account; leaving it as it is.")
        return False
    roots = sorted((d for d in owned if d and domain.endswith("." + d)), key=len, reverse=True)
    if not roots:
        raise DeployError(
            f"{domain} isn't a subdomain of a domain in this cPanel account ({', '.join(d for d in owned if d)}). "
            "Use something like api.yourdomain.com, or add the domain in cPanel first."
        )
    root = roots[0]
    sub = domain[: -len(root) - 1]
    docroot = f"{app}/public"
    relative = docroot[len(remote.home) + 1 :] if docroot.startswith(remote.home + "/") else docroot
    remote.run(f"mkdir -p {q(docroot)}")
    result = uapi(remote, "SubDomain", "addsubdomain", domain=sub, rootdomain=root, dir=relative)
    if result.get("status") != 1:
        raise DeployError("cPanel refused the subdomain: " + "; ".join(result.get("errors") or []))
    job.log("ok", f"Created {domain} with document root {docroot}")
    return True


def request_ssl(job: Job, remote: Remote) -> None:
    """Asks cPanel's AutoSSL to issue certificates now; new subdomains otherwise wait for the nightly run."""
    try:
        result = uapi(remote, "SSL", "start_autossl_check")
    except RemoteError:
        result = {}
    if result.get("status") == 1:
        job.log("ok", "AutoSSL started: HTTPS usually works within a few minutes.")
    else:
        job.log("warn", "Couldn't start AutoSSL. Run it in cPanel > SSL/TLS Status if HTTPS doesn't work.")


FREE_PORT_SCRIPT = r"""
used=$(crontab -l 2>/dev/null | grep -o '/[^ ]*/supervise.sh' | sort -u | while read -r s; do
  grep -h '^SERVER_PORT=' "$(dirname "$s")/.env" 2>/dev/null | cut -d= -f2 | tr -d '"'"'"' '
done)
for p in $(seq "$START" $((START + 200))); do
  printf '%s
' "$used" | grep -qx "$p" && continue
  code=$(curl -s -o /dev/null -m 2 -w '%{http_code}' "http://127.0.0.1:$p/" || true)
  [ "$code" = "000" ] && { echo "$p"; exit 0; }
done
echo "$START"
"""


def find_free_port(remote: Remote, start: int) -> int:
    """The first port from `start` that no app answers on and no other deployed app's .env claims."""
    out = remote.run(f"START={int(start)}\n" + FREE_PORT_SCRIPT, check=False, timeout=600).out.strip().splitlines()
    return int(out[-1]) if out and out[-1].isdigit() else start


def start_thread(target, *args) -> None:
    threading.Thread(target=target, args=args, daemon=True).start()
