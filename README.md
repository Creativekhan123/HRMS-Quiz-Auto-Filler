# HRMS Quiz Auto-Filler (Desktop GUI + Selenium)

Production-ready Python + Selenium + `customtkinter` desktop application to parse bulk MCQ question banks (`.txt` files or pasted text) and auto-fill them into the HRMS **Add Content -> Quiz** slide-over drawer at `https://orchids.letseduvate.com/recruitment/course/course-master`.

## Project Structure

- `requirements.txt` — Python dependencies (`selenium`, `webdriver-manager`, `customtkinter`)
- `parser.py` — Resilient MCQ parser (files & pasted text), validator with line/question diagnostics, and quiz batching (`single`, `by_topic`, `by_count`, `by_file`)
- `automator.py` — Thread-safe Selenium automation engine tailored for React / Ant Design drawers (empty-state `Add Quiz` handling, append/prepend card detection, React native value setter fallback, sticky-footer-safe scrolling, persistent Chrome profile, and HTML capture)
- `app.py` — Modern dark/light-aware `customtkinter` desktop GUI
- `README.md` — Setup, usage, and troubleshooting guide

## Setup

A local Python 3.12 virtual environment (`.venv`) with `tkinter` and all dependencies is already configured in this workspace. To set it up on another machine:

```bash
pip install -r requirements.txt
```

## Launching the Desktop App

Run with the workspace virtual environment (recommended on this machine because PlatformIO's default `python` does not bundle `tkinter`):

```powershell
.\.venv\Scripts\python.exe app.py
```

Or on any standard Python installation that includes `tkinter`:

```bash
python app.py
```

## Quick CLI Parser Check

```powershell
.\.venv\Scripts\python.exe parser.py Chapter-1.txt
```

## Supported Question Format

- **Headers:** `Topic A: ...`, `Section 1: ...`, and `Reference: ...` (including merged lines such as `Reference: Page 3 · ...modesQ1. ...`)
- **Question numbers:** `Q1.`, `Q1)`, `1.`, `1)`
- **Options:** 2 to 6 options in formats `A.`, `A)`, `(A)`, `a.`, `a)`, `(a)` (preserves Unicode symbols such as `→`, `×`, `–`, `°`)
- **Answer keys:** `Correct answer: B`, `Answer: B`, `Ans: B`, `Correct Option: B` (case-insensitive)

## Workflow

1. **Load & Parse:** `Chapter-1.txt` is auto-detected on startup, or browse multiple `.txt` files / paste raw text and click **Parse & Validate**. Review the live preview and optionally delete individual questions.
2. **Choose Mode:**
   - **Fill Currently Open Quiz Drawer** — fills all questions into the drawer you opened manually.
   - **Split by Topic / Split every N Questions / One Quiz per File** — clicks `+ Add Content`, fills Content Name, Description, selects `Content Type -> Quiz`, fills all questions in the batch, and pauses at a **modal review dialog** so you can inspect and click **Create** manually before continuing.
3. **Launch & Verify:**
   - Click **1. Launch HRMS Chrome** (with **Keep Chrome Login Session** enabled, your HRMS login persists in `./chrome_profile`).
   - Open your target **Course Master -> Section -> + Add Content -> Quiz** (or stay on the **Section Content** page for multi-quiz modes).
   - Click **2. Test 1 Question** first to confirm question, options, and radio selection fill cleanly.
   - Click **3. Start Full Auto-Fill** (use **Pause/Resume**, **Stop**, or **Start from Q#** anytime).
4. **Safety Guarantee:** The tool **never** clicks the **Create** button automatically.

## Building a Standalone Windows `.exe`

To package the desktop app as a single standalone `.exe` (no Python or `pip` required on target Windows PCs — only Google Chrome):

```powershell
.\.venv\Scripts\pip.exe install pyinstaller
.\.venv\Scripts\pyinstaller.exe --noconfirm --clean --onefile --windowed --name "HRMS-Quiz-Auto-Filler" --collect-all customtkinter --collect-all darkdetect --collect-data selenium --collect-binaries selenium --collect-data certifi --hidden-import webdriver_manager.chrome app.py
```

The standalone executable is created at `dist\HRMS-Quiz-Auto-Filler.exe`. You can copy and share that single `.exe` file directly. When run, it stores `chrome_profile/` and `debug_drawer.html` in the same folder as the `.exe`.

## Troubleshooting

- **`ModuleNotFoundError: No module named 'tkinter'`:** Run using `.\.venv\Scripts\python.exe app.py` instead of PlatformIO's embedded `python`.
- **Chrome profile locked:** If another Chrome window is already using `./chrome_profile`, the engine logs a warning and automatically retries with a fresh temporary profile (or uncheck **Keep Chrome Login Session**).
- **HRMS UI changed / selector not matching:** Open the Quiz drawer in Chrome and click **Debug: Capture Drawer HTML** to save `debug_drawer.html` in the workspace for inspection.
