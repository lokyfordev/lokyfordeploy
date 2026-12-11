"""SSH and SFTP access to the cPanel account."""

import os
import shlex
import time
from dataclasses import dataclass
from typing import Callable

import paramiko


class RemoteError(Exception):
    pass


class Cancelled(Exception):
    pass


@dataclass
class Result:
    code: int
    out: str
    err: str


def parse_ssh_command(command: str) -> dict:
    """Read host, port, user and key from a pasted command like `ssh -p 2222 user@host`."""
    result = {"host": "", "port": 22, "username": "", "key_path": ""}
    try:
        parts = shlex.split(command.strip(), posix=os.name != "nt")
    except ValueError:
        parts = command.split()
    if parts and os.path.basename(parts[0]).lower() in {"ssh", "ssh.exe"}:
        parts = parts[1:]
    i = 0
    while i < len(parts):
        part = parts[i]
        if part == "-p" and i + 1 < len(parts):
            result["port"] = int(parts[i + 1])
            i += 2
            continue
        if part.startswith("-p") and part[2:].isdigit():
            result["port"] = int(part[2:])
        elif part == "-i" and i + 1 < len(parts):
            result["key_path"] = parts[i + 1].strip('"')
            i += 2
            continue
        elif part == "-l" and i + 1 < len(parts):
            result["username"] = parts[i + 1]
            i += 2
            continue
        elif part == "-o" and i + 1 < len(parts):
            i += 2
            continue
        elif not part.startswith("-"):
            target = part
            if "@" in target:
                result["username"], target = target.rsplit("@", 1)
            if ":" in target and target.count(":") == 1:
                target, port = target.split(":")
                if port.isdigit():
                    result["port"] = int(port)
            result["host"] = target
        i += 1
    return result


class _RememberNewHosts(paramiko.MissingHostKeyPolicy):
    """Trust a server the first time, remember its key, and refuse it if the key ever changes."""

    def __init__(self, log: Callable[[str, str], None]):
        self.log = log

    def missing_host_key(self, client, hostname, key):
        fingerprint = key.fingerprint if hasattr(key, "fingerprint") else key.get_base64()[:32]
        self.log("warn", f"First connection to {hostname}: remembering its {key.get_name()} key {fingerprint}")
        client.get_host_keys().add(hostname, key.get_name(), key)


