"""Colours and type for the dashboard look: ink sidebar, off-white canvas, white cards."""

import customtkinter as ctk

INK = "#0A0A0A"
INK_2 = "#1A1A1A"
INK_3 = "#2A2A2A"
PAPER = "#F5F5F3"
CARD = "#FFFFFF"
LINE = "#E4E4DF"
SOFT = "#EDEDEA"
TEXT = "#0A0A0A"
MUTED = "#6B6B66"
FAINT = "#A3A3A0"

GREEN = "#15803D"
AMBER = "#B45309"
RED = "#B91C1C"
BLUE = "#1D4ED8"

CONSOLE_BG = "#0F0F0F"
CONSOLE_TEXT = "#D4D4D0"

FAMILY = "Segoe UI"
MONO = "Cascadia Mono"

STATUS_COLORS = {"ok": GREEN, "done": GREEN, "running": BLUE, "warn": AMBER, "failed": RED, "cancelled": AMBER}


def font(size: int = 13, weight: str = "normal") -> ctk.CTkFont:
    return ctk.CTkFont(family=FAMILY, size=size, weight=weight)


def mono(size: int = 12) -> ctk.CTkFont:
    return ctk.CTkFont(family=MONO, size=size)
