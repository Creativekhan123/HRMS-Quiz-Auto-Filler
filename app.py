"""Modern customtkinter desktop application for HRMS Quiz Auto-Filler."""

from __future__ import annotations

import datetime
import os
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox
from typing import Any

os.environ.setdefault("WDM_LOG", "0")

import customtkinter as ctk

from automator import AutomationStopped, HRMSQuizAutomator
from parser import build_quiz_batches, parse_files, parse_text

SPEED_PRESETS = {
    "Safe (0.8s)": 0.8,
    "Normal (0.4s)": 0.4,
    "Fast (0.15s)": 0.15,
}

LOG_COLORS = {
    "INFO": "#3B82F6",
    "SUCCESS": "#10B981",
    "WARN": "#F59E0B",
    "ERROR": "#EF4444",
}


class ErrorDetailsDialog(ctk.CTkToplevel):
    """Modal window showing full parser validation diagnostics."""

    def __init__(self, master: ctk.CTk, errors: list[str]) -> None:
        super().__init__(master)
        self.title("Parser Validation Errors")
        self.geometry("640x420")
        self.minsize(520, 320)
        self.transient(master)
        self.grab_set()

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        header = ctk.CTkLabel(
            self,
            text=f"Found {len(errors)} validation issue(s)",
            font=ctk.CTkFont(size=16, weight="bold"),
            text_color="#EF4444",
            anchor="w",
        )
        header.grid(row=0, column=0, padx=16, pady=(16, 8), sticky="ew")

        box = ctk.CTkTextbox(self, wrap="word", font=ctk.CTkFont(size=13))
        box.grid(row=1, column=0, padx=16, pady=8, sticky="nsew")
        box.insert("1.0", "\n\n".join(f"{idx}. {err}" for idx, err in enumerate(errors, start=1)))
        box.configure(state="disabled")

        close_btn = ctk.CTkButton(self, text="Close", width=110, command=self.destroy)
        close_btn.grid(row=2, column=0, padx=16, pady=(8, 16), sticky="e")


class ReviewGateDialog(ctk.CTkToplevel):
    """Modal safety gate requiring manual review & 'Create' click before the next quiz."""

    def __init__(
        self,
        master: ctk.CTk,
        quiz_name: str,
        question_count: int,
        quiz_index: int,
        total_quizzes: int,
        on_decision: Any,
    ) -> None:
        super().__init__(master)
        self.title("Manual Review Required — Do Not Auto-Submit")
        self.geometry("540x250")
        self.resizable(False, False)
        self.transient(master)
        self.grab_set()
        self._decided = False
        self._on_decision = on_decision

        self.protocol("WM_DELETE_WINDOW", lambda: self._finish(False))
        self.grid_columnconfigure(0, weight=1)

        title_lbl = ctk.CTkLabel(
            self,
            text=f"Quiz {quiz_index}/{total_quizzes} Ready for Review",
            font=ctk.CTkFont(size=18, weight="bold"),
            text_color="#10B981",
        )
        title_lbl.grid(row=0, column=0, padx=20, pady=(20, 10), sticky="w")

        is_last = quiz_index >= total_quizzes
        next_prompt = (
            "click 'Finish' here."
            if is_last
            else "click 'Continue to Next Quiz' here (or 'Stop')."
        )
        body = ctk.CTkLabel(
            self,
            text=(
                f"Quiz '{quiz_name}' ({question_count} questions) is filled!\n\n"
                f"Please review it in Chrome and click 'Create' manually, then {next_prompt}"
            ),
            wraplength=490,
            justify="left",
            font=ctk.CTkFont(size=13),
        )
        body.grid(row=1, column=0, padx=20, pady=(4, 18), sticky="ew")

        btn_row = ctk.CTkFrame(self, fg_color="transparent")
        btn_row.grid(row=2, column=0, padx=20, pady=(0, 20), sticky="e")

        stop_btn = ctk.CTkButton(
            btn_row,
            text="Stop",
            width=110,
            fg_color="#DC2626",
            hover_color="#B91C1C",
            command=lambda: self._finish(False),
        )
        stop_btn.pack(side="left", padx=(0, 10))

        continue_text = "Finish" if is_last else "Continue to Next Quiz"
        cont_btn = ctk.CTkButton(
            btn_row,
            text=continue_text,
            width=190,
            fg_color="#16A34A",
            hover_color="#15803D",
            command=lambda: self._finish(True),
        )
        cont_btn.pack(side="left")

    def _finish(self, should_continue: bool) -> None:
        if self._decided:
            return
        self._decided = True
        self.grab_release()
        self.destroy()
        self._on_decision(should_continue)