class Remote:
    def __init__(
        self,
        host: str,
        port: int,
        username: str,
        password: str | None = None,
        key_path: str | None = None,
        known_hosts: str | None = None,
        log: Callable[[str, str], None] | None = None,
        cancelled: Callable[[], bool] | None = None,
    ):
        self.host = host
        self.port = int(port or 22)
        self.username = username
        self.password = password or None
        self.key_path = key_path or None
        self.known_hosts = known_hosts
        self.log = log or (lambda level, text: None)
        self.cancelled = cancelled or (lambda: False)
        self.client: paramiko.SSHClient | None = None
        self.home = ""

    def __enter__(self):
        self.connect()
        return self

    def __exit__(self, *exc):
        self.close()

    def connect(self) -> None:
        if not self.host or not self.username:
            raise RemoteError("SSH host and username are required.")
        client = paramiko.SSHClient()
        if self.known_hosts and os.path.exists(self.known_hosts):
            client.load_host_keys(self.known_hosts)
        client.set_missing_host_key_policy(_RememberNewHosts(self.log))
        kwargs = dict(
            hostname=self.host,
            port=self.port,
            username=self.username,
            timeout=25,
            banner_timeout=40,
            auth_timeout=40,
            allow_agent=False,
            look_for_keys=False,
        )
        if self.key_path:
            kwargs["key_filename"] = self.key_path
            if self.password:
                kwargs["passphrase"] = self.password
        if self.password:
            kwargs["password"] = self.password
        try:
            client.connect(**kwargs)
        except paramiko.BadHostKeyException as error:
            raise RemoteError(
                f"The server's host key changed ({error.hostname}). This can mean someone is intercepting the "
                f"connection. If the host really changed, remove its line from {self.known_hosts}."
            ) from error
        except paramiko.AuthenticationException as error:
            raise RemoteError("SSH login refused: check the username, password or key.") from error
        except (OSError, paramiko.SSHException) as error:
            raise RemoteError(f"Can't connect to {self.host}:{self.port}: {error}") from error

        if self.known_hosts:
            os.makedirs(os.path.dirname(self.known_hosts), exist_ok=True)
            client.save_host_keys(self.known_hosts)
        transport = client.get_transport()
        if transport:
            transport.set_keepalive(20)
        self.client = client
        self.home = self.run('printf %s "$HOME"', check=True).out.strip()

    def close(self) -> None:
        if self.client:
            self.client.close()
            self.client = None

    def resolve(self, path: str) -> str:
        """Turn `~/x` or a path relative to the home folder into an absolute path."""
        path = (path or "").strip()
        if path == "~":
            return self.home
        if path.startswith("~/"):
            return f"{self.home}/{path[2:]}".rstrip("/")
        if not path.startswith("/"):
            return f"{self.home}/{path}".rstrip("/")
        return path.rstrip("/") or "/"

    def run(
        self,
        script: str,
        check: bool = True,
        timeout: float = 900,
        on_line: Callable[[str], None] | None = None,
    ) -> Result:
        """Run a bash script fed through stdin, so nothing needs shell quoting."""
        if not self.client:
            raise RemoteError("Not connected.")
        transport = self.client.get_transport()
        if not transport or not transport.is_active():
            raise RemoteError("The SSH connection was closed by the server.")
        try:
            channel = transport.open_session()
        except paramiko.SSHException as error:
            raise RemoteError(
                f"The server refused a new session ({error}). On CloudLinux this often means the account "
                "reached its process/thread limit."
            ) from error
        channel.exec_command("bash -s")
        channel.sendall(script.encode("utf-8"))
        channel.shutdown_write()

        out, err = bytearray(), bytearray()
        pending = {"out": b"", "err": b""}

        def feed(kind: str, data: bytes):
            if not on_line:
                return
            pending[kind] += data
            *lines, pending[kind] = pending[kind].split(b"\n")
            for line in lines:
                on_line(line.decode("utf-8", "replace").rstrip("\r"))

        deadline = time.monotonic() + timeout
        while True:
            busy = False
            if channel.recv_ready():
                data = channel.recv(65536)
                out += data
                feed("out", data)
                busy = True
            if channel.recv_stderr_ready():
                data = channel.recv_stderr(65536)
                err += data
                feed("err", data)
                busy = True
            if not busy:
                if channel.exit_status_ready():
                    break
                time.sleep(0.05)
            if self.cancelled():
                channel.close()
                raise Cancelled()
            if time.monotonic() > deadline:
                channel.close()
                raise RemoteError(f"A remote command took longer than {int(timeout)} seconds.")

        while channel.recv_ready():
            data = channel.recv(65536)
            out += data
            feed("out", data)
        while channel.recv_stderr_ready():
            data = channel.recv_stderr(65536)
            err += data
            feed("err", data)
        if on_line:
            for rest in pending.values():
                if rest:
                    on_line(rest.decode("utf-8", "replace").rstrip("\r"))

        code = channel.recv_exit_status()
        channel.close()
        result = Result(code, out.decode("utf-8", "replace"), err.decode("utf-8", "replace"))
        if check and code != 0:
            detail = (result.err.strip() or result.out.strip()).splitlines()[-6:]
            raise RemoteError(f"Remote command failed (exit {code}): " + " | ".join(detail))
        return result

    def put_file(self, local: str, remote: str, progress: Callable[[int, int], None] | None = None) -> None:
        if not self.client:
            raise RemoteError("Not connected.")
        sftp = self.client.open_sftp()
        try:
            sftp.put(local, remote, callback=progress)
        finally:
            sftp.close()

    def put_text(self, remote: str, text: str, mode: int = 0o644) -> None:
        if not self.client:
            raise RemoteError("Not connected.")
        sftp = self.client.open_sftp()
        try:
            with sftp.open(remote, "w") as handle:
                handle.write(text.replace("\r\n", "\n").encode("utf-8"))
            sftp.chmod(remote, mode)
        finally:
            sftp.close()

    def exists(self, remote: str) -> bool:
        if not self.client:
            raise RemoteError("Not connected.")
        sftp = self.client.open_sftp()
        try:
            sftp.stat(remote)
            return True
        except OSError:
            return False
        finally:
            sftp.close()


def q(value: object) -> str:
    """Quote a value for a bash script."""
    return shlex.quote(str(value))
