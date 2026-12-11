"""Form binding and the building blocks every page uses."""

import tkinter as tk
from collections.abc import Callable

import customtkinter as ctk

from .. import config
from . import theme as t


class Form:
    """Holds one Tk variable per profile field, so every page edits the same profile."""

    def __init__(self, on_change: Callable[[], None]):
        self.vars: dict[str, tk.Variable] = {}
        self.texts: dict[str, ctk.CTkTextbox] = {}
        self._on_change = on_change
        self._loading = False
        for key, default in config.DEFAULTS.items():
            if key == "last_deploy":
                continue
            if isinstance(default, bool):
                var: tk.Variable = tk.BooleanVar(value=default)
            else:
                var = tk.StringVar(value="" if default is None else str(default))
            var.trace_add("write", self._changed)
            self.vars[key] = var
        for key in config.SECRET_FIELDS:
            var = tk.StringVar(value="")
            var.trace_add("write", self._changed)
            self.vars[key] = var
        self.extra: dict = {}

    def _changed(self, *_):
        if not self._loading:
            self._on_change()

    def __getitem__(self, key: str) -> tk.Variable:
        return self.vars[key]

    def get(self, key: str):
        if key in self.texts:
            return self.texts[key].get("1.0", "end").rstrip("\n")
        return self.vars[key].get()

    def set(self, key: str, value) -> None:
        if key in self.texts:
            box = self.texts[key]
            box.delete("1.0", "end")
            box.insert("1.0", value or "")
            return
        var = self.vars[key]
        var.set(bool(value) if isinstance(var, tk.BooleanVar) else ("" if value is None else str(value)))

    def profile(self) -> dict:
        data: dict = {}
        for key, default in config.DEFAULTS.items():
            if key == "last_deploy":
                data[key] = self.extra.get("last_deploy")
                continue
            value = self.get(key)
            if isinstance(default, int) and not isinstance(default, bool):
                try:
                    value = int(str(value).strip())
                except ValueError:
                    value = default
            elif isinstance(value, str):
                value = value.strip() if key != "env_extra" else value
            data[key] = value
        for key in config.SECRET_FIELDS:
            data[key] = self.vars[key].get()
        return data

    def load(self, profile: dict) -> None:
        self._loading = True
        try:
            for key in list(self.vars) + list(self.texts):
                if key in profile:
                    self.set(key, profile[key])
            self.extra = {"last_deploy": profile.get("last_deploy")}
        finally:
            self._loading = False


# ---------------------------------------------------------------- layout pieces


def auto_wrap(label: ctk.CTkLabel, margin: int = 48) -> ctk.CTkLabel:
    """Wraps the label's text to its container's width (CustomTkinter scales wraplength by the DPI)."""

    def resize(event):
        scaling = label._get_widget_scaling() if hasattr(label, "_get_widget_scaling") else 1.0
        label.configure(wraplength=max(160, int(event.width / scaling) - margin))

    label.master.bind("<Configure>", resize, add="+")
    return label


