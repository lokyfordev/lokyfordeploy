"""The LokyForDeploy window: a dark sidebar with the pages of one deployment profile."""

import os
import time
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

from .. import __version__, build, config, envfile
from ..deployer import KINDS, STEPS, TOOLS, Deployment, Job, compose_env, run_tool, start_thread, validate
from ..project import inspect_project
from ..remote import parse_ssh_command
from . import theme as t
from .widgets import (
    Badge,
    Card,
    Console,
    Form,
    Page,
    Segmented,
    StepList,
    auto_wrap,
    button,
    choice,
    entry,
    entry_action,
    info_rows,
    switch,
    textbox,
)

ASSETS = Path(__file__).resolve().parent.parent / "assets"

NAV = [
    ("overview", "Overview"),
    ("project", "Project"),
    ("server", "Server"),
    ("application", "Domain & app"),
    ("database", "Database"),
    ("environment", "Environment"),
    ("deploy", "Deploy"),
    ("tools", "Server tools"),
]

TOOL_CARDS = [
    ("test", "Check that SSH works and read the server: CPU, glibc, database client, domain folder.", False),
    ("status", "Process, binary, cron entries, disk use and the last log lines.", False),
    ("logs", "The last 200 lines of storage/logs/server.log.", False),
    ("restart", "Restart the app process, for example after editing the server .env.", False),
    ("start", "Start the app if it isn't running.", False),
    ("stop", "Stop the app. The cron watchdog starts it again within a minute.", True),
    ("backup_db", "Dump the database to ~/db-backups on the server (gzip).", False),
    ("migrate", "Back up the database, then run pending migrations.", True),
    ("rollback", "Put the previous binary back and restart.", True),
    ("subdomain", "Create the domain as a subdomain pointing at the app's public folder, then request SSL.", False),
]