def _get_app_dir() -> Path:
    """Return the folder containing the .exe (when frozen) or app.py (when run from source)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


class HRMSQuizApp(ctk.CTk):
    """Main desktop GUI for parsing MCQ banks and automating HRMS Quiz creation."""

    def __init__(self, workspace_dir: Path | None = None) -> None:
        super().__init__()
        self.workspace_dir = workspace_dir or _get_app_dir()

        ctk.set_appearance_mode("System")
        ctk.set_default_color_theme("blue")

        self.title("HRMS Quiz Auto-Filler — Course Master Automation")
        self.geometry("1280x820")
        self.minsize(1180, 760)

        # Data state
        self.loaded_files: list[Path] = []
        self.parsed_questions: list[dict[str, Any]] = []
        self.parsed_batches: list[dict[str, Any]] = []
        self.parse_errors: list[str] = []

        # Worker state
        self._worker_thread: threading.Thread | None = None
        self._is_running = False
        self.automator = HRMSQuizAutomator(
            workspace_dir=self.workspace_dir,
            log_callback=self._threadsafe_log,
            progress_callback=self._threadsafe_progress,
        )

        # Tk control variables
        self.mode_var = tk.StringVar(value="single")
        self.chunk_size_var = tk.StringVar(value="10")
        self.prefix_var = tk.StringVar(value="")
        self.desc_var = tk.StringVar(value="")
        self.start_q_var = tk.StringVar(value="1")
        self.speed_var = tk.StringVar(value="Normal (0.4s)")
        self.keep_session_var = tk.BooleanVar(value=True)
        self.appearance_var = tk.StringVar(value="System")

        self._build_layout()
        self._auto_detect_chapter1()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------
    def _build_layout(self) -> None:
        self.grid_columnconfigure(0, weight=11)
        self.grid_columnconfigure(1, weight=9)
        self.grid_rowconfigure(1, weight=1)

        # Top header bar
        header = ctk.CTkFrame(self, corner_radius=0, height=54)
        header.grid(row=0, column=0, columnspan=2, sticky="ew")
        header.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            header,
            text="HRMS Quiz Auto-Filler",
            font=ctk.CTkFont(size=19, weight="bold"),
        ).grid(row=0, column=0, padx=18, pady=12, sticky="w")

        theme_box = ctk.CTkFrame(header, fg_color="transparent")
        theme_box.grid(row=0, column=1, padx=16, pady=10, sticky="e")
        ctk.CTkLabel(theme_box, text="Theme:", font=ctk.CTkFont(size=12)).pack(side="left", padx=(0, 6))
        ctk.CTkOptionMenu(
            theme_box,
            values=["System", "Dark", "Light"],
            variable=self.appearance_var,
            width=105,
            command=ctk.set_appearance_mode,
        ).pack(side="left")

        # Main panels
        self._build_left_panel()
        self._build_right_panel()

    def _build_left_panel(self) -> None:
        left = ctk.CTkFrame(self, corner_radius=10)
        left.grid(row=1, column=0, padx=(14, 7), pady=12, sticky="nsew")
        left.grid_columnconfigure(0, weight=1)
        left.grid_rowconfigure(2, weight=1)

        # 1. Source Tabs
        self.source_tabs = ctk.CTkTabview(left, height=205)
        self.source_tabs.grid(row=0, column=0, padx=12, pady=(10, 8), sticky="ew")
        files_tab = self.source_tabs.add("Files")
        paste_tab = self.source_tabs.add("Paste Text")

        # Files Tab
        files_tab.grid_columnconfigure(0, weight=1)
        files_tab.grid_rowconfigure(1, weight=1)

        file_btn_row = ctk.CTkFrame(files_tab, fg_color="transparent")
        file_btn_row.grid(row=0, column=0, sticky="ew", pady=(0, 6))

        ctk.CTkButton(
            file_btn_row,
            text="Browse .txt Files",
            width=150,
            command=self._browse_files,
        ).pack(side="left", padx=(0, 8))

        ctk.CTkButton(
            file_btn_row,
            text="Clear Files",
            width=100,
            fg_color="gray40",
            hover_color="gray30",
            command=self._clear_files,
        ).pack(side="left")

        self.files_count_lbl = ctk.CTkLabel(
            file_btn_row,
            text="No files loaded",
            font=ctk.CTkFont(size=12),
            text_color=("gray35", "gray70"),
        )
        self.files_count_lbl.pack(side="right", padx=6)

        self.files_listbox = ctk.CTkTextbox(files_tab, height=110, wrap="none", font=ctk.CTkFont(size=12))
        self.files_listbox.grid(row=1, column=0, sticky="nsew")
        self.files_listbox.configure(state="disabled")

        # Paste Text Tab
        paste_tab.grid_columnconfigure(0, weight=1)
        paste_tab.grid_rowconfigure(1, weight=1)

        paste_btn_row = ctk.CTkFrame(paste_tab, fg_color="transparent")
        paste_btn_row.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        ctk.CTkLabel(
            paste_btn_row,
            text="Paste MCQ text below (Q1., A.–D., Correct answer: X):",
            font=ctk.CTkFont(size=12),
        ).pack(side="left")
        ctk.CTkButton(
            paste_btn_row,
            text="Clear",
            width=80,
            fg_color="gray40",
            hover_color="gray30",
            command=lambda: self.paste_textbox.delete("1.0", "end"),
        ).pack(side="right")

        self.paste_textbox = ctk.CTkTextbox(paste_tab, height=110, wrap="word", font=ctk.CTkFont(size=12))
        self.paste_textbox.grid(row=1, column=0, sticky="nsew")

        # 2. Parse & Status Bar
        parse_bar = ctk.CTkFrame(left, fg_color="transparent")
        parse_bar.grid(row=1, column=0, padx=12, pady=(2, 8), sticky="ew")
        parse_bar.grid_columnconfigure(1, weight=1)

        self.parse_btn = ctk.CTkButton(
            parse_bar,
            text="Parse & Validate",
            height=36,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._parse_and_validate,
        )
        self.parse_btn.grid(row=0, column=0, padx=(0, 10), sticky="w")

        self.status_pill = ctk.CTkButton(
            parse_bar,
            text="Not parsed yet",
            height=34,
            corner_radius=17,
            fg_color=("gray75", "gray28"),
            hover_color=("gray70", "gray32"),
            text_color=("gray15", "gray90"),
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._show_error_details,
        )
        self.status_pill.grid(row=0, column=1, sticky="ew")

        # 3. Scrollable Preview List
        preview_header = ctk.CTkFrame(left, fg_color="transparent")
        preview_header.grid(row=2, column=0, padx=12, pady=(0, 12), sticky="nsew")
        preview_header.grid_columnconfigure(0, weight=1)
        preview_header.grid_rowconfigure(1, weight=1)

        self.preview_title_lbl = ctk.CTkLabel(
            preview_header,
            text="Question Preview",
            font=ctk.CTkFont(size=14, weight="bold"),
            anchor="w",
        )
        self.preview_title_lbl.grid(row=0, column=0, pady=(0, 6), sticky="ew")

        self.preview_scroll = ctk.CTkScrollableFrame(preview_header, corner_radius=8)
        self.preview_scroll.grid(row=1, column=0, sticky="nsew")
        self.preview_scroll.grid_columnconfigure(0, weight=1)

    def _build_right_panel(self) -> None:
        right = ctk.CTkFrame(self, corner_radius=10)
        right.grid(row=1, column=1, padx=(7, 14), pady=12, sticky="nsew")
        right.grid_columnconfigure(0, weight=1)
        right.grid_rowconfigure(3, weight=1)

        # 1. Batch / Creation Mode Card
        mode_card = ctk.CTkFrame(right, corner_radius=8)
        mode_card.grid(row=0, column=0, padx=12, pady=(12, 8), sticky="ew")
        mode_card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            mode_card,
            text="Upload & Quiz Batching Mode",
            font=ctk.CTkFont(size=14, weight="bold"),
            anchor="w",
        ).grid(row=0, column=0, padx=12, pady=(10, 6), sticky="ew")

        modes = [
            ("Fill Currently Open Quiz Drawer", "single"),
            ("Create Multiple Quizzes: Split by Topic", "by_topic"),
            ("Create Multiple Quizzes: One Quiz per File", "by_file"),
        ]
        for row_idx, (label, val) in enumerate(modes, start=1):
            ctk.CTkRadioButton(
                mode_card,
                text=label,
                variable=self.mode_var,
                value=val,
                command=self._rebuild_batches_and_preview,
                font=ctk.CTkFont(size=12),
            ).grid(row=row_idx, column=0, padx=14, pady=3, sticky="w")

        # Split every [N] Questions row
        chunk_row = ctk.CTkFrame(mode_card, fg_color="transparent")
        chunk_row.grid(row=4, column=0, padx=14, pady=3, sticky="w")
        ctk.CTkRadioButton(
            chunk_row,
            text="Create Multiple Quizzes: Split every",
            variable=self.mode_var,
            value="by_count",
            command=self._rebuild_batches_and_preview,
            font=ctk.CTkFont(size=12),
        ).pack(side="left")
        chunk_entry = ctk.CTkEntry(chunk_row, textvariable=self.chunk_size_var, width=54, height=26)
        chunk_entry.pack(side="left", padx=6)
        chunk_entry.bind("<FocusOut>", lambda _: self._rebuild_batches_and_preview())
        chunk_entry.bind("<Return>", lambda _: self._rebuild_batches_and_preview())
        ctk.CTkLabel(chunk_row, text="Questions", font=ctk.CTkFont(size=12)).pack(side="left")

        # Optional Quiz Title Prefix & Default Description
        meta_row = ctk.CTkFrame(mode_card, fg_color="transparent")
        meta_row.grid(row=5, column=0, padx=12, pady=(8, 10), sticky="ew")
        meta_row.grid_columnconfigure(1, weight=1)
        meta_row.grid_columnconfigure(3, weight=1)

        ctk.CTkLabel(meta_row, text="Title Prefix:", font=ctk.CTkFont(size=12)).grid(
            row=0, column=0, padx=(0, 6), sticky="w"
        )
        prefix_entry = ctk.CTkEntry(
            meta_row, textvariable=self.prefix_var, placeholder_text="e.g. Grade 10 Ch 1", height=28
        )
        prefix_entry.grid(row=0, column=1, padx=(0, 10), sticky="ew")
        prefix_entry.bind("<FocusOut>", lambda _: self._rebuild_batches_and_preview())

        ctk.CTkLabel(meta_row, text="Description:", font=ctk.CTkFont(size=12)).grid(
            row=0, column=2, padx=(0, 6), sticky="w"
        )
        desc_entry = ctk.CTkEntry(
            meta_row, textvariable=self.desc_var, placeholder_text="Optional description", height=28
        )
        desc_entry.grid(row=0, column=3, sticky="ew")
        desc_entry.bind("<FocusOut>", lambda _: self._rebuild_batches_and_preview())

        # 2. Safety & Recovery Controls Card
        safety_card = ctk.CTkFrame(right, corner_radius=8)
        safety_card.grid(row=1, column=0, padx=12, pady=(0, 8), sticky="ew")
        safety_card.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            safety_card,
            text="Safety & Recovery Controls",
            font=ctk.CTkFont(size=14, weight="bold"),
            anchor="w",
        ).grid(row=0, column=0, columnspan=3, padx=12, pady=(10, 6), sticky="ew")

        ctrl_row = ctk.CTkFrame(safety_card, fg_color="transparent")
        ctrl_row.grid(row=1, column=0, columnspan=3, padx=12, pady=(0, 6), sticky="ew")

        ctk.CTkLabel(ctrl_row, text="Start from Q#:", font=ctk.CTkFont(size=12)).pack(side="left", padx=(0, 6))
        ctk.CTkEntry(ctrl_row, textvariable=self.start_q_var, width=60, height=28).pack(side="left", padx=(0, 16))

        ctk.CTkLabel(ctrl_row, text="Speed:", font=ctk.CTkFont(size=12)).pack(side="left", padx=(0, 6))
        ctk.CTkSegmentedButton(
            ctrl_row,
            values=list(SPEED_PRESETS.keys()),
            variable=self.speed_var,
            command=self._on_speed_change,
        ).pack(side="left", fill="x", expand=True)

        ctk.CTkCheckBox(
            safety_card,
            text="Keep Chrome Login Session (persistent ./chrome_profile)",
            variable=self.keep_session_var,
            font=ctk.CTkFont(size=12),
        ).grid(row=2, column=0, columnspan=3, padx=12, pady=(4, 10), sticky="w")

        # 3. Action Buttons Card
        action_card = ctk.CTkFrame(right, corner_radius=8)
        action_card.grid(row=2, column=0, padx=12, pady=(0, 8), sticky="ew")
        action_card.grid_columnconfigure((0, 1), weight=1)

        self.launch_btn = ctk.CTkButton(
            action_card,
            text="1. Launch HRMS Chrome",
            height=36,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._on_launch_chrome,
        )
        self.launch_btn.grid(row=0, column=0, padx=(10, 5), pady=(10, 6), sticky="ew")

        self.test_one_btn = ctk.CTkButton(
            action_card,
            text="2. Test 1 Question",
            height=36,
            fg_color="#0284C7",
            hover_color="#0369A1",
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._on_test_one_question,
        )
        self.test_one_btn.grid(row=0, column=1, padx=(5, 10), pady=(10, 6), sticky="ew")

        self.start_full_btn = ctk.CTkButton(
            action_card,
            text="3. Start Full Auto-Fill",
            height=40,
            fg_color="#16A34A",
            hover_color="#15803D",
            font=ctk.CTkFont(size=14, weight="bold"),
            command=self._on_start_full,
        )
        self.start_full_btn.grid(row=1, column=0, columnspan=2, padx=10, pady=(0, 6), sticky="ew")

        sub_row = ctk.CTkFrame(action_card, fg_color="transparent")
        sub_row.grid(row=2, column=0, columnspan=2, padx=10, pady=(0, 10), sticky="ew")
        sub_row.grid_columnconfigure((0, 1, 2), weight=1)

        self.pause_btn = ctk.CTkButton(
            sub_row,
            text="Pause",
            height=32,
            fg_color="#D97706",
            hover_color="#B45309",
            state="disabled",
            command=self._on_toggle_pause,
        )
        self.pause_btn.grid(row=0, column=0, padx=(0, 4), sticky="ew")

        self.stop_btn = ctk.CTkButton(
            sub_row,
            text="Stop",
            height=32,
            fg_color="#DC2626",
            hover_color="#B91C1C",
            state="disabled",
            command=self._on_stop,
        )
        self.stop_btn.grid(row=0, column=1, padx=4, sticky="ew")

        self.debug_btn = ctk.CTkButton(
            sub_row,
            text="Debug: Capture Drawer HTML",
            height=32,
            fg_color="gray40",
            hover_color="gray30",
            command=self._on_capture_html,
        )
        self.debug_btn.grid(row=0, column=2, padx=(4, 0), sticky="ew")

        # 4. Live Progress & Activity Log Card
        monitor_card = ctk.CTkFrame(right, corner_radius=8)
        monitor_card.grid(row=3, column=0, padx=12, pady=(0, 12), sticky="nsew")
        monitor_card.grid_columnconfigure(0, weight=1)
        monitor_card.grid_rowconfigure(2, weight=1)

        self.progress_label = ctk.CTkLabel(
            monitor_card,
            text="Idle — Ready to parse and launch Chrome.",
            font=ctk.CTkFont(size=12, weight="bold"),
            anchor="w",
        )
        self.progress_label.grid(row=0, column=0, padx=12, pady=(10, 4), sticky="ew")

        self.progress_bar = ctk.CTkProgressBar(monitor_card)
        self.progress_bar.grid(row=1, column=0, padx=12, pady=(0, 8), sticky="ew")
        self.progress_bar.set(0.0)

        self.log_box = ctk.CTkTextbox(monitor_card, wrap="word", font=ctk.CTkFont(family="Consolas", size=12))
        self.log_box.grid(row=2, column=0, padx=12, pady=(0, 10), sticky="nsew")
        for level, color in LOG_COLORS.items():
            self.log_box.tag_config(level, foreground=color)
        self.log_box.configure(state="disabled")

    # ------------------------------------------------------------------
    # Startup, File Handling & Parsing
    # ------------------------------------------------------------------
    def _auto_detect_chapter1(self) -> None:
        candidate = self.workspace_dir / "Chapter-1.txt"
        if candidate.is_file():
            self.loaded_files = [candidate]
            self._refresh_files_listbox()
            self._log("INFO", f"Auto-detected '{candidate.name}' in workspace.")
            self._parse_and_validate()

    def _browse_files(self) -> None:
        paths = filedialog.askopenfilenames(
            title="Select MCQ .txt Files",
            initialdir=str(self.workspace_dir),
            filetypes=[("Text Files", "*.txt"), ("All Files", "*.*")],
        )
        if not paths:
            return
        for p in paths:
            path_obj = Path(p)
            if path_obj not in self.loaded_files:
                self.loaded_files.append(path_obj)
        self._refresh_files_listbox()
        self._log("INFO", f"Loaded {len(self.loaded_files)} file(s).")

    def _clear_files(self) -> None:
        self.loaded_files.clear()
        self._refresh_files_listbox()
        self._log("INFO", "Cleared loaded file list.")

    def _refresh_files_listbox(self) -> None:
        self.files_listbox.configure(state="normal")
        self.files_listbox.delete("1.0", "end")
        for idx, fp in enumerate(self.loaded_files, start=1):
            self.files_listbox.insert("end", f"{idx}. {fp.name}   ({fp.parent})\n")
        self.files_listbox.configure(state="disabled")
        count = len(self.loaded_files)
        self.files_count_lbl.configure(
            text=f"{count} file{'s' if count != 1 else ''} loaded" if count else "No files loaded"
        )

    def _get_chunk_size(self) -> int:
        try:
            val = int(self.chunk_size_var.get().strip())
            return max(1, val)
        except ValueError:
            return 10

    def _get_start_index(self) -> int:
        try:
            q_num = int(self.start_q_var.get().strip())
            return max(0, q_num - 1)
        except ValueError:
            return 0

    def _parse_and_validate(self) -> None:
        active_tab = self.source_tabs.get()
        if active_tab == "Files":
            if not self.loaded_files:
                messagebox.showwarning("No Files", "Please browse and select at least one .txt file.")
                return
            questions, errors = parse_files(self.loaded_files)
            self._log("INFO", f"Parsed {len(self.loaded_files)} file(s): {len(questions)} valid, {len(errors)} error(s).")
        else:
            raw_text = self.paste_textbox.get("1.0", "end").strip()
            if not raw_text:
                messagebox.showwarning("Empty Text", "Please paste MCQ text into the textbox first.")
                return
            questions, errors = parse_text(raw_text, source_name="Pasted Text")
            self._log("INFO", f"Parsed pasted text: {len(questions)} valid, {len(errors)} error(s).")

        self.parsed_questions = questions
        self.parse_errors = errors
        self._rebuild_batches_and_preview()

        if errors:
            self._log("WARN", f"Parser reported {len(errors)} error(s). Click the red status badge to inspect.")

    def _rebuild_batches_and_preview(self) -> None:
        default_name = (
            self.loaded_files[0].stem
            if self.source_tabs.get() == "Files" and len(self.loaded_files) == 1
            else "Quiz"
        )
        self.parsed_batches = build_quiz_batches(
            self.parsed_questions,
            mode=self.mode_var.get(),
            chunk_size=self._get_chunk_size(),
            default_name=default_name,
            title_prefix=self.prefix_var.get(),
            default_description=self.desc_var.get(),
        )
        self._update_status_pill()
        self._render_preview()

    def _update_status_pill(self) -> None:
        q_count = len(self.parsed_questions)
        topics = list(dict.fromkeys(q["topic"] for q in self.parsed_questions))
        err_count = len(self.parse_errors)
        batch_count = len(self.parsed_batches)

        summary = f"{q_count} Questions | {len(topics)} Topics | {batch_count} Quiz(zes) | {err_count} Errors"
        if err_count > 0:
            self.status_pill.configure(
                text=f"{summary}  (Click for details)",
                fg_color="#DC2626",
                hover_color="#B91C1C",
                text_color="#FFFFFF",
            )
        elif q_count > 0:
            self.status_pill.configure(
                text=summary,
                fg_color="#16A34A",
                hover_color="#15803D",
                text_color="#FFFFFF",
            )
        else:
            self.status_pill.configure(
                text="0 Questions parsed",
                fg_color=("gray75", "gray28"),
                hover_color=("gray70", "gray32"),
                text_color=("gray15", "gray90"),
            )

    def _show_error_details(self) -> None:
        if not self.parse_errors:
            messagebox.showinfo("Validation Status", "No parser validation errors! All parsed questions are valid.")
            return
        ErrorDetailsDialog(self, self.parse_errors)

    def _delete_question(self, question_obj: dict[str, Any]) -> None:
        if question_obj in self.parsed_questions:
            self.parsed_questions.remove(question_obj)
            self._log("WARN", f"Removed Q{question_obj['number']} from queue.")
            self._rebuild_batches_and_preview()

    def _render_preview(self) -> None:
        for child in self.preview_scroll.winfo_children():
            child.destroy()

        if not self.parsed_batches:
            ctk.CTkLabel(
                self.preview_scroll,
                text="No parsed questions to preview yet.\nSelect a .txt file or paste questions, then click 'Parse & Validate'.",
                text_color=("gray40", "gray65"),
                justify="center",
            ).grid(row=0, column=0, padx=16, pady=36)
            return

        row_cursor = 0
        global_idx = 0
        for b_idx, batch in enumerate(self.parsed_batches, start=1):
            # Batch banner
            banner = ctk.CTkFrame(
                self.preview_scroll,
                corner_radius=6,
                fg_color=("#DBEAFE", "#1E3A5F"),
            )
            banner.grid(row=row_cursor, column=0, padx=4, pady=(8 if row_cursor > 0 else 4, 4), sticky="ew")
            banner.grid_columnconfigure(0, weight=1)
            ctk.CTkLabel(
                banner,
                text=f"Quiz {b_idx}: {batch['name']}   ({len(batch['questions'])} questions)",
                font=ctk.CTkFont(size=13, weight="bold"),
                text_color=("#1E3A8A", "#BFDBFE"),
                anchor="w",
            ).grid(row=0, column=0, padx=10, pady=6, sticky="ew")
            row_cursor += 1

            for q in batch["questions"]:
                global_idx += 1
                card = ctk.CTkFrame(
                    self.preview_scroll,
                    corner_radius=6,
                    fg_color=("#F8FAFC", "#1F2937"),
                )
                card.grid(row=row_cursor, column=0, padx=4, pady=4, sticky="ew")
                card.grid_columnconfigure(0, weight=1)

                top_row = ctk.CTkFrame(card, fg_color="transparent")
                top_row.grid(row=0, column=0, padx=10, pady=(8, 4), sticky="ew")
                top_row.grid_columnconfigure(0, weight=1)

                ctk.CTkLabel(
                    top_row,
                    text=f"#{global_idx}  [Q{q['number']}]  {q['question']}",
                    font=ctk.CTkFont(size=12, weight="bold"),
                    wraplength=490,
                    justify="left",
                    anchor="w",
                ).grid(row=0, column=0, sticky="ew")

                ctk.CTkButton(
                    top_row,
                    text="Delete",
                    width=62,
                    height=24,
                    fg_color="#DC2626",
                    hover_color="#B91C1C",
                    font=ctk.CTkFont(size=11),
                    command=lambda obj=q: self._delete_question(obj),
                ).grid(row=0, column=1, padx=(8, 0), sticky="ne")

                labels = q.get("option_labels") or ["A", "B", "C", "D", "E", "F"]
                for opt_idx, opt_text in enumerate(q["options"]):
                    is_correct = opt_idx == q["correct_index"]
                    prefix = "✓ " if is_correct else "   "
                    lbl_char = labels[opt_idx] if opt_idx < len(labels) else str(opt_idx + 1)
                    opt_lbl = ctk.CTkLabel(
                        card,
                        text=f"{prefix}{lbl_char}. {opt_text}",
                        font=ctk.CTkFont(size=12, weight="bold" if is_correct else "normal"),
                        text_color=("#15803D", "#4ADE80") if is_correct else ("gray20", "gray85"),
                        wraplength=540,
                        justify="left",
                        anchor="w",
                    )
                    opt_lbl.grid(
                        row=opt_idx + 1,
                        column=0,
                        padx=14,
                        pady=(1, 6 if opt_idx == len(q["options"]) - 1 else 1),
                        sticky="w",
                    )

                row_cursor += 1

    # ------------------------------------------------------------------
    # Thread-Safe Logging, Progress & Modal Review Gate
    # ------------------------------------------------------------------
    def _threadsafe_log(self, level: str, message: str) -> None:
        self.after(0, lambda: self._log(level, message))

    def _log(self, level: str, message: str) -> None:
        ts = datetime.datetime.now().strftime("%H:%M:%S")
        tag = level if level in LOG_COLORS else "INFO"
        self.log_box.configure(state="normal")
        self.log_box.insert("end", f"[{ts}] [{tag}] ", tag)
        self.log_box.insert("end", f"{message}\n")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def _threadsafe_progress(self, current: int, total: int, status_text: str) -> None:
        self.after(0, lambda: self._update_progress(current, total, status_text))

    def _update_progress(self, current: int, total: int, status_text: str) -> None:
        ratio = (current / total) if total > 0 else 0.0
        self.progress_bar.set(max(0.0, min(1.0, ratio)))
        self.progress_label.configure(text=status_text)

    def _review_gate_from_worker(
        self, quiz_name: str, question_count: int, quiz_index: int, total_quizzes: int
    ) -> bool:
        """Show modal ReviewGateDialog on the main thread and block worker until answered."""
        decision_event = threading.Event()
        decision_result = {"continue": False}

        def _on_decision(should_continue: bool) -> None:
            decision_result["continue"] = should_continue
            decision_event.set()

        self.after(
            0,
            lambda: ReviewGateDialog(
                self,
                quiz_name=quiz_name,
                question_count=question_count,
                quiz_index=quiz_index,
                total_quizzes=total_quizzes,
                on_decision=_on_decision,
            ),
        )
        decision_event.wait()
        return decision_result["continue"]

    # ------------------------------------------------------------------
    # Automation Controls & Background Workers
    # ------------------------------------------------------------------
    def _on_speed_change(self, selected: str) -> None:
        self.automator.action_delay = SPEED_PRESETS.get(selected, 0.4)
        self._log("INFO", f"Action delay set to {selected}.")

    def _set_running_state(self, running: bool) -> None:
        self._is_running = running
        run_state = "disabled" if running else "normal"
        ctrl_state = "normal" if running else "disabled"

        self.test_one_btn.configure(state=run_state)
        self.start_full_btn.configure(state=run_state)
        self.parse_btn.configure(state=run_state)
        self.pause_btn.configure(state=ctrl_state, text="Pause")
        self.stop_btn.configure(state=ctrl_state)

    def _start_worker(self, target: Any, name: str) -> None:
        if self._is_running:
            messagebox.showwarning("Busy", "An automation task is already running.")
            return

        self.automator.action_delay = SPEED_PRESETS.get(self.speed_var.get(), 0.4)
        self.automator.reset_controls()
        self._set_running_state(True)

        def _wrapper() -> None:
            try:
                target()
            except AutomationStopped as exc:
                self._threadsafe_log("WARN", str(exc))
                self._threadsafe_progress(0, 1, "Stopped by user.")
            except Exception as exc:
                self._threadsafe_log("ERROR", f"{exc}")
                self._threadsafe_progress(0, 1, f"Error: {exc}")
            finally:
                self.after(0, lambda: self._set_running_state(False))

        self._worker_thread = threading.Thread(target=_wrapper, name=name, daemon=True)
        self._worker_thread.start()

    def _on_launch_chrome(self) -> None:
        keep_session = self.keep_session_var.get()

        def _launch() -> None:
            try:
                self.automator.launch_browser(use_persistent_profile=keep_session)
            except Exception as exc:
                self._threadsafe_log("ERROR", f"Failed to launch Chrome: {exc}")

        threading.Thread(target=_launch, name="LaunchChrome", daemon=True).start()

    def _on_test_one_question(self) -> None:
        if not self.parsed_questions:
            messagebox.showwarning("No Questions", "Parse at least 1 valid question before testing.")
            return
        start_idx = self._get_start_index()
        if start_idx >= len(self.parsed_questions):
            messagebox.showwarning(
                "Invalid Start Q#",
                f"Start from Q# ({start_idx + 1}) exceeds total parsed questions ({len(self.parsed_questions)}).",
            )
            return

        q = self.parsed_questions[start_idx]

        def _run() -> None:
            self._threadsafe_progress(0, 1, f"Testing single question Q{q['number']}...")
            self._threadsafe_log("INFO", f"Testing single question #{start_idx + 1} (Q{q['number']}) in open drawer...")
            self.automator.fill_single_question_in_open_drawer(q)
            self._threadsafe_progress(1, 1, f"Test complete — Q{q['number']} filled!")
            self._threadsafe_log(
                "SUCCESS",
                f"Test Q{q['number']} filled! Inspect Chrome to verify question, options, and radio selection.",
            )

        self._start_worker(_run, "TestOneQuestion")

    def _on_start_full(self) -> None:
        if not self.parsed_questions:
            messagebox.showwarning("No Questions", "Please parse valid questions before starting auto-fill.")
            return

        self._rebuild_batches_and_preview()
        mode = self.mode_var.get()
        start_idx = self._get_start_index()

        if mode == "single":
            if start_idx >= len(self.parsed_questions):
                messagebox.showwarning(
                    "Invalid Start Q#",
                    f"Start from Q# ({start_idx + 1}) exceeds total parsed questions ({len(self.parsed_questions)}).",
                )
                return
            questions_copy = list(self.parsed_questions)

            def _run_single() -> None:
                self.automator.fill_open_drawer_batch(
                    questions_copy,
                    start_index=start_idx,
                    quiz_label="Open Drawer Quiz",
                )

            self._start_worker(_run_single, "FillSingleDrawer")
        else:
            batches_copy = [dict(b, questions=list(b["questions"])) for b in self.parsed_batches]

            def _run_multi() -> None:
                self.automator.run_multi_quiz_batches(
                    batches_copy,
                    review_gate_callback=self._review_gate_from_worker,
                    start_question_offset=start_idx,
                )

            self._start_worker(_run_multi, "FillMultiQuiz")

    def _on_toggle_pause(self) -> None:
        if not self._is_running:
            return
        if self.automator.is_paused:
            self.automator.resume()
            self.pause_btn.configure(text="Pause")
            self._log("INFO", "Resumed automation.")
        else:
            self.automator.pause()
            self.pause_btn.configure(text="Resume")
            self._log("WARN", "Paused automation. Click 'Resume' to continue.")

    def _on_stop(self) -> None:
        if not self._is_running:
            return
        self.automator.request_stop()
        self._log("WARN", "Stop requested — halting after current action...")

    def _on_capture_html(self) -> None:
        def _capture() -> None:
            try:
                self.automator.capture_drawer_html("debug_drawer.html")
            except Exception as exc:
                self._threadsafe_log("ERROR", f"Failed to capture drawer HTML: {exc}")

        threading.Thread(target=_capture, name="CaptureDrawerHTML", daemon=True).start()

    def _on_close(self) -> None:
        self.automator.request_stop()
        self.destroy()


def main() -> None:
    app = HRMSQuizApp()
    app.mainloop()


if __name__ == "__main__":
    main()
