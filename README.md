<div align="center">

<img src="docs/logo.png" width="84" alt="LokyForDeploy logo">

# LokyForDeploy

**Deploy Rust web apps to cPanel shared hosting in one click.**

A free, open-source Windows desktop app that builds your Laravel Rust (Axum) project in WSL, uploads it over SSH, and runs it on any cPanel account: subdomain, SSL, MySQL/MariaDB database, `.env`, process watchdog, cron, migrations and rollback included. No root, no Docker, no VPS.

[![Platform](https://img.shields.io/badge/platform-Windows%2010%20%7C%2011-0A0A0A)](#download)
[![Python](https://img.shields.io/badge/python-3.11%2B-0A0A0A)](requirements.txt)
[![Rust](https://img.shields.io/badge/deploys-Rust%20%2F%20Laravel%20Rust-0A0A0A)](https://crates.io/crates/laravel-rust)
[![cPanel](https://img.shields.io/badge/hosting-cPanel%20%7C%20CloudLinux-0A0A0A)](#how-it-works)
[![License: MIT](https://img.shields.io/badge/license-MIT-0A0A0A)](LICENSE)

[Download](#download) · [Features](#features) · [How it works](#how-it-works) · [FAQ](#faq)

<img src="docs/overview.png" alt="LokyForDeploy: deploy a Rust app to cPanel, overview screen" width="900">

</div>

## Why

Shared hosting is cheap and everywhere, but it was made for PHP. Running a compiled **Rust web server on cPanel** means building a Linux binary on Windows, getting past `.htaccess` proxy restrictions, keeping the process alive without systemd, staying under CloudLinux thread limits, and remembering that MariaDB wants `mariadb://`. LokyForDeploy does all of that for you, and does it the same way every time.

## Features

- **One-click updates.** Change your site, click *Deploy update*: frontend build, Rust release build, upload, database backup, migrations, restart and health check. Your server `.env`, uploads and database data are never touched.
- **New project on a subdomain.** Creates `api.yourdomain.com` in cPanel, points it at the app and starts **AutoSSL** for free HTTPS. Your main domain is left alone.
- **Database setup.** Uses an existing MySQL/MariaDB database, or creates the database and user through the cPanel UAPI with a strong generated password.
- **Production `.env`.** Built from your project's `.env` with production values, a fresh `APP_KEY`, the right `DATABASE_URL` scheme and a CloudLinux-safe `TOKIO_WORKER_THREADS`.
- **Always running.** A cron watchdog (`supervise.sh`) restarts the app after crashes and reboots; `schedule:run` is installed for scheduled tasks.
- **Works on every cPanel.** A tiny PHP forwarder sends requests to your app on `127.0.0.1`, even where `mod_proxy` and `[P]` rewrites are forbidden.
- **Safe by default.** Database backup before every migration, checksum-verified uploads, the previous binary kept for **one-click rollback**, a glibc compatibility check, and a free local port chosen automatically.
- **Server tools.** Test the connection, see status, read logs, start/stop/restart, back up the database, run migrations, roll back.
- **Paste your SSH command.** `ssh -p 2222 user@host` fills in host, port and user. Password or private key.
- **Your secrets stay yours.** Profiles are plain JSON without passwords. Passwords are only kept, if you ask, in the **Windows Credential Manager**.
- **Native app.** A single `.exe`, no browser, no Electron.

<div align="center">
<img src="docs/deploy.png" alt="LokyForDeploy deploying a Rust Laravel app to cPanel with live steps and logs" width="900">
</div>

## Download

Get `LokyForDeploy.exe` from the [**Releases**](https://github.com/lokyfordev/lokyfordeploy/releases) page and run it. Nothing to install.

### Requirements

- Windows 10 or 11 with **WSL** and a Linux distribution that has Rust (`rustup`) and `build-essential`. Choose a distribution at least as old as your server's Linux: the app compares glibc versions before uploading.
- **Node.js** on Windows if your project has a frontend (`npm run build`).
- A **cPanel** hosting account with **SSH access** (Terminal / SSH Access enabled by your host).

## Quick start

1. **Project**: choose your Laravel Rust project folder (the one with `Cargo.toml`).
2. **Server**: paste the SSH command from your host and enter the password.
3. **Domain & app**: enter the subdomain, for example `api.example.com`, and click *Suggest* for the app folder.
4. **Database**: choose *Create it in cPanel* or enter an existing one.
5. **Deploy**: pick *New project* and click **Deploy new project**.

Next time you change your code, open the app and click **Deploy update**.

## How it works

```
Windows                                   cPanel account
───────                                   ──────────────
npm run build                             ~/apps/my-api/
cargo build --release (in WSL)  ──SSH──▶  ├── my-api            the binary (+ my-api.previous)
tar.gz: binary + public/ + resources/     ├── .env              chmod 600, kept across updates
                                          ├── supervise.sh      cron watchdog, every minute
                                          ├── public/           document root of api.example.com
                                          │   └── index.php     forwards to 127.0.0.1:<port>
                                          └── storage/logs/server.log
```

1. Connects with SSH (paramiko), reads the server (architecture, glibc, MariaDB/MySQL, document root).
2. *New project*: creates the subdomain with UAPI `SubDomain::addsubdomain`, starts `SSL::start_autossl_check`, creates the database with `Mysql::create_database`.
3. Builds the frontend and the Rust binary (`cargo build --release --locked`) in WSL.
4. Uploads one archive over SFTP, unpacks it and verifies the SHA-256 checksum.
5. Writes or keeps `.env`, installs the binary (keeping the previous one), the watchdog and the cron entries.
6. Backs up the database, runs `migrate --force`, restarts and checks `/up` locally and on the public URL.

## Run from source

```bat
git clone https://github.com/lokyfordev/lokyfordeploy.git
cd lokyfordeploy
py -3 -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python run.py
```

Build the `.exe` yourself with `build_exe.bat`; it ends up in `dist\LokyForDeploy.exe`.

## Where things are kept

| What | Where |
| --- | --- |
| Profiles (no passwords) | `%APPDATA%\LokyForDeploy\profiles\*.json` |
| Passwords (only with "Remember passwords") | Windows Credential Manager, service `LokyForDeploy` |
| Known SSH host keys | `%APPDATA%\LokyForDeploy\known_hosts` |
| Release staging | `%USERPROFILE%\.lokyfordeploy\stage` |
| Build cache | `~/.lokyfordeploy/builds/<profile>` inside WSL |

## FAQ

**Can I host a Rust web app on shared hosting?**
Yes, if the host gives you SSH access and lets you run your own programs (most cPanel/CloudLinux hosts do). The app runs as your user on a local port, and the PHP forwarder in the document root passes web requests to it.

**Does an update delete my data?**
No. Updates never replace the server `.env`, never touch `storage/` and never drop tables. The database is backed up to `~/db-backups` before migrations run.

**Why WSL?**
cPanel servers run Linux, so the binary must be built for Linux. WSL builds it on your Windows machine with the same toolchain the server expects.

**My host says "Resource temporarily unavailable" / the app keeps restarting.**
CloudLinux limits the number of threads per account. The app sets `TOKIO_WORKER_THREADS` (4 by default); lower it on the *Domain & app* page if needed.

**The site shows 500 errors with MariaDB.**
Use the `mariadb://` scheme in `DATABASE_URL`. LokyForDeploy picks it automatically when it detects MariaDB.

**Does it work with plain Axum, Actix or other Rust frameworks?**
It is made for [Laravel Rust](https://crates.io/crates/laravel-rust) projects (`migrate`, `schedule:run`, `/up`). Any Rust web server that reads `SERVER_HOST`/`SERVER_PORT` and answers `/up` can be deployed too: turn off migrations and the scheduler.

## Contributing

Issues and pull requests are welcome. Please describe your hosting setup (cPanel version, CloudLinux or not, MySQL or MariaDB) when you report a deployment problem.

## License

[MIT](LICENSE) © LokyForDev

---

<sub>Keywords: deploy Rust to cPanel, Rust shared hosting, Laravel Rust deployment, Axum cPanel, Rust web app hosting, cPanel SSH deploy tool, WSL cross compile Rust Linux, MariaDB Rust, AutoSSL subdomain, one-click deploy Windows, Rust backend hosting cheap, deploy Rust without Docker, deploy Rust without VPS. with all love</sub>