class App(ctk.CTk):
    def __init__(self):
        ctk.set_appearance_mode("light")
        super().__init__(fg_color=t.PAPER)
        self.title("LokyForDeploy")
        self.geometry("1360x880")
        self.minsize(1120, 720)
        self._set_icon()

        self.dirty = False
        self.current_slug = ""
        self.job: Job | None = None
        self.job_target: tuple[Console, Badge, StepList | None] | None = None
        self.cursor = 0
        self.nav_buttons: dict[str, ctk.CTkButton] = {}
        self.nav_dots: dict[str, ctk.CTkLabel] = {}
        self.pages: dict[str, Page] = {}
        self.distros = build.list_wsl_distros() if os.name == "nt" else []

        self.form = Form(self._mark_dirty)
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        self._build_sidebar()
        self.content = ctk.CTkFrame(self, fg_color=t.PAPER, corner_radius=0)
        self.content.grid(row=0, column=1, sticky="nsew")
        self.content.grid_rowconfigure(0, weight=1)
        self.content.grid_columnconfigure(0, weight=1)

        self._page_overview()
        self._page_project()
        self._page_server()
        self._page_application()
        self._page_database()
        self._page_environment()
        self._page_deploy()
        self._page_tools()

        for key in ("deploy_kind", "domain", "remote_dir", "host", "username", "project_path", "name", "create_subdomain"):
            self.form[key].trace_add("write", lambda *_: self._refresh_summary())

        profiles = config.list_profiles()
        if profiles:
            self._load(profiles[0]["slug"])
        else:
            self._new_profile()
        self.show("overview")
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ---------------------------------------------------------------- shell

    def _set_icon(self) -> None:
        icon = ASSETS / "icon.ico"
        if icon.is_file() and os.name == "nt":
            # CustomTkinter sets its own icon shortly after start; set ours after it.
            self.after(250, lambda: self.iconbitmap(str(icon)))

    def _build_sidebar(self) -> None:
        bar = ctk.CTkFrame(self, fg_color=t.INK, corner_radius=0, width=250)
        bar.grid(row=0, column=0, sticky="nsw")
        bar.grid_propagate(False)
        bar.pack_propagate(False)

        brand = ctk.CTkFrame(bar, fg_color="transparent")
        brand.pack(fill="x", padx=22, pady=(26, 30))
        ctk.CTkLabel(
            brand, text="LD", width=38, height=38, corner_radius=10, fg_color="#FFFFFF",
            text_color=t.INK, font=t.font(14, "bold"),
        ).pack(side="left")
        names = ctk.CTkFrame(brand, fg_color="transparent")
        names.pack(side="left", padx=(12, 0))
        ctk.CTkLabel(names, text="LokyForDeploy", font=t.font(16, "bold"), text_color="#FFFFFF").pack(anchor="w")
        ctk.CTkLabel(names, text="Rust apps to cPanel", font=t.font(11), text_color=t.FAINT).pack(anchor="w")

        for key, label in NAV:
            row = ctk.CTkFrame(bar, fg_color="transparent")
            row.pack(fill="x", padx=12, pady=1)
            item = ctk.CTkButton(
                row, text=label, anchor="w", height=38, corner_radius=10, font=t.font(13, "bold"),
                fg_color="transparent", hover_color=t.INK_2, text_color=t.FAINT,
                command=lambda k=key: self.show(k),
            )
            item.pack(side="left", fill="x", expand=True)
            dot = ctk.CTkLabel(item, text="", width=14, font=t.font(11), text_color=t.FAINT, fg_color="transparent")
            dot.place(relx=1.0, rely=0.5, x=-12, anchor="e")
            self.nav_buttons[key] = item
            self.nav_dots[key] = dot

        footer = ctk.CTkFrame(bar, fg_color=t.INK_2, corner_radius=14)
        footer.pack(side="bottom", fill="x", padx=12, pady=14)
        ctk.CTkLabel(footer, text="Profile", font=t.font(11, "bold"), text_color=t.FAINT).pack(anchor="w", padx=14, pady=(12, 4))
        self.profile_menu = ctk.CTkOptionMenu(
            footer, values=["—"], command=self._pick_profile, height=34, corner_radius=10,
            font=t.font(13, "bold"), dropdown_font=t.font(13),
            fg_color=t.INK_3, button_color=t.INK_3, button_hover_color="#3A3A3A", text_color="#FFFFFF",
            dropdown_fg_color="#FFFFFF", dropdown_text_color=t.INK, dropdown_hover_color=t.SOFT,
        )
        self.profile_menu.pack(fill="x", padx=12)
        actions = ctk.CTkFrame(footer, fg_color="transparent")
        actions.pack(fill="x", padx=12, pady=(8, 4))
        for index, (text, command) in enumerate((("New", self._new_profile), ("Save", self._save))):
            actions.grid_columnconfigure(index, weight=1, uniform="pa")
            kind = "light" if text == "Save" else "ghost-dark"
            button(actions, text, command, kind, height=32).grid(row=0, column=index, sticky="ew", padx=2)
        status = ctk.CTkFrame(footer, fg_color="transparent")
        status.pack(fill="x", padx=14, pady=(0, 10))
        self.dirty_label = ctk.CTkLabel(status, text="", font=t.font(11), text_color=t.FAINT)
        self.dirty_label.pack(side="left")
        ctk.CTkButton(
            status, text="Delete", width=50, height=22, fg_color="transparent", hover_color=t.INK_3,
            text_color="#F87171", font=t.font(11, "bold"), command=self._delete,
        ).pack(side="right")
        ctk.CTkLabel(bar, text=f"v{__version__}", font=t.font(11), text_color="#4A4A46").pack(side="bottom", anchor="w", padx=24)

    def show(self, key: str) -> None:
        for name, page in self.pages.items():
            if name == key:
                page.grid(row=0, column=0, sticky="nsew")
            else:
                page.grid_forget()
        for name, item in self.nav_buttons.items():
            active = name == key
            item.configure(fg_color=t.INK_3 if active else "transparent", text_color="#FFFFFF" if active else t.FAINT)
            self.nav_dots[name].configure(fg_color=t.INK_3 if active else t.INK, bg_color=t.INK_3 if active else t.INK)
        if key == "overview":
            self._refresh_overview()
        self._refresh_summary()

    def _mark_dirty(self) -> None:
        self.dirty = True
        self.dirty_label.configure(text="Unsaved changes", text_color="#FBBF24")
        self._refresh_dots()

    def _refresh_dots(self) -> None:
        p = self.form.profile()
        ready = {
            "project": bool(p["project_path"]),
            "server": bool(p["host"] and p["username"] and (p["password"] or p["key_path"])),
            "application": bool(p["domain"] and p["remote_dir"]),
            "database": p["deploy_kind"] == "update" or p["db_mode"] == "none" or bool(p["db_name"] and p["db_user"]),
        }
        for key, ok in ready.items():
            self.nav_dots[key].configure(text="●", text_color=t.GREEN if ok else "#5A5A55")

    # ---------------------------------------------------------------- profiles

    def _profile_names(self) -> list[dict]:
        profiles = config.list_profiles()
        values = [item["name"] for item in profiles] or ["—"]
        self.profile_menu.configure(values=values)
        return profiles

    def _confirm_discard(self) -> bool:
        return not self.dirty or messagebox.askyesno("Unsaved changes", "Discard the unsaved changes of this profile?")

    def _pick_profile(self, name: str) -> None:
        match = next((p for p in config.list_profiles() if p["name"] == name), None)
        if not match or match["slug"] == self.current_slug:
            return
        if not self._confirm_discard():
            self._show_current_name()
            return
        self._load(match["slug"])

    def _show_current_name(self) -> None:
        self.profile_menu.set(self.form.get("name") or "New profile")

    def _load(self, slug: str) -> None:
        profile = config.load_profile(slug)
        self.form.load(profile)
        self.current_slug = slug
        self._after_load()

    def _new_profile(self) -> None:
        if not self._confirm_discard():
            return
        profile = dict(config.DEFAULTS)
        profile.update({"password": "", "db_password": "", "wsl_distro": self.distros[0] if self.distros else ""})
        self.form.load(profile)
        self.current_slug = ""
        self._after_load()
        self.show("project")

    def _after_load(self) -> None:
        self._profile_names()
        self._show_current_name()
        self.dirty = False
        self.dirty_label.configure(text="Saved" if self.current_slug else "Not saved yet", text_color=t.FAINT)
        self._refresh_dots()
        self._refresh_overview()
        self._refresh_summary()
        self._show_inspection(self.form.get("project_path"), quiet=True)

    def _save(self, quiet: bool = False) -> bool:
        profile = self.form.profile()
        if not profile["name"]:
            messagebox.showwarning("Name needed", "Give this profile a name on the Project page first.")
            self.show("project")
            return False
        slug = config.slugify(profile["name"])
        if self.current_slug and slug != self.current_slug:
            config.delete_profile(self.current_slug)  # renamed: keep one file per profile
        config.save_profile(profile)
        self.current_slug = slug
        self._profile_names()
        self._show_current_name()
        self.dirty = False
        self.dirty_label.configure(text="Saved", text_color=t.FAINT)
        if not quiet and not profile["remember_secrets"] and (profile["password"] or profile["db_password"]):
            self.dirty_label.configure(text="Saved · passwords not remembered", text_color=t.FAINT)
        return True

    def _delete(self) -> None:
        if not self.current_slug:
            return
        name = self.form.get("name")
        if messagebox.askyesno(
            "Delete profile",
            f"Delete the profile “{name}” from this computer?\n\nNothing on the server is touched.",
        ):
            config.delete_profile(self.current_slug)
            self.current_slug = ""
            self.dirty = False
            profiles = self._profile_names()
            if profiles:
                self._load(profiles[0]["slug"])
            else:
                self._new_profile()

    # ---------------------------------------------------------------- pages

    def _page(self, key: str, eyebrow: str, title: str, description: str = "") -> Page:
        page = Page(self.content, eyebrow, title, description)
        self.pages[key] = page
        return page

    def _page_overview(self) -> None:
        page = self._page("overview", "Overview", "Ship your Rust app", "Pick what you want to do. Everything else is on the pages to the left.")
        self.overview_title = page.title_label

        stats = ctk.CTkFrame(page, fg_color="transparent")
        page.add(stats)
        self.stat_values = {}
        for index, (key, label) in enumerate(
            (("project", "Project"), ("server", "Server"), ("domain", "Domain"), ("last", "Last deploy"))
        ):
            stats.grid_columnconfigure(index, weight=1, uniform="stat")
            card = ctk.CTkFrame(stats, fg_color=t.CARD, corner_radius=14, border_width=1, border_color=t.LINE)
            card.grid(row=0, column=index, sticky="nsew", padx=(0 if index == 0 else 7, 0 if index == 3 else 7))
            ctk.CTkLabel(card, text=label, font=t.font(12, "bold"), text_color=t.MUTED).pack(anchor="w", padx=18, pady=(14, 0))
            value = auto_wrap(ctk.CTkLabel(card, text="—", font=t.font(15, "bold"), text_color=t.TEXT, anchor="w", justify="left"), 36)
            value.pack(anchor="w", padx=18, pady=(2, 16))
            self.stat_values[key] = value

        actions = ctk.CTkFrame(page, fg_color="transparent")
        page.add(actions)
        actions.grid_columnconfigure((0, 1), weight=1, uniform="act")

        update = ctk.CTkFrame(actions, fg_color=t.INK, corner_radius=16)
        update.grid(row=0, column=0, sticky="nsew", padx=(0, 7))
        ctk.CTkLabel(update, text="Deploy an update", font=t.font(22, "bold"), text_color="#FFFFFF").pack(anchor="w", padx=24, pady=(22, 4))
        _last = ctk.CTkLabel(
            update,
            text="You changed your website and want it live. Builds the new version, uploads it, "
            "backs up the database, runs new migrations and restarts. The server .env, uploaded files "
            "and all database data stay as they are.",
            font=t.font(13), text_color=t.FAINT, justify="left", anchor="w",
        )
        auto_wrap(_last, 48).pack(anchor="w", padx=24)
        button(update, "Deploy update  →", lambda: self._go_deploy("update"), "light", width=190).pack(anchor="w", padx=24, pady=(18, 24))

        new = ctk.CTkFrame(actions, fg_color=t.CARD, corner_radius=16, border_width=1, border_color=t.LINE)
        new.grid(row=0, column=1, sticky="nsew", padx=(7, 0))
        ctk.CTkLabel(new, text="New project", font=t.font(22, "bold"), text_color=t.TEXT).pack(anchor="w", padx=24, pady=(22, 4))
        _last = ctk.CTkLabel(
            new,
            text="First deploy of a new app on a subdomain like api.yourdomain.com. Creates the "
            "subdomain and requests SSL, sets up the database and .env, picks a free port, "
            "installs the watchdog and starts the app. Your main domain isn't touched.",
            font=t.font(13), text_color=t.MUTED, justify="left", anchor="w",
        )
        auto_wrap(_last, 48).pack(anchor="w", padx=24)
        button(new, "Set up new project  →", lambda: self._go_deploy("new"), "primary", width=210).pack(anchor="w", padx=24, pady=(18, 24))

        self.readiness = Card(page, "Readiness", "What still needs filling in before the next deploy.", columns=1)
        page.add(self.readiness)

    def _page_project(self) -> None:
        page = self._page("project", "01 · Project", "The project", "The Laravel Rust project on this computer and how to build it for Linux.")
        card = Card(page, "Profile and folder")
        page.add(card)
        card.place(entry(card.body, self.form, "name", "Profile name", "Shown in the sidebar. Use the project's name.", "my-api"))
        card.place(ctk.CTkFrame(card.body, fg_color="transparent"))
        folder = card.full(entry(card.body, self.form, "project_path", "Project folder", "The folder with Cargo.toml.", r"C:\projects\my-api"))
        entry_action(folder, "Browse…", self._browse_project)
        entry_action(folder, "Inspect", lambda: self._show_inspection(self.form.get("project_path")))

        self.inspection = Card(page, "What's in the project", columns=1)
        page.add(self.inspection)

        build_card = Card(page, "Build", "The binary is built in WSL so it runs on the Linux server.")
        page.add(build_card)
        distros = [(name, name) for name in self.distros] or [("", "No WSL distribution found")]
        build_card.place(choice(build_card.body, self.form, "wsl_distro", "WSL distribution", distros, "Use one at least as old as the server's Linux (glibc)."))
        build_card.place(entry(build_card.body, self.form, "cargo_jobs", "Parallel compile jobs", "Lower it if the build runs out of memory."))
        build_card.place(switch(build_card.body, self.form, "build_frontend", "Build the frontend", "Runs the command below before uploading."))
        build_card.place(entry(build_card.body, self.form, "frontend_command", "Frontend command", "Run in the project folder.", "npm run build"))

    def _page_server(self) -> None:
        page = self._page("server", "02 · Server", "The cPanel server", "Paste the SSH command your host gives you, then the password.")
        card = Card(page, "SSH")
        page.add(card)
        command = card.full(entry(card.body, self.form, "ssh_command", "SSH command", "For example: ssh -p 2222 user@server.host.com", "ssh -p 22 user@host"))
        entry_action(command, "Read it", self._parse_ssh)
        card.place(entry(card.body, self.form, "host", "Host"))
        card.place(entry(card.body, self.form, "port", "Port"))
        card.place(entry(card.body, self.form, "username", "Username", "Your cPanel username."))
        card.place(entry(card.body, self.form, "password", "Password", "Leave empty when you use a key.", secret=True))
        key = card.full(entry(card.body, self.form, "key_path", "Private key (optional)", "Used instead of the password.", r"C:\Users\you\.ssh\id_ed25519"))
        entry_action(key, "Browse…", lambda: self._browse_file("key_path"))
        card.full(switch(
            card.body, self.form, "remember_secrets", "Remember passwords on this computer",
            "Stored in Windows Credential Manager, never in the profile file.",
        ))
        row = ctk.CTkFrame(card.body, fg_color="transparent")
        card.full(row)
        button(row, "Test connection", lambda: self._run_tool("test"), "primary", width=170).pack(side="left")

    def _page_application(self) -> None:
        page = self._page(
            "application", "03 · Domain & app", "Where the app lives",
            "A subdomain such as api.yourdomain.com keeps the app away from your main site.",
        )
        card = Card(page, "Domain")
        page.add(card)
        card.place(entry(card.body, self.form, "domain", "Domain or subdomain", "Without https://", "api.example.com"))
        card.place(entry(card.body, self.form, "app_url", "Public URL (optional)", "Defaults to https:// + the domain."))
        card.full(switch(
            card.body, self.form, "create_subdomain", "Create the subdomain if it doesn't exist (New project)",
            "Points it at the app's public folder and starts AutoSSL. An existing domain is left alone.",
        ))

        app = Card(page, "On the server")
        page.add(app)
        folder = app.place(entry(app.body, self.form, "remote_dir", "App folder", "Outside public_html. ~ is your home folder.", "~/apps/my-api"))
        entry_action(folder, "Suggest", self._suggest_folder)
        app.place(entry(app.body, self.form, "binary_name", "Binary name (optional)", "Read from Cargo.toml when empty."))
        app.place(entry(app.body, self.form, "app_port", "Local port", "New project: the next free port is used if it's taken."))
        app.place(entry(app.body, self.form, "worker_threads", "Worker threads", "cPanel limits threads; 4 is safe."))
        app.place(choice(app.body, self.form, "proxy_mode", "How the web server reaches the app", [
            ("php", "PHP forwarder (works on every cPanel)"),
            ("htaccess", ".htaccess proxy (needs mod_proxy)"),
            ("none", "No proxy files"),
        ]))
        app.place(switch(app.body, self.form, "install_scheduler", "Run the scheduler every minute", "Adds schedule:run to cron."))

    def _page_database(self) -> None:
        page = self._page(
            "database", "04 · Database", "The database",
            "Used by a New project to write DATABASE_URL. Updates always keep the database settings already on the server.",
        )
        card = Card(page, "Database")
        page.add(card)
        card.full(choice(card.body, self.form, "db_mode", "Database", [
            ("none", "No database"), ("existing", "Use an existing one"), ("create", "Create it in cPanel"),
        ], segmented=True))
        card.place(entry(card.body, self.form, "db_name", "Database name", "cPanel adds your account prefix when creating."))
        card.place(entry(card.body, self.form, "db_user", "Database user"))
        password = card.place(entry(card.body, self.form, "db_password", "Password", "Leave empty to generate one when creating.", secret=True))
        entry_action(password, "Generate", lambda: self.form.set("db_password", envfile.generate_password()))
        card.place(choice(card.body, self.form, "db_driver", "Driver", [
            ("auto", "Detect (mariadb:// on MariaDB)"), ("mariadb", "mariadb://"), ("mysql", "mysql://"),
        ]))
        card.place(entry(card.body, self.form, "db_host", "Host"))
        card.place(entry(card.body, self.form, "db_port", "Port"))

    def _page_environment(self) -> None:
        page = self._page(
            "environment", "05 · Environment", "Production .env",
            "On the first deploy the .env is built from your project's .env with production values. "
            "After that the server copy is kept and only missing keys are added.",
        )
        card = Card(page, "Settings", columns=1)
        page.add(card)
        card.place(switch(
            card.body, self.form, "replace_env", "Rebuild the server .env on the next New project deploy",
            "The old file is kept as .env.backup-<date>. Updates never replace it.",
        ))
        card.place(textbox(card.body, self.form, "env_extra", "Extra variables", "One KEY=value per line, e.g. MAIL_HOST=…", height=150))
        row = ctk.CTkFrame(card.body, fg_color="transparent")
        card.place(row)
        button(row, "Preview .env", self._preview_env, "ghost", width=150).pack(side="left")
        self.env_preview = ctk.CTkTextbox(
            page, height=320, corner_radius=14, fg_color=t.CONSOLE_BG, text_color=t.CONSOLE_TEXT, font=t.mono(12)
        )
        self.env_preview.insert("1.0", "Secrets are masked in the preview.")
        self.env_preview.configure(state="disabled")
        page.add(self.env_preview)

    def _page_deploy(self) -> None:
        page = self._page("deploy", "06 · Deploy", "Deploy")
        top = Card(page, columns=1)
        page.add(top)
        Segmented(top.body, [("update", KINDS["update"]), ("new", KINDS["new"])], self.form["deploy_kind"]).grid(
            row=0, column=0, sticky="ew"
        )
        self.plan = auto_wrap(ctk.CTkLabel(top.body, text="", font=t.font(13), text_color=t.MUTED, justify="left", anchor="w"), 10)
        self.plan.grid(row=1, column=0, sticky="ew", pady=(14, 6))
        options = ctk.CTkFrame(top.body, fg_color="transparent")
        options.grid(row=2, column=0, sticky="ew", pady=(4, 10))
        for index, (key, label) in enumerate((
            ("build_frontend", "Build frontend"),
            ("run_migrations", "Run migrations"),
            ("backup_before_migrate", "Back up database first"),
            ("create_subdomain", "Create subdomain"),
        )):
            box = switch(options, self.form, key, label)
            box.grid(row=0, column=index, sticky="w", padx=(0, 26))
        self.subdomain_option = box
        actions = ctk.CTkFrame(top.body, fg_color="transparent")
        actions.grid(row=3, column=0, sticky="ew")
        self.deploy_button = button(actions, "Start deploy", self._start_deploy, "primary", width=170, height=42)
        self.deploy_button.pack(side="left")
        self.cancel_button = button(actions, "Cancel", self._cancel, "ghost", width=110, height=42)
        self.cancel_button.pack(side="left", padx=(10, 0))
        self.cancel_button.configure(state="disabled")
        self.deploy_badge = Badge(actions)
        self.deploy_badge.pack(side="left", padx=(18, 0))
        self.deploy_timer = ctk.CTkLabel(actions, text="", font=t.font(12), text_color=t.MUTED)
        self.deploy_timer.pack(side="left", padx=(10, 0))

        body = ctk.CTkFrame(page, fg_color="transparent")
        page.add(body)
        body.grid_columnconfigure(1, weight=1)
        self.steps = StepList(body, STEPS)
        self.steps.grid(row=0, column=0, sticky="nsw", padx=(0, 14))
        self.steps.configure(width=290)
        self.deploy_console = Console(body, height=560)
        self.deploy_console.grid(row=0, column=1, sticky="nsew")

    def _page_tools(self) -> None:
        page = self._page("tools", "07 · Server tools", "Server tools", "Run one task on the server for this profile.")
        grid = ctk.CTkFrame(page, fg_color="transparent")
        page.add(grid)
        for column in range(3):
            grid.grid_columnconfigure(column, weight=1, uniform="tool")
        self.tool_buttons = []
        for index, (tool, description, risky) in enumerate(TOOL_CARDS):
            card = ctk.CTkFrame(grid, fg_color=t.CARD, corner_radius=14, border_width=1, border_color=t.LINE)
            card.grid(row=index // 3, column=index % 3, sticky="nsew", padx=6, pady=6)
            ctk.CTkLabel(card, text=TOOLS[tool], font=t.font(14, "bold"), text_color=t.TEXT).pack(anchor="w", padx=18, pady=(14, 2))
            ctk.CTkLabel(card, text=description, font=t.font(12), text_color=t.MUTED, justify="left", wraplength=300).pack(anchor="w", padx=18)
            run = button(card, "Run", lambda k=tool, r=risky: self._run_tool(k, r), "danger" if risky else "ghost", width=80, height=32)
            run.pack(anchor="w", padx=18, pady=(10, 14))
            self.tool_buttons.append(run)
        head = ctk.CTkFrame(page, fg_color="transparent")
        page.add(head, pady=(8, 8))
        self.tool_title = ctk.CTkLabel(head, text="Output", font=t.font(15, "bold"), text_color=t.TEXT)
        self.tool_title.pack(side="left")
        self.tool_badge = Badge(head)
        self.tool_badge.pack(side="left", padx=12)
        self.tool_console = Console(page, height=360)
        page.add(self.tool_console)

    # ---------------------------------------------------------------- page logic

    def _refresh_overview(self) -> None:
        if not hasattr(self, "stat_values"):
            return
        p = self.form.profile()
        self.overview_title.configure(text=p["name"] or "Ship your Rust app")
        info = self._inspection_cache if getattr(self, "_inspection_path", None) == p["project_path"] else {}
        self.stat_values["project"].configure(text=info.get("binary") or (Path(p["project_path"]).name if p["project_path"] else "Not chosen"))
        self.stat_values["server"].configure(text=f"{p['username']}@{p['host']}" if p["host"] else "Not set")
        self.stat_values["domain"].configure(text=p["domain"] or "Not set")
        last = self.form.extra.get("last_deploy")
        if last:
            kind = {"update": "update", "new": "first deploy"}.get(last.get("kind", ""), "deploy")
            mark = {"ok": "✓", "failed": "✕", "cancelled": "–"}.get(last.get("status"), "")
            self.stat_values["last"].configure(text=f"{mark} {last.get('time', '')}\n{kind}")
        else:
            self.stat_values["last"].configure(text="Never")

        for widget in self.readiness.body.winfo_children():
            widget.destroy()
        errors = validate(p, for_deploy=True)
        if not errors:
            ctk.CTkLabel(self.readiness.body, text="✓  Ready to deploy.", font=t.font(13, "bold"), text_color=t.GREEN).grid(row=0, column=0, sticky="w")
        for index, error in enumerate(errors):
            section, _, text = error.partition(": ")
            row = ctk.CTkFrame(self.readiness.body, fg_color="transparent")
            row.grid(row=index, column=0, sticky="ew", pady=2)
            target = {"Server": "server", "Project": "project", "Application": "application", "Database": "database"}.get(section, "overview")
            button(row, section, lambda k=target: self.show(k), "ghost", width=110, height=28).pack(side="left")
            message = text or error
            ctk.CTkLabel(row, text=message[:1].upper() + message[1:], font=t.font(13), text_color=t.TEXT).pack(side="left", padx=12)

    def _refresh_summary(self) -> None:
        if not hasattr(self, "plan"):
            return
        p = self.form.profile()
        domain = p["domain"] or "(domain not set)"
        folder = p["remote_dir"] or "(app folder not set)"
        if p["deploy_kind"] == "update":
            text = (
                f"Update {domain}: build your current code, upload it to {folder}, keep the previous binary for rollback, "
                "back up the database and run new migrations, then restart. The server .env, storage and database data are not changed."
            )
        else:
            sub = "create the subdomain if it's missing and request SSL, " if p["create_subdomain"] else ""
            db = {"none": "no database", "existing": f"database {p['db_name'] or '?'}", "create": f"create database {p['db_name'] or '?'}"}[p["db_mode"] or "none"]
            text = (
                f"First deploy of {domain} into {folder}: {sub}{db}, write the production .env, pick a free local port, "
                "install the watchdog and cron, run migrations and start the app."
            )
        self.plan.configure(text=text)
        if p["deploy_kind"] == "update":
            self.subdomain_option.grid_remove()
        else:
            self.subdomain_option.grid()
        self.deploy_button.configure(text="Deploy update" if p["deploy_kind"] == "update" else "Deploy new project")

    def _go_deploy(self, kind: str) -> None:
        self.form.set("deploy_kind", kind)
        if kind == "new" and not self.form.get("remote_dir") and self.form.get("name"):
            self._suggest_folder()
        self.show("deploy")

    def _browse_project(self) -> None:
        path = filedialog.askdirectory(title="Choose the Laravel Rust project folder")
        if path:
            self.form.set("project_path", str(Path(path)))
            if not self.form.get("name"):
                self.form.set("name", Path(path).name)
            self._show_inspection(str(Path(path)))

    def _browse_file(self, key: str) -> None:
        path = filedialog.askopenfilename(title="Choose a file")
        if path:
            self.form.set(key, str(Path(path)))

    def _show_inspection(self, path: str, quiet: bool = False) -> None:
        body = self.inspection.body
        for widget in body.winfo_children():
            widget.destroy()
        self._inspection_path, self._inspection_cache = path, {}
        if not path:
            ctk.CTkLabel(body, text="Choose the project folder to see what will be deployed.", font=t.font(13), text_color=t.MUTED).grid(row=0, column=0, sticky="w")
            return
        info = inspect_project(path)
        self._inspection_cache = info
        if not info.get("ok"):
            ctk.CTkLabel(body, text="  ".join(info.get("errors", [])), font=t.font(13), text_color=t.RED, justify="left", wraplength=800).grid(row=0, column=0, sticky="w")
            return
        rows = ctk.CTkFrame(body, fg_color="transparent")
        rows.grid(row=0, column=0, sticky="ew")
        info_rows(rows, [
            ("Package", info.get("package", "")),
            ("Binary", info.get("binary", "")),
            ("Laravel Rust", info.get("laravel_rust") or "unknown"),
            ("Migrations", str(info.get("migrations", 0))),
            ("Frontend", "built (manifest found)" if info.get("has_manifest") else ("package.json found" if info.get("has_package_json") else "none")),
        ])
        for index, warning in enumerate(info.get("warnings", []), start=1):
            ctk.CTkLabel(body, text="!  " + warning, font=t.font(12), text_color=t.AMBER, justify="left", wraplength=800).grid(row=index, column=0, sticky="w", pady=(4, 0))
        if not self.form.get("binary_name") and not quiet:
            pass
        self._refresh_overview()

    def _parse_ssh(self) -> None:
        result = parse_ssh_command(self.form.get("ssh_command"))
        if not result["host"]:
            messagebox.showwarning("SSH command", "Couldn't find a host in that command. It should look like: ssh -p 22 user@host")
            return
        for key in ("host", "port", "username"):
            if result[key]:
                self.form.set(key, result[key])
        if result["key_path"]:
            self.form.set("key_path", result["key_path"])

    def _suggest_folder(self) -> None:
        domain = self.form.get("domain")
        name = domain.split(".")[0] if domain else config.slugify(self.form.get("name"))
        self.form.set("remote_dir", f"~/apps/{config.slugify(name)}")

    def _preview_env(self) -> None:
        profile = self.form.profile()
        url = None
        if profile.get("db_mode") in {"existing", "create"} and profile.get("db_name") and profile.get("db_user"):
            driver = profile.get("db_driver") or "auto"
            driver = "mariadb" if driver == "auto" else driver
            url = f"{driver}://{profile['db_user']}:{profile.get('db_password') or 'secret'}@{profile.get('db_host') or '127.0.0.1'}:{profile.get('db_port') or 3306}/{profile['db_name']}"
        text, notes = compose_env(profile, url, existing_key="base64:generated-on-first-deploy")
        self.env_preview.configure(state="normal")
        self.env_preview.delete("1.0", "end")
        self.env_preview.insert("1.0", "\n".join(f"# {n}" for n in notes) + "\n\n" + envfile.mask(text))
        self.env_preview.configure(state="disabled")

    # ---------------------------------------------------------------- jobs

    def _busy(self) -> bool:
        if self.job and self.job.running:
            messagebox.showinfo("Busy", "Another task is still running. Wait for it or cancel it.")
            return True
        return False

    def _start_deploy(self) -> None:
        if self._busy():
            return
        profile = self.form.profile()
        errors = validate(profile, for_deploy=True)
        if errors:
            messagebox.showwarning("Not ready yet", "\n\n".join(errors))
            return
        if not self._save(quiet=True):
            return
        kind = profile["deploy_kind"]
        question = (
            f"Deploy an update to {profile['domain']}?\n\nYour code is built and uploaded. "
            "The database is backed up before migrations; .env and data are kept."
            if kind == "update"
            else f"Deploy {profile['domain']} as a new project into {profile['remote_dir']}?"
        )
        if not messagebox.askyesno("Deploy", question):
            return
        job = Job("deploy", f"{KINDS[kind]}: {profile['name']}", STEPS)
        self.steps.reset()
        self.deploy_console.clear("Starting…")
        self._watch(job, (self.deploy_console, self.deploy_badge, self.steps))
        self.cancel_button.configure(state="normal")
        self.deploy_button.configure(state="disabled")
        start_thread(Deployment(job, dict(profile)).run)

    def _run_tool(self, tool: str, risky: bool = False) -> None:
        if self._busy():
            return
        profile = self.form.profile()
        if risky and not messagebox.askyesno(TOOLS[tool], f"{TOOLS[tool]} on {profile['host'] or 'the server'}?"):
            return
        job = Job(tool, TOOLS[tool])
        self.show("tools")
        self.tool_title.configure(text=TOOLS[tool])
        self.tool_console.clear("Starting…")
        self._watch(job, (self.tool_console, self.tool_badge, None))
        start_thread(run_tool, job, dict(profile), tool)

    def _watch(self, job: Job, target) -> None:
        self.job, self.job_target, self.cursor = job, target, 0
        target[1].set("running", "Running")
        self.after(120, self._poll)

    def _poll(self) -> None:
        job, (console, badge, steps) = self.job, self.job_target
        snap = job.snapshot(self.cursor)
        self.cursor = snap["cursor"]
        console.write(snap["logs"])
        if steps:
            steps.update_steps(snap["steps"])
            self.deploy_timer.configure(text=time.strftime("%M:%S", time.gmtime(snap["elapsed"])))
        if snap["running"]:
            self.after(150, self._poll)
            return
        labels = {"ok": "Done", "failed": "Failed", "cancelled": "Cancelled"}
        badge.set(snap["status"], labels.get(snap["status"], snap["status"]))
        if steps:
            self._deploy_finished(snap)

    def _deploy_finished(self, snap: dict) -> None:
        self.cancel_button.configure(state="disabled")
        self.deploy_button.configure(state="normal")
        data = snap.get("data", {})
        for key in ("db_name", "db_user", "db_password", "app_port"):
            if key in data:
                self.form.set(key, data[key])
        saved = config.load_profile(self.current_slug) if self.current_slug else {}
        self.form.extra["last_deploy"] = saved.get("last_deploy")
        if snap["status"] == "ok" and self.form.get("deploy_kind") == "new":
            self.form.set("deploy_kind", "update")  # from now on this project is updated
        if self.current_slug:
            self._save(quiet=True)
        self._refresh_overview()
        if "db_password" in data and not self.form.get("remember_secrets"):
            messagebox.showinfo(
                "Database password",
                "A password was generated for the new database user. It is in the server .env and on the "
                "Database page now. Turn on “Remember passwords” or note it somewhere safe.",
            )
        if snap["status"] == "ok":
            messagebox.showinfo("Deploy", snap["summary"])
        elif snap["status"] == "failed":
            messagebox.showerror("Deploy failed", snap["summary"])

    def _cancel(self) -> None:
        if self.job and self.job.running:
            self.job.cancel_requested = True
            self.job.log("warn", "Cancelling…")

    def _on_close(self) -> None:
        if self.job and self.job.running and not messagebox.askyesno(
            "Task running", "A task is still running on the server. Close anyway?"
        ):
            return
        if self.dirty and self.current_slug and messagebox.askyesno("Unsaved changes", "Save the changes to this profile?"):
            self._save(quiet=True)
        self.destroy()


def main() -> None:
    if os.name == "nt":
        try:
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("LokyForDev.LokyForDeploy")
        except (AttributeError, OSError):
            pass
    App().mainloop()