class Page(ctk.CTkScrollableFrame):
    def __init__(self, master, eyebrow: str, title: str, description: str = ""):
        super().__init__(master, fg_color=t.PAPER, corner_radius=0)
        self.grid_columnconfigure(0, weight=1)
        head = ctk.CTkFrame(self, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew", padx=40, pady=(34, 18))
        ctk.CTkLabel(head, text=eyebrow, font=t.font(12, "bold"), text_color=t.MUTED).pack(anchor="w")
        self.title_label = ctk.CTkLabel(head, text=title, font=t.font(34, "bold"), text_color=t.TEXT)
        self.title_label.pack(anchor="w", pady=(2, 0))
        if description:
            ctk.CTkLabel(
                head, text=description, font=t.font(14), text_color=t.MUTED, justify="left", wraplength=760
            ).pack(anchor="w", pady=(6, 0))
        self._row = 1

    def add(self, widget, pady=(0, 16)):
        widget.grid(row=self._row, column=0, sticky="ew", padx=40, pady=pady)
        self._row += 1
        return widget


class Card(ctk.CTkFrame):
    def __init__(self, master, title: str = "", subtitle: str = "", dark: bool = False, columns: int = 2):
        super().__init__(
            master,
            fg_color=t.INK if dark else t.CARD,
            corner_radius=14,
            border_width=0 if dark else 1,
            border_color=t.LINE,
        )
        self.dark = dark
        self.body = ctk.CTkFrame(self, fg_color="transparent")
        if title:
            ctk.CTkLabel(
                self, text=title, font=t.font(16, "bold"), text_color="#FFFFFF" if dark else t.TEXT
            ).pack(anchor="w", padx=22, pady=(18, 0))
        if subtitle:
            ctk.CTkLabel(
                self,
                text=subtitle,
                font=t.font(13),
                text_color=t.FAINT if dark else t.MUTED,
                justify="left",
                wraplength=700,
            ).pack(anchor="w", padx=22, pady=(2, 0))
        self.body.pack(fill="both", expand=True, padx=22, pady=(14, 20))
        for column in range(columns):
            self.body.grid_columnconfigure(column, weight=1, uniform="col")
        self.columns = columns
        self._cell = 0

    def place(self, widget, span: int = 1):
        row, column = divmod(self._cell, self.columns)
        if column + span > self.columns:
            row, column = row + 1, 0
            self._cell = row * self.columns
        widget.grid(row=row, column=column, columnspan=span, sticky="new", padx=(0, 14), pady=(0, 14))
        self._cell += span
        return widget

    def full(self, widget):
        if self._cell % self.columns:
            self._cell += self.columns - self._cell % self.columns
        return self.place(widget, span=self.columns)


def button(master, text: str, command, kind: str = "primary", width: int = 0, height: int = 38) -> ctk.CTkButton:
    styles = {
        "primary": dict(fg_color=t.INK, hover_color=t.INK_3, text_color="#FFFFFF", border_width=0),
        "light": dict(fg_color="#FFFFFF", hover_color=t.SOFT, text_color=t.INK, border_width=0),
        "ghost": dict(fg_color="transparent", hover_color=t.SOFT, text_color=t.INK, border_width=1, border_color=t.LINE),
        "ghost-dark": dict(fg_color="transparent", hover_color=t.INK_3, text_color="#FFFFFF", border_width=1, border_color=t.INK_3),
        "danger": dict(fg_color="transparent", hover_color="#FBEAEA", text_color=t.RED, border_width=1, border_color="#F0C8C8"),
    }
    options = dict(styles[kind])
    if width:
        options["width"] = width
    return ctk.CTkButton(
        master, text=text, command=command, height=height, corner_radius=height // 2, font=t.font(13, "bold"), **options
    )


def labelled(master, label: str, hint: str = "") -> ctk.CTkFrame:
    frame = ctk.CTkFrame(master, fg_color="transparent")
    ctk.CTkLabel(frame, text=label, font=t.font(12, "bold"), text_color=t.TEXT).pack(anchor="w")
    frame.hint = hint
    return frame


def finish_labelled(frame: ctk.CTkFrame) -> ctk.CTkFrame:
    if frame.hint:
        ctk.CTkLabel(
            frame, text=frame.hint, font=t.font(11), text_color=t.MUTED, justify="left", wraplength=360
        ).pack(anchor="w", pady=(4, 0))
    return frame


def entry(master, form: Form, key: str, label: str, hint: str = "", placeholder: str = "", secret: bool = False):
    frame = labelled(master, label, hint)
    row = ctk.CTkFrame(frame, fg_color="transparent")
    row.pack(fill="x", pady=(5, 0))
    box = ctk.CTkEntry(
        row,
        textvariable=form[key],
        placeholder_text=placeholder or None,
        height=38,
        corner_radius=10,
        border_width=1,
        border_color=t.LINE,
        fg_color="#FFFFFF",
        text_color=t.TEXT,
        font=t.font(13),
        show="•" if secret else "",
    )
    box.pack(side="left", fill="x", expand=True)
    frame.entry = box
    frame.row = row
    if secret:
        state = {"shown": False}

        def toggle():
            state["shown"] = not state["shown"]
            box.configure(show="" if state["shown"] else "•")
            eye.configure(text="Hide" if state["shown"] else "Show")

        eye = button(row, "Show", toggle, "ghost", width=64, height=38)
        eye.pack(side="left", padx=(8, 0))
    return finish_labelled(frame)


def entry_action(frame: ctk.CTkFrame, text: str, command) -> ctk.CTkButton:
    action = button(frame.row, text, command, "ghost", height=38)
    action.pack(side="left", padx=(8, 0))
    return action


def switch(master, form: Form, key: str, label: str, hint: str = "") -> ctk.CTkFrame:
    frame = ctk.CTkFrame(master, fg_color="transparent")
    ctk.CTkCheckBox(
        frame,
        text=label,
        variable=form[key],
        onvalue=True,
        offvalue=False,
        font=t.font(13, "bold"),
        text_color=t.TEXT,
        fg_color=t.INK,
        hover_color=t.INK_3,
        border_color="#BDBDB7",
        border_width=2,
        checkmark_color="#FFFFFF",
        checkbox_width=20,
        checkbox_height=20,
        corner_radius=5,
    ).pack(anchor="w")
    if hint:
        ctk.CTkLabel(frame, text=hint, font=t.font(11), text_color=t.MUTED, justify="left", wraplength=360).pack(
            anchor="w", padx=(28, 0)
        )
    return frame


def choice(master, form: Form, key: str, label: str, options: list[tuple[str, str]], hint: str = "", segmented=False):
    """A dropdown (or segmented control) showing labels but storing values in the form."""
    frame = labelled(master, label, hint)
    by_value = dict(options)
    by_label = {text: value for value, text in options}
    shown = tk.StringVar(value=by_value.get(form[key].get(), options[0][1]))

    def pick(text: str):
        form[key].set(by_label[text])

    def sync(*_):
        text = by_value.get(form[key].get())
        if text and shown.get() != text:
            shown.set(text)

    form[key].trace_add("write", sync)
    if segmented:
        widget = Segmented(frame, options, form[key])
    else:
        widget = ctk.CTkOptionMenu(
            frame,
            values=[text for _, text in options],
            variable=shown,
            command=pick,
            height=38,
            corner_radius=10,
            font=t.font(13),
            dropdown_font=t.font(13),
            fg_color="#FFFFFF",
            button_color="#FFFFFF",
            button_hover_color=t.SOFT,
            text_color=t.TEXT,
            dropdown_fg_color="#FFFFFF",
            dropdown_hover_color=t.SOFT,
            dropdown_text_color=t.TEXT,
        )
    widget.pack(fill="x", pady=(5, 0))
    frame.widget = widget
    return finish_labelled(frame)


class Segmented(ctk.CTkFrame):
    """Pill buttons side by side; the chosen one is ink, the others outlined."""

    def __init__(self, master, options: list[tuple[str, str]], var: tk.Variable, on_pick=None):
        super().__init__(master, fg_color=t.SOFT, corner_radius=12)
        self.var = var
        self.buttons = {}
        for index, (value, text) in enumerate(options):
            item = ctk.CTkButton(
                self,
                text=text,
                height=34,
                corner_radius=10,
                font=t.font(13, "bold"),
                border_width=0,
                command=lambda v=value: (var.set(v), on_pick and on_pick(v)),
            )
            item.grid(row=0, column=index, sticky="ew", padx=3, pady=3)
            self.grid_columnconfigure(index, weight=1, uniform="seg")
            self.buttons[value] = item
        var.trace_add("write", lambda *_: self.refresh())
        self.refresh()

    def refresh(self):
        for value, item in self.buttons.items():
            if value == self.var.get():
                item.configure(fg_color=t.INK, hover_color=t.INK_3, text_color="#FFFFFF")
            else:
                item.configure(fg_color=t.SOFT, hover_color=t.LINE, text_color=t.MUTED)


def textbox(master, form: Form, key: str, label: str, hint: str = "", height: int = 160) -> ctk.CTkFrame:
    frame = labelled(master, label, hint)
    box = ctk.CTkTextbox(
        frame,
        height=height,
        corner_radius=10,
        border_width=1,
        border_color=t.LINE,
        fg_color="#FFFFFF",
        text_color=t.TEXT,
        font=t.mono(12),
        wrap="none",
    )
    box.pack(fill="x", pady=(5, 0))
    box.bind("<<Modified>>", lambda _e: (form._changed(), box.edit_modified(False)))
    form.texts[key] = box
    return finish_labelled(frame)


def info_rows(master, rows: list[tuple[str, str]], dark: bool = False) -> None:
    for widget in master.winfo_children():
        widget.destroy()
    master.grid_columnconfigure(1, weight=1)
    for index, (name, value) in enumerate(rows):
        ctk.CTkLabel(master, text=name, font=t.font(12), text_color=t.FAINT if dark else t.MUTED).grid(
            row=index, column=0, sticky="w", padx=(0, 18), pady=3
        )
        ctk.CTkLabel(
            master,
            text=value,
            font=t.font(13, "bold"),
            text_color="#FFFFFF" if dark else t.TEXT,
            justify="left",
            wraplength=620,
            anchor="w",
        ).grid(row=index, column=1, sticky="w", pady=3)


class Badge(ctk.CTkLabel):
    COLORS = {
        "idle": (t.SOFT, t.MUTED),
        "running": ("#DBE4FB", t.BLUE),
        "ok": ("#DCF2E3", t.GREEN),
        "warn": ("#FBEBD5", t.AMBER),
        "failed": ("#F9DEDE", t.RED),
        "cancelled": ("#FBEBD5", t.AMBER),
    }

    def __init__(self, master):
        super().__init__(master, text="Idle", font=t.font(12, "bold"), corner_radius=11, height=24, padx=12)
        self.set("idle", "Idle")

    def set(self, status: str, text: str) -> None:
        bg, fg = self.COLORS.get(status, self.COLORS["idle"])
        self.configure(text=text, fg_color=bg, text_color=fg)


class Console(ctk.CTkTextbox):
    LEVELS = {
        "ok": "#4ADE80",
        "warn": "#FBBF24",
        "error": "#F87171",
        "step": "#FFFFFF",
        "info": t.CONSOLE_TEXT,
        "out": "#8A8A85",
        "dim": "#5A5A55",
    }

    def __init__(self, master, height: int = 380):
        super().__init__(
            master,
            height=height,
            corner_radius=14,
            fg_color=t.CONSOLE_BG,
            text_color=t.CONSOLE_TEXT,
            font=t.mono(12),
            wrap="word",
            border_width=0,
        )
        for level, color in self.LEVELS.items():
            self.tag_config(level, foreground=color)
        self.tag_config("time", foreground="#4A4A46")
        self.clear()

    def clear(self, text: str = "Output appears here.") -> None:
        self.configure(state="normal")
        self.delete("1.0", "end")
        self.insert("end", text + "\n", "dim")
        self.configure(state="disabled")
        self._fresh = True

    def write(self, entries: list[dict]) -> None:
        if not entries:
            return
        self.configure(state="normal")
        if self._fresh:
            self.delete("1.0", "end")
            self._fresh = False
        prefixes = {"step": "▸ ", "ok": "✓ ", "warn": "! ", "error": "✕ "}
        for item in entries:
            level = item.get("level", "info")
            self.insert("end", f"{item.get('t', '')}  ", "time")
            self.insert("end", prefixes.get(level, "  ") + item.get("text", "") + "\n", level)
        self.see("end")
        self.configure(state="disabled")


class StepList(ctk.CTkFrame):
    ICONS = {"pending": "○", "running": "◐", "done": "✓", "failed": "✕", "skipped": "–", "warn": "!"}
    COLORS = {"pending": t.FAINT, "running": t.BLUE, "done": t.GREEN, "failed": t.RED, "skipped": t.FAINT, "warn": t.AMBER}

    def __init__(self, master, steps: list[tuple[str, str]]):
        super().__init__(master, fg_color=t.CARD, corner_radius=14, border_width=1, border_color=t.LINE)
        self.rows: dict[str, tuple] = {}
        ctk.CTkLabel(self, text="Steps", font=t.font(15, "bold"), text_color=t.TEXT).pack(anchor="w", padx=20, pady=(16, 6))
        for sid, label in steps:
            row = ctk.CTkFrame(self, fg_color="transparent")
            row.pack(fill="x", padx=20, pady=3)
            icon = ctk.CTkLabel(row, text="○", width=22, font=t.font(15, "bold"), text_color=t.FAINT)
            icon.pack(side="left", anchor="n")
            texts = ctk.CTkFrame(row, fg_color="transparent")
            texts.pack(side="left", fill="x", expand=True)
            name = ctk.CTkLabel(texts, text=label, font=t.font(13), text_color=t.TEXT, anchor="w")
            name.pack(anchor="w")
            detail = ctk.CTkLabel(texts, text="", font=t.font(11), text_color=t.MUTED, anchor="w", wraplength=230, justify="left")
            self.rows[sid] = (icon, name, detail)
        ctk.CTkFrame(self, fg_color="transparent", height=10).pack()

    def reset(self) -> None:
        for icon, name, detail in self.rows.values():
            icon.configure(text="○", text_color=t.FAINT)
            name.configure(text_color=t.TEXT, font=t.font(13))
            detail.configure(text="")
            detail.pack_forget()

    def update_steps(self, steps: list[dict]) -> None:
        for step in steps:
            if step["id"] not in self.rows:
                continue
            icon, name, detail = self.rows[step["id"]]
            status = step["status"]
            icon.configure(text=self.ICONS.get(status, "○"), text_color=self.COLORS.get(status, t.FAINT))
            name.configure(
                text_color=t.FAINT if status == "skipped" else t.TEXT,
                font=t.font(13, "bold" if status == "running" else "normal"),
            )
            if step.get("detail"):
                detail.configure(text=step["detail"], text_color=t.RED if status == "failed" else t.MUTED)
                detail.pack(anchor="w")
            else:
                detail.pack_forget()
