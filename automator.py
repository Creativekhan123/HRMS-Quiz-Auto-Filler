"""Thread-safe React / Ant Design Selenium automation engine for HRMS quizzes."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, Callable

from selenium import webdriver
from selenium.common.exceptions import (
    ElementClickInterceptedException,
    NoSuchWindowException,
    SessionNotCreatedException,
    StaleElementReferenceException,
    TimeoutException,
    WebDriverException,
)
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.remote.webelement import WebElement
from selenium.webdriver.support.ui import WebDriverWait
from webdriver_manager.chrome import ChromeDriverManager

HRMS_COURSE_MASTER_URL = "https://orchids.letseduvate.com/recruitment/course/course-master"

# XPath selectors (case-insensitive via translate)
QUESTION_INPUT_XPATH = (
    ".//input[contains(translate(@placeholder,'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'),'question')]"
    " | "
    ".//textarea[contains(translate(@placeholder,'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'),'question')]"
)

OPTION_INPUT_XPATH = (
    ".//input[contains(translate(@placeholder,'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'),'option')]"
    " | "
    ".//textarea[contains(translate(@placeholder,'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'),'option')]"
)

ADD_QUIZ_BTN_XPATH = (
    ".//button[contains(translate(normalize-space(.),'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'),'add quiz')]"
    " | "
    ".//*[@role='button' and contains(translate(normalize-space(.),'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'),'add quiz')]"
)

ADD_OPTION_BTN_XPATH = (
    ".//button[contains(translate(normalize-space(.),'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'),'add option')]"
    " | "
    ".//*[@role='button' and contains(translate(normalize-space(.),'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'),'add option')]"
)

ADD_CONTENT_BTN_XPATH = (
    "//button[contains(translate(normalize-space(.),'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'),'add content')]"
    " | "
    "//*[@role='button' and contains(translate(normalize-space(.),'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'),'add content')]"
)


class AutomationStopped(Exception):
    """Raised cleanly when the user requests to stop the active automation run."""


LogCallback = Callable[[str, str], None]
ProgressCallback = Callable[[int, int, str], None]
ReviewGateCallback = Callable[[str, int, int, int], bool]


class HRMSQuizAutomator:
    """Thread-safe Selenium controller tailored for Ant Design / React HRMS quiz drawers."""

    def __init__(
        self,
        workspace_dir: str | Path | None = None,
        log_callback: LogCallback | None = None,
        progress_callback: ProgressCallback | None = None,
    ) -> None:
        self.workspace_dir = Path(workspace_dir) if workspace_dir else Path.cwd()
        self.profile_dir = self.workspace_dir / "chrome_profile"
        self.log_callback = log_callback
        self.progress_callback = progress_callback

        self.driver: webdriver.Chrome | None = None
        self.action_delay: float = 0.4

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._pause_event = threading.Event()  # set => paused

    # ------------------------------------------------------------------
    # Logging, progress & thread control
    # ------------------------------------------------------------------
    def log(self, level: str, message: str) -> None:
        if self.log_callback:
            self.log_callback(level, message)
        else:
            print(f"[{level}] {message}")

    def report_progress(self, current: int, total: int, status_text: str) -> None:
        if self.progress_callback:
            self.progress_callback(current, total, status_text)

    def reset_controls(self) -> None:
        self._stop_event.clear()
        self._pause_event.clear()

    def request_stop(self) -> None:
        self._stop_event.set()
        self._pause_event.clear()

    def pause(self) -> None:
        self._pause_event.set()

    def resume(self) -> None:
        self._pause_event.clear()

    @property
    def is_paused(self) -> bool:
        return self._pause_event.is_set()

    @property
    def is_stopped(self) -> bool:
        return self._stop_event.is_set()

    def _check_control(self) -> None:
        """Pause or abort cleanly between every Selenium action."""
        if self._stop_event.is_set():
            raise AutomationStopped("Automation stopped by user.")
        while self._pause_event.is_set():
            if self._stop_event.is_set():
                raise AutomationStopped("Automation stopped by user.")
            time.sleep(0.1)

    def _sleep(self, seconds: float | None = None) -> None:
        delay = self.action_delay if seconds is None else seconds
        end = time.monotonic() + max(0.0, delay)
        while time.monotonic() < end:
            self._check_control()
            time.sleep(min(0.05, max(0.0, end - time.monotonic())))

    # ------------------------------------------------------------------
    # Browser lifecycle
    # ------------------------------------------------------------------
    def is_browser_alive(self) -> bool:
        if self.driver is None:
            return False
        try:
            _ = self.driver.window_handles
            return True
        except WebDriverException:
            self.driver = None
            return False

    def _build_chrome_options(self, use_persistent_profile: bool) -> Options:
        options = Options()
        options.add_argument("--start-maximized")
        options.add_argument("--disable-notifications")
        if use_persistent_profile:
            self.profile_dir.mkdir(parents=True, exist_ok=True)
            options.add_argument(f"--user-data-dir={self.profile_dir.resolve()}")
        return options

    def _create_chrome_driver(self, options: Options) -> webdriver.Chrome:
        try:
            service = Service(ChromeDriverManager().install())
            return webdriver.Chrome(service=service, options=options)
        except Exception as exc:
            self.log("WARN", f"webdriver-manager unavailable ({exc}); falling back to Selenium Manager.")
            return webdriver.Chrome(options=options)

    def launch_browser(self, use_persistent_profile: bool = True) -> None:
        """Launch Chrome to HRMS Course Master (reusing session if alive)."""
        with self._lock:
            if self.is_browser_alive():
                self.log("INFO", "Chrome is already running. Navigating to HRMS Course Master...")
                assert self.driver is not None
                self.driver.get(HRMS_COURSE_MASTER_URL)
                return

            self.log("INFO", "Launching Chrome browser...")
            options = self._build_chrome_options(use_persistent_profile)
            try:
                self.driver = self._create_chrome_driver(options)
            except (SessionNotCreatedException, WebDriverException) as exc:
                if use_persistent_profile:
                    self.log(
                        "WARN",
                        f"Persistent profile '{self.profile_dir.name}' is locked by another Chrome instance "
                        f"({exc.__class__.__name__}). Retrying with a temporary profile...",
                    )
                    fallback_options = self._build_chrome_options(use_persistent_profile=False)
                    self.driver = self._create_chrome_driver(fallback_options)
                else:
                    raise

            self.driver.get(HRMS_COURSE_MASTER_URL)
            self.log("SUCCESS", f"Chrome opened at {HRMS_COURSE_MASTER_URL}")

    def close_browser(self) -> None:
        with self._lock:
            if self.driver is not None:
                try:
                    self.driver.quit()
                except WebDriverException:
                    pass
                self.driver = None
                self.log("INFO", "Chrome browser closed.")

    def _require_driver(self) -> webdriver.Chrome:
        if not self.is_browser_alive() or self.driver is None:
            raise RuntimeError("Chrome is not open. Click '1. Launch HRMS Chrome' first.")
        return self.driver

    # ------------------------------------------------------------------
    # React / Ant Design safe DOM helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _visible(elements: list[WebElement]) -> list[WebElement]:
        out: list[WebElement] = []
        for el in elements:
            try:
                if el.is_displayed():
                    out.append(el)
            except StaleElementReferenceException:
                continue
        return out

    def scroll_into_view(self, element: WebElement) -> None:
        driver = self._require_driver()
        driver.execute_script(
            "arguments[0].scrollIntoView({block: 'center', inline: 'nearest'});",
            element,
        )

    def safe_click(self, element: WebElement) -> None:
        """Scroll target to center so sticky headers/footers don't intercept, with JS click fallback."""
        self._check_control()
        driver = self._require_driver()
        self.scroll_into_view(element)
        time.sleep(0.05)
        try:
            element.click()
        except (ElementClickInterceptedException, WebDriverException):
            driver.execute_script("arguments[0].click();", element)

    def _inject_react_value(self, element: WebElement, text: str) -> None:
        driver = self._require_driver()
        driver.execute_script(
            """
            const el = arguments[0];
            const val = arguments[1];
            const proto = el.tagName === 'TEXTAREA'
                ? window.HTMLTextAreaElement.prototype
                : window.HTMLInputElement.prototype;
            const descriptor = Object.getOwnPropertyDescriptor(proto, 'value');
            if (descriptor && descriptor.set) {
                descriptor.set.call(el, val);
            } else {
                el.value = val;
            }
            el.dispatchEvent(new Event('input', { bubbles: true }));
            el.dispatchEvent(new Event('change', { bubbles: true }));
            """,
            element,
            text,
        )

    def safe_fill_input(self, element: WebElement, text: str) -> None:
        """Clear and type into a React input/textarea, falling back to native setter for special chars."""
        self._check_control()
        driver = self._require_driver()
        self.scroll_into_view(element)
        try:
            element.click()
        except WebDriverException:
            driver.execute_script("arguments[0].focus();", element)

        try:
            element.send_keys(Keys.CONTROL, "a")
            element.send_keys(Keys.BACKSPACE)
            if element.get_attribute("value"):
                element.clear()
            element.send_keys(text)
            if (element.get_attribute("value") or "") != text:
                self._inject_react_value(element, text)
        except WebDriverException:
            self._inject_react_value(element, text)

    # ------------------------------------------------------------------
    # Drawer & Quiz card selectors
    # ------------------------------------------------------------------
    def find_open_drawer(self, timeout: float = 10.0) -> WebElement:
        """Locate the currently open Ant Design drawer or Quiz dialog container."""
        driver = self._require_driver()

        def _locate(_: webdriver.Chrome) -> WebElement | None:
            # 1. Ant Design open drawer
            ant_drawers = self._visible(
                driver.find_elements(By.CSS_SELECTOR, ".ant-drawer-open .ant-drawer-content")
            )
            if ant_drawers:
                return ant_drawers[-1]

            # 2. Generic dialog / drawer role
            dialogs = self._visible(
                driver.find_elements(
                    By.CSS_SELECTOR,
                    "[role='dialog'], .ant-drawer-content, .MuiDrawer-paper",
                )
            )
            for dlg in reversed(dialogs):
                try:
                    txt = (dlg.text or "").lower()
                    if "quiz" in txt or "add content" in txt or "add quiz" in txt:
                        return dlg
                except StaleElementReferenceException:
                    continue
            if dialogs:
                return dialogs[-1]

            # 3. Ancestor containing 'Quiz Questions' or 'Add Quiz'
            btns = self._visible(driver.find_elements(By.XPATH, ADD_QUIZ_BTN_XPATH))
            if btns:
                ancestor = driver.execute_script(
                    """
                    let el = arguments[0].parentElement;
                    while (el && el !== document.body) {
                        const cls = (el.className || '').toString().toLowerCase();
                        const txt = (el.innerText || '').toLowerCase();
                        if (cls.includes('drawer') || cls.includes('modal') || txt.includes('quiz questions')) {
                            return el;
                        }
                        el = el.parentElement;
                    }
                    return document.body;
                    """,
                    btns[-1],
                )
                return ancestor
            return None

        try:
            drawer = WebDriverWait(driver, timeout).until(_locate)
            assert drawer is not None
            return drawer
        except TimeoutException as exc:
            raise RuntimeError(
                "Could not locate an open 'Add Content -> Quiz' drawer in Chrome. "
                "Make sure the Quiz drawer is open before starting."
            ) from exc

    def capture_drawer_html(self, output_filename: str = "debug_drawer.html") -> Path:
        """Capture the open drawer's outerHTML to disk for selector diagnostics."""
        driver = self._require_driver()
        target_path = self.workspace_dir / output_filename

        try:
            drawer = self.find_open_drawer(timeout=3.0)
            html = drawer.get_attribute("outerHTML") or ""
            source_desc = "open drawer"
        except RuntimeError:
            html = driver.execute_script("return document.documentElement.outerHTML;") or ""
            source_desc = "full page (no open drawer detected)"

        target_path.write_text(html, encoding="utf-8")
        self.log("SUCCESS", f"Captured {source_desc} HTML ({len(html):,} chars) -> {target_path}")
        return target_path

    def _get_question_inputs(self, drawer: WebElement) -> list[WebElement]:
        return self._visible(drawer.find_elements(By.XPATH, QUESTION_INPUT_XPATH))

    def _find_add_quiz_button(self, drawer: WebElement) -> WebElement:
        buttons = self._visible(drawer.find_elements(By.XPATH, ADD_QUIZ_BTN_XPATH))
        if not buttons:
            driver = self._require_driver()
            buttons = self._visible(driver.find_elements(By.XPATH, ADD_QUIZ_BTN_XPATH))
        if not buttons:
            raise RuntimeError("Could not find the '+ Add Quiz' button inside the open drawer.")
        return buttons[-1]

    def _find_enclosing_quiz_card(self, q_input: WebElement) -> WebElement:
        """Find the smallest container holding this single question input + its options/radios."""
        driver = self._require_driver()
        card = driver.execute_script(
            """
            const q = arguments[0];
            const isQuestionInput = (el) =>
                (el.getAttribute('placeholder') || '').toLowerCase().includes('question');
            const isOptionInput = (el) =>
                (el.getAttribute('placeholder') || '').toLowerCase().includes('option');
            const isTextInput = (el) => {
                if (el.tagName === 'TEXTAREA') return true;
                if (el.tagName !== 'INPUT') return false;
                const t = (el.getAttribute('type') || 'text').toLowerCase();
                return !['radio', 'checkbox', 'hidden', 'file', 'button', 'submit'].includes(t);
            };
            const hasButtonText = (el, phrase) => {
                const btns = el.querySelectorAll('button, [role="button"]');
                for (const b of btns) {
                    const txt = (b.innerText || b.textContent || '').replace(/\\s+/g, ' ').trim().toLowerCase();
                    if (txt.includes(phrase)) return true;
                }
                return false;
            };

            let fallback = null;
            let el = q.parentElement;
            while (el && el !== document.body) {
                const fields = Array.from(el.querySelectorAll('input, textarea'));
                const qCount = fields.filter(isQuestionInput).length;
                if (qCount > 1) break;
                if (hasButtonText(el, 'add quiz')) break;
                // Stop before the whole drawer footer containing Cancel/Create
                if (el.classList && (el.classList.contains('ant-drawer-content') || el.classList.contains('ant-drawer-body'))) {
                    break;
                }

                const hasOptionField = fields.some((f) => f !== q && (isOptionInput(f) || isTextInput(f)));
                const hasRadio = el.querySelectorAll('input[type="radio"], .ant-radio-wrapper, [role="radio"]').length > 0;
                const hasAddOption = hasButtonText(el, 'add option');

                if (qCount === 1 && (hasOptionField || hasRadio || hasAddOption)) {
                    if (!fallback) fallback = el;
                    if (hasAddOption) return el;
                }
                el = el.parentElement;
            }
            return fallback;
            """,
            q_input,
        )
        if card is None:
            raise RuntimeError("Could not locate the enclosing quiz card container for the new question.")
        return card

    def _get_option_inputs(self, card: WebElement, q_input: WebElement) -> list[WebElement]:
        option_matches = [
            el for el in self._visible(card.find_elements(By.XPATH, OPTION_INPUT_XPATH)) if el != q_input
        ]
        if option_matches:
            return option_matches

        fallback: list[WebElement] = []
        for el in self._visible(card.find_elements(By.CSS_SELECTOR, "input, textarea")):
            if el == q_input:
                continue
            tag = el.tag_name.lower()
            input_type = (el.get_attribute("type") or "text").lower()
            if tag == "textarea" or input_type not in {"radio", "checkbox", "hidden", "file", "button", "submit"}:
                fallback.append(el)
        return fallback

    def _find_add_option_button(self, card: WebElement) -> WebElement | None:
        btns = self._visible(card.find_elements(By.XPATH, ADD_OPTION_BTN_XPATH))
        return btns[0] if btns else None

    def _select_radio_option(self, card: WebElement, correct_index: int) -> None:
        """Select the radio corresponding to correct_index and verify checked state."""
        driver = self._require_driver()

        wrappers = card.find_elements(By.CSS_SELECTOR, ".ant-radio-wrapper")
        radios = card.find_elements(By.CSS_SELECTOR, "input[type='radio']")
        role_radios = card.find_elements(By.CSS_SELECTOR, "[role='radio']") if not radios else []

        total_controls = max(len(wrappers), len(radios), len(role_radios))
        if correct_index >= total_controls:
            raise RuntimeError(
                f"Cannot select option index {correct_index}: only {total_controls} radio controls found in card."
            )

        wrapper = wrappers[correct_index] if correct_index < len(wrappers) else None
        radio = radios[correct_index] if correct_index < len(radios) else (
            role_radios[correct_index] if correct_index < len(role_radios) else None
        )

        def _is_checked() -> bool:
            try:
                if wrapper is not None:
                    w_cls = (wrapper.get_attribute("class") or "").lower()
                    if "ant-radio-wrapper-checked" in w_cls:
                        return True
                    inner_checked = wrapper.find_elements(By.CSS_SELECTOR, ".ant-radio-checked")
                    if inner_checked:
                        return True
                if radio is not None:
                    if radio.get_attribute("aria-checked") == "true":
                        return True
                    if radio.is_selected():
                        return True
            except StaleElementReferenceException:
                return False
            return False

        # Prefer clicking the visible Ant Design wrapper/label first
        if wrapper is not None:
            self.safe_click(wrapper)
            time.sleep(0.08)
            if _is_checked():
                return

        if radio is not None:
            label = driver.execute_script("return arguments[0].closest('label');", radio)
            if label is not None and label != wrapper:
                self.safe_click(label)
                time.sleep(0.08)
                if _is_checked():
                    return

            self.scroll_into_view(wrapper or label or radio)
            try:
                radio.click()
            except WebDriverException:
                driver.execute_script("arguments[0].click();", radio)
            time.sleep(0.08)
            if _is_checked():
                return

            # Final JS click fallback on input & wrapper
            driver.execute_script("arguments[0].click();", radio)
            time.sleep(0.08)
            if _is_checked():
                return

        raise RuntimeError(f"Failed to verify checked state on radio index {correct_index}.")

    # ------------------------------------------------------------------
    # Single-question & single-quiz filling flow (empty-state aware)
    # ------------------------------------------------------------------
    def fill_single_question_in_open_drawer(self, question_data: dict[str, Any]) -> None:
        """Click 'Add Quiz', isolate the newly created card (append or prepend), and fill it."""
        self._check_control()
        driver = self._require_driver()
        drawer = self.find_open_drawer(timeout=10.0)

        before_inputs = self._get_question_inputs(drawer)
        before_count = len(before_inputs)
        before_ids = {el.id for el in before_inputs}

        add_quiz_btn = self._find_add_quiz_button(drawer)
        self.safe_click(add_quiz_btn)

        # Wait until question input count increases to before_count + 1
        def _wait_new_question(_: webdriver.Chrome) -> WebElement | None:
            self._check_control()
            try:
                active_drawer = self.find_open_drawer(timeout=2.0)
                after_inputs = self._get_question_inputs(active_drawer)
            except (StaleElementReferenceException, RuntimeError):
                return None

            if len(after_inputs) < before_count + 1:
                return None

            # Identify exact newly added element (works for both append and prepend!)
            newly_added = [el for el in after_inputs if el.id not in before_ids]
            if newly_added:
                return newly_added[-1]
            return after_inputs[-1]

        try:
            new_q_input = WebDriverWait(driver, 10.0).until(_wait_new_question)
        except TimeoutException as exc:
            raise RuntimeError(
                f"Timed out waiting for a new quiz card after clicking 'Add Quiz' "
                f"(expected {before_count + 1} question inputs)."
            ) from exc

        assert new_q_input is not None
        self._sleep(min(0.2, self.action_delay))

        # Locate the enclosing card for the newly added question input
        card = self._find_enclosing_quiz_card(new_q_input)

        # Fill the question stem
        self.safe_fill_input(new_q_input, question_data["question"])
        self._sleep()

        # Ensure enough option inputs exist (supports 2..6 options)
        target_options: list[str] = question_data["options"]
        needed_options = len(target_options)
        attempts = 0
        while True:
            self._check_control()
            opt_inputs = self._get_option_inputs(card, new_q_input)
            if len(opt_inputs) >= needed_options:
                break
            if attempts >= 8:
                raise RuntimeError(
                    f"Q{question_data['number']}: expected {needed_options} option inputs, "
                    f"still at {len(opt_inputs)}."
                )

            add_opt_btn = self._find_add_option_button(card)
            if add_opt_btn is None:
                raise RuntimeError(
                    f"Q{question_data['number']}: found {len(opt_inputs)} option inputs "
                    f"(need {needed_options}), and '+ Add Option' button was not found in card."
                )

            prev_opt_count = len(opt_inputs)
            self.safe_click(add_opt_btn)

            def _option_added(_: webdriver.Chrome) -> bool:
                self._check_control()
                try:
                    return len(self._get_option_inputs(card, new_q_input)) > prev_opt_count
                except StaleElementReferenceException:
                    return False

            WebDriverWait(driver, 6.0).until(_option_added)
            attempts += 1
            self._sleep(min(0.25, self.action_delay))

        # Fill Options 1..N
        opt_inputs = self._get_option_inputs(card, new_q_input)
        for idx, opt_text in enumerate(target_options):
            self.safe_fill_input(opt_inputs[idx], opt_text)
            self._sleep(min(0.2, self.action_delay))

        # Select the correct answer radio
        self._select_radio_option(card, question_data["correct_index"])
        self._sleep()

    def fill_open_drawer_batch(
        self,
        questions: list[dict[str, Any]],
        start_index: int = 0,
        quiz_label: str = "Open Quiz",
    ) -> int:
        """Fill questions[start_index:] into the currently open Quiz drawer. Never clicks Create."""
        if not questions:
            self.log("WARN", "No questions to fill.")
            return 0

        subset = questions[start_index:]
        total = len(subset)
        filled = 0

        for idx, q in enumerate(subset, start=1):
            self._check_control()
            status = f"{quiz_label} — Filling Question {idx} / {total} (Q{q['number']})..."
            self.report_progress(idx - 1, total, status)
            self.log("INFO", status)

            self.fill_single_question_in_open_drawer(q)
            filled += 1
            self.report_progress(idx, total, f"{quiz_label} — Filled {idx} / {total} (Q{q['number']})")

        self.log(
            "SUCCESS",
            f"Completed {quiz_label}: filled {filled}/{total} questions. "
            "Review in Chrome and click 'Create' manually (never auto-submitted).",
        )
        return filled

    # ------------------------------------------------------------------
    # Multi-Quiz Creation Flow (Section Content -> + Add Content -> Quiz)
    # ------------------------------------------------------------------
    def _find_form_field_by_label(self, drawer: WebElement, label_keyword: str) -> WebElement:
        """Locate an input/textarea in an Ant Design form item matching label_keyword."""
        driver = self._require_driver()
        field = driver.execute_script(
            """
            const drawer = arguments[0];
            const keyword = arguments[1].toLowerCase();

            // Strategy 1: Ant Design .ant-form-item matching label text
            const items = drawer.querySelectorAll('.ant-form-item');
            for (const item of items) {
                const lbl = item.querySelector('label');
                const txt = (lbl ? (lbl.innerText || lbl.textContent) : '').toLowerCase();
                if (txt.includes(keyword)) {
                    const input = item.querySelector('input:not([type="hidden"]):not([type="radio"]):not([type="search"]), textarea');
                    if (input) return input;
                }
            }

            // Strategy 2: label[for]
            const labels = drawer.querySelectorAll('label');
            for (const lbl of labels) {
                if ((lbl.innerText || lbl.textContent || '').toLowerCase().includes(keyword)) {
                    const forId = lbl.getAttribute('for');
                    if (forId) {
                        const target = document.getElementById(forId);
                        if (target) return target;
                    }
                }
            }

            // Strategy 3: placeholder match
            const inputs = drawer.querySelectorAll('input, textarea');
            for (const inp of inputs) {
                const ph = (inp.getAttribute('placeholder') || '').toLowerCase();
                if (ph.includes(keyword)) return inp;
            }
            return null;
            """,
            drawer,
            label_keyword,
        )
        if field is None:
            raise RuntimeError(f"Could not locate form field for '{label_keyword}' inside Add Content drawer.")
        return field

    def _select_content_type_quiz(self, drawer: WebElement) -> None:
        """Open the '* Content Type' Ant Design select dropdown and choose 'Quiz'."""
        driver = self._require_driver()
        selector = driver.execute_script(
            """
            const drawer = arguments[0];
            const items = drawer.querySelectorAll('.ant-form-item');
            for (const item of items) {
                const lbl = item.querySelector('label');
                const txt = (lbl ? (lbl.innerText || lbl.textContent) : '').toLowerCase();
                if (txt.includes('content type')) {
                    const sel = item.querySelector('.ant-select-selector');
                    if (sel) return sel;
                }
            }
            return drawer.querySelector('.ant-select-selector');
            """,
            drawer,
        )
        if selector is None:
            raise RuntimeError("Could not locate '* Content Type' dropdown (.ant-select-selector) in drawer.")

        self.safe_click(selector)
        self._sleep(min(0.3, self.action_delay))

        def _find_quiz_option(_: webdriver.Chrome) -> WebElement | None:
            dropdowns = self._visible(
                driver.find_elements(
                    By.CSS_SELECTOR,
                    ".ant-select-dropdown:not(.ant-select-dropdown-hidden)",
                )
            )
            for dd in reversed(dropdowns):
                options = self._visible(dd.find_elements(By.CSS_SELECTOR, ".ant-select-item-option"))
                # Exact match first
                for opt in options:
                    if (opt.text or "").strip().lower() == "quiz":
                        return opt
                # Substring match fallback
                for opt in options:
                    if "quiz" in (opt.text or "").strip().lower():
                        return opt
            return None

        try:
            quiz_option = WebDriverWait(driver, 8.0).until(_find_quiz_option)
        except TimeoutException as exc:
            raise RuntimeError("Could not find 'Quiz' option in the Content Type dropdown.") from exc

        assert quiz_option is not None
        self.safe_click(quiz_option)

        # Wait until the '+ Add Quiz' button renders inside the drawer
        WebDriverWait(driver, 10.0).until(
            lambda _: len(self._visible(drawer.find_elements(By.XPATH, ADD_QUIZ_BTN_XPATH))) > 0
        )
        self._sleep()

    def _open_add_content_drawer(self) -> WebElement:
        """From the Section Content view, click '+ Add Content' and wait for the drawer to open."""
        driver = self._require_driver()

        # If a previous drawer is still closing after user clicked Create, give it a moment
        try:
            WebDriverWait(driver, 5.0).until(
                lambda d: len(self._visible(d.find_elements(By.CSS_SELECTOR, ".ant-drawer-open .ant-drawer-content")))
                == 0
            )
        except TimeoutException:
            pass

        add_content_btns = self._visible(driver.find_elements(By.XPATH, ADD_CONTENT_BTN_XPATH))
        if not add_content_btns:
            raise RuntimeError(
                "Could not find the '+ Add Content' button on the page. "
                "Please ensure you are on the target Section Content page in Chrome."
            )

        self.safe_click(add_content_btns[-1])
        self._sleep(min(0.4, self.action_delay))
        return self.find_open_drawer(timeout=10.0)

    def run_multi_quiz_batches(
        self,
        batches: list[dict[str, Any]],
        review_gate_callback: ReviewGateCallback,
        start_question_offset: int = 0,
    ) -> None:
        """Create multiple quizzes sequentially, pausing at a human review gate before every Create."""
        if not batches:
            self.log("WARN", "No quiz batches to process.")
            return

        total_quizzes = len(batches)
        total_questions = sum(len(b["questions"]) for b in batches)
        cumulative_q = 0

        for quiz_idx, batch in enumerate(batches, start=1):
            self._check_control()
            batch_questions = batch["questions"]
            if quiz_idx == 1 and start_question_offset > 0:
                if start_question_offset >= len(batch_questions):
                    self.log(
                        "WARN",
                        f"Start offset ({start_question_offset + 1}) exceeds questions in '{batch['name']}', skipping.",
                    )
                    cumulative_q += len(batch_questions)
                    continue
                batch_questions = batch_questions[start_question_offset:]

            quiz_name = batch["name"]
            quiz_desc = batch["description"]
            self.log(
                "INFO",
                f"=== Starting Quiz {quiz_idx}/{total_quizzes}: '{quiz_name}' ({len(batch_questions)} questions) ===",
            )

            drawer = self._open_add_content_drawer()

            # Fill Content Name & Description
            name_input = self._find_form_field_by_label(drawer, "content name")
            self.safe_fill_input(name_input, quiz_name)
            self._sleep(min(0.25, self.action_delay))

            desc_input = self._find_form_field_by_label(drawer, "description")
            self.safe_fill_input(desc_input, quiz_desc)
            self._sleep(min(0.25, self.action_delay))

            # Select Content Type -> Quiz
            self._select_content_type_quiz(drawer)

            # Fill every question in this batch
            for local_idx, q in enumerate(batch_questions, start=1):
                self._check_control()
                status = (
                    f"Quiz {quiz_idx}/{total_quizzes} — Filling Question "
                    f"{cumulative_q + local_idx} / {total_questions} (Q{q['number']})..."
                )
                self.report_progress(cumulative_q + local_idx - 1, total_questions, status)
                self.log("INFO", status)

                self.fill_single_question_in_open_drawer(q)
                self.report_progress(
                    cumulative_q + local_idx,
                    total_questions,
                    f"Quiz {quiz_idx}/{total_quizzes} — Filled {local_idx}/{len(batch_questions)}",
                )

            cumulative_q += len(batch_questions)
            self.log(
                "SUCCESS",
                f"Quiz '{quiz_name}' ({len(batch_questions)} questions) filled! Waiting for human review & 'Create'...",
            )

            # CRITICAL SAFETY GATE: Pause for manual review and click of 'Create' in Chrome
            should_continue = review_gate_callback(
                quiz_name, len(batch_questions), quiz_idx, total_quizzes
            )
            if not should_continue:
                raise AutomationStopped("Stopped by user at quiz review gate.")

        self.log("SUCCESS", f"All {total_quizzes} quiz batches completed!")
