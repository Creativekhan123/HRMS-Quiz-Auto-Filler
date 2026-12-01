"""Selenium automation tool to auto-fill MCQ quizzes into HRMS Add Content -> Quiz."""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from typing import Any

from selenium import webdriver
from selenium.common.exceptions import (
    ElementClickInterceptedException,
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

from parser import parse_questions

HRMS_URL = "https://orchids.letseduvate.com"

QUESTION_INPUT_XPATH = (
    ".//input[contains(translate(@placeholder,'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'),'enter your question')]"
    " | "
    ".//textarea[contains(translate(@placeholder,'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'),'enter your question')]"
)

OPTION_INPUT_XPATH = (
    ".//input[contains(translate(@placeholder,'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'),'option')]"
    " | "
    ".//textarea[contains(translate(@placeholder,'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'),'option')]"
)

ADD_OPTION_BTN_XPATH = (
    ".//button[contains(translate(normalize-space(.),'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'),'add option')]"
    " | "
    ".//*[@role='button' and contains(translate(normalize-space(.),'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'),'add option')]"
)

ADD_QUIZ_BTN_XPATH = (
    ".//button[contains(translate(normalize-space(.),'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'),'add quiz')]"
    " | "
    ".//*[@role='button' and contains(translate(normalize-space(.),'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'),'add quiz')]"
)

DRAWER_CANDIDATE_XPATH = (
    "//div[@role='dialog' or contains(@class,'ant-drawer-content') or contains(@class,'MuiDrawer-paper')]"
)


def _configure_utf8_stdout() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def launch_browser() -> webdriver.Chrome:
    """Launch a visible Chrome window and navigate to HRMS."""
    options = Options()
    options.add_argument("--start-maximized")

    try:
        service = Service(ChromeDriverManager().install())
        driver = webdriver.Chrome(service=service, options=options)
    except Exception as exc:
        print(f"webdriver-manager fallback ({exc}); trying Selenium Manager...")
        driver = webdriver.Chrome(options=options)

    driver.get(HRMS_URL)
    return driver


def _visible_elements(elements: list[WebElement]) -> list[WebElement]:
    visible: list[WebElement] = []
    for el in elements:
        try:
            if el.is_displayed():
                visible.append(el)
        except StaleElementReferenceException:
            continue
    return visible


def get_question_inputs(root: webdriver.Chrome | WebElement) -> list[WebElement]:
    """Return all visible question inputs/textareas inside root."""
    return _visible_elements(root.find_elements(By.XPATH, QUESTION_INPUT_XPATH))


def find_drawer(driver: webdriver.Chrome, timeout: float = 15.0) -> webdriver.Chrome | WebElement:
    """Wait for the Add Content -> Quiz drawer to be ready and return its root container."""
    wait = WebDriverWait(driver, timeout)
    wait.until(lambda d: len(get_question_inputs(d)) > 0)

    for candidate in _visible_elements(driver.find_elements(By.XPATH, DRAWER_CANDIDATE_XPATH)):
        if get_question_inputs(candidate):
            return candidate

    # Fallback: locate the smallest ancestor holding all question inputs and the Add Quiz button.
    q_inputs = get_question_inputs(driver)
    last_q = q_inputs[-1]
    container = driver.execute_script(
        """
        const q = arguments[0];
        let el = q.parentElement;
        while (el && el !== document.body) {
            const text = (el.innerText || '').toLowerCase();
            if (text.includes('add quiz')) {
                return el;
            }
            el = el.parentElement;
        }
        return null;
        """,
        last_q,
    )
    return container if container is not None else driver


def get_latest_quiz_block(driver: webdriver.Chrome, root: webdriver.Chrome | WebElement) -> WebElement:
    """Return the container element of the last/newest quiz block in the drawer."""
    q_inputs = get_question_inputs(root)
    if not q_inputs:
        raise RuntimeError("Could not find any 'Enter your question' input inside the Quiz drawer.")

    last_q = q_inputs[-1]
    block = driver.execute_script(
        """
        const q = arguments[0];
        const hasQuestionPlaceholder = (el) =>
            (el.getAttribute('placeholder') || '').toLowerCase().includes('enter your question');
        const hasOptionPlaceholder = (el) =>
            (el.getAttribute('placeholder') || '').toLowerCase().includes('option');
        const isTextField = (el) => {
            if (el.tagName === 'TEXTAREA') return true;
            if (el.tagName !== 'INPUT') return false;
            const t = (el.getAttribute('type') || 'text').toLowerCase();
            return !['radio', 'checkbox', 'hidden', 'file', 'button', 'submit'].includes(t);
        };
        const hasActionText = (el, phrase) => {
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
            const qCount = fields.filter(hasQuestionPlaceholder).length;
            if (qCount > 1) break;
            if (hasActionText(el, 'add quiz') || hasActionText(el, 'create')) break;

            const hasOptionField = fields.some(
                (f) => f !== q && (hasOptionPlaceholder(f) || isTextField(f))
            );
            const hasRadio = el.querySelectorAll('input[type="radio"], [role="radio"]').length > 0;

            if (qCount === 1 && (hasOptionField || hasRadio)) {
                if (!fallback) fallback = el;
                if (hasActionText(el, 'add option')) {
                    return el;
                }
            }
            el = el.parentElement;
        }
        return fallback;
        """,
        last_q,
    )

    if block is None:
        raise RuntimeError("Could not isolate the latest quiz block container in the DOM.")
    return block


def get_option_inputs(block: WebElement, q_input: WebElement) -> list[WebElement]:
    """Return visible option text inputs inside the current quiz block."""
    placeholder_matches = [
        el for el in _visible_elements(block.find_elements(By.XPATH, OPTION_INPUT_XPATH)) if el != q_input
    ]
    if placeholder_matches:
        return placeholder_matches

    fallback: list[WebElement] = []
    for el in _visible_elements(block.find_elements(By.CSS_SELECTOR, "input, textarea")):
        if el == q_input:
            continue
        tag = el.tag_name.lower()
        input_type = (el.get_attribute("type") or "text").lower()
        if tag == "textarea" or input_type not in {"radio", "checkbox", "hidden", "file", "button", "submit"}:
            fallback.append(el)
    return fallback


def scroll_into_view(driver: webdriver.Chrome, element: WebElement) -> None:
    driver.execute_script("arguments[0].scrollIntoView({block: 'center', inline: 'nearest'});", element)


def safe_click(driver: webdriver.Chrome, element: WebElement) -> None:
    """Scroll to an element and click it, falling back to a JS click if intercepted."""
    scroll_into_view(driver, element)
    try:
        element.click()
    except (ElementClickInterceptedException, WebDriverException):
        driver.execute_script("arguments[0].click();", element)


def fill_text_input(driver: webdriver.Chrome, element: WebElement, text: str) -> None:
    """Clear and fill a React-controlled input/textarea reliably."""
    scroll_into_view(driver, element)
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
    except WebDriverException:
        # Fallback for characters outside ChromeDriver BMP range or locked inputs.
        driver.execute_script(
            """
            const el = arguments[0];
            const val = arguments[1];
            const proto = el.tagName === 'TEXTAREA'
                ? window.HTMLTextAreaElement.prototype
                : window.HTMLInputElement.prototype;
            const setter = Object.getOwnPropertyDescriptor(proto, 'value').set;
            setter.call(el, val);
            el.dispatchEvent(new Event('input', { bubbles: true }));
            el.dispatchEvent(new Event('change', { bubbles: true }));
            """,
            element,
            text,
        )


def find_add_option_button(block: WebElement) -> WebElement | None:
    buttons = _visible_elements(block.find_elements(By.XPATH, ADD_OPTION_BTN_XPATH))
    return buttons[0] if buttons else None


def find_add_quiz_button(driver: webdriver.Chrome, root: webdriver.Chrome | WebElement) -> WebElement:
    buttons = _visible_elements(root.find_elements(By.XPATH, ADD_QUIZ_BTN_XPATH))
    if not buttons and root is not driver:
        buttons = _visible_elements(driver.find_elements(By.XPATH, ADD_QUIZ_BTN_XPATH))
    if not buttons:
        raise RuntimeError("Could not find the '+ Add Quiz' button in the drawer.")
    return buttons[-1]


def select_correct_radio(driver: webdriver.Chrome, block: WebElement, correct_index: int) -> None:
    """Select the radio button corresponding to correct_index (0-3) inside block."""
    radios = block.find_elements(By.CSS_SELECTOR, "input[type='radio']")
    role_radios = False
    if not radios:
        radios = block.find_elements(By.CSS_SELECTOR, "[role='radio']")
        role_radios = True

    if correct_index >= len(radios):
        raise RuntimeError(
            f"Expected at least {correct_index + 1} radio buttons in quiz block, found {len(radios)}."
        )

    target = radios[correct_index]

    def _is_selected(el: WebElement) -> bool:
        try:
            if role_radios:
                return el.get_attribute("aria-checked") == "true"
            return el.is_selected()
        except StaleElementReferenceException:
            return False

    # Try standard click on the radio or its enclosing <label>, then JS click fallback.
    label_ancestor = driver.execute_script("return arguments[0].closest('label');", target)
    scroll_target = label_ancestor if label_ancestor is not None else target
    scroll_into_view(driver, scroll_target)

    for candidate in ([target, label_ancestor] if label_ancestor is not None else [target]):
        try:
            candidate.click()
            if _is_selected(target):
                return
        except WebDriverException:
            continue

    driver.execute_script("arguments[0].click();", target)
    if not _is_selected(target) and label_ancestor is not None:
        driver.execute_script("arguments[0].click();", label_ancestor)

    if not _is_selected(target):
        raise RuntimeError(f"Failed to select radio option index {correct_index}.")


def fill_quiz_question(
    driver: webdriver.Chrome,
    drawer_root: webdriver.Chrome | WebElement,
    question_data: dict[str, Any],
) -> None:
    """Fill the latest quiz block with question text, 4 options, and the correct answer."""
    block = get_latest_quiz_block(driver, drawer_root)
    q_inputs = get_question_inputs(block)
    if not q_inputs:
        raise RuntimeError(f"Missing question input for Q{question_data['number']}.")
    q_input = q_inputs[-1]

    fill_text_input(driver, q_input, question_data["question"])

    # Ensure 4 option inputs exist in the current block.
    attempts = 0
    while True:
        block = get_latest_quiz_block(driver, drawer_root)
        q_input = get_question_inputs(block)[-1]
        opt_inputs = get_option_inputs(block, q_input)
        if len(opt_inputs) >= 4:
            break
        if attempts >= 6:
            raise RuntimeError(
                f"Q{question_data['number']}: expected 4 option inputs, stuck at {len(opt_inputs)}."
            )

        add_opt_btn = find_add_option_button(block)
        if add_opt_btn is None:
            raise RuntimeError(
                f"Q{question_data['number']}: only {len(opt_inputs)} option inputs found and '+ Add Option' button is missing."
            )

        prev_count = len(opt_inputs)
        safe_click(driver, add_opt_btn)
        WebDriverWait(driver, 5).until(
            lambda _: len(get_option_inputs(get_latest_quiz_block(driver, drawer_root), get_question_inputs(get_latest_quiz_block(driver, drawer_root))[-1]))
            > prev_count
        )
        attempts += 1
        time.sleep(0.1)

    # Fill Options 1 through 4.
    block = get_latest_quiz_block(driver, drawer_root)
    q_input = get_question_inputs(block)[-1]
    opt_inputs = get_option_inputs(block, q_input)
    for idx in range(4):
        fill_text_input(driver, opt_inputs[idx], question_data["options"][idx])

    # Select the correct answer radio button.
    select_correct_radio(driver, block, question_data["correct_index"])


def add_next_quiz_block(
    driver: webdriver.Chrome,
    drawer_root: webdriver.Chrome | WebElement,
    previous_q_count: int,
) -> None:
    """Click '+ Add Quiz' and wait for a new quiz block to appear in the DOM."""
    add_quiz_btn = find_add_quiz_button(driver, drawer_root)
    safe_click(driver, add_quiz_btn)

    def _new_block_ready(_: webdriver.Chrome) -> bool:
        try:
            q_inputs = get_question_inputs(drawer_root)
        except StaleElementReferenceException:
            return False
        if len(q_inputs) <= previous_q_count:
            return False
        try:
            latest = get_latest_quiz_block(driver, drawer_root)
            latest_q = get_question_inputs(latest)[-1]
            return len(get_option_inputs(latest, latest_q)) >= 1
        except (StaleElementReferenceException, RuntimeError, IndexError):
            return False

    WebDriverWait(driver, 10).until(_new_block_ready)
    time.sleep(0.15)


def run_upload(file_path: str) -> None:
    """Parse questions, open HRMS in Chrome, wait for user navigation, and auto-fill the quiz."""
    questions = parse_questions(file_path)
    total = len(questions)
    print(f"Loaded {total} validated questions from '{file_path}'.")

    driver = launch_browser()
    try:
        input(
            "1. Log into HRMS\n"
            "2. Open Course Master -> Target Section -> + Add Content -> Quiz\n"
            "3. Press ENTER here to auto-fill all questions..."
        )

        try:
            drawer_root = find_drawer(driver, timeout=15.0)
        except TimeoutException as exc:
            raise RuntimeError(
                "Could not find the 'Add Content -> Quiz' form ('Enter your question' field). "
                "Make sure the Quiz drawer is open before pressing ENTER."
            ) from exc

        for idx, q in enumerate(questions):
            fill_quiz_question(driver, drawer_root, q)
            print(f"[{idx + 1}/{total}] Filled Q{q['number']}")

            if idx < total - 1:
                current_blocks = len(get_question_inputs(drawer_root))
                add_next_quiz_block(driver, drawer_root, current_blocks)

        actual_blocks = len(get_question_inputs(drawer_root))
        print("\n=== Auto-Fill Complete (Not Saved) ===")
        print(f"Source file         : {file_path}")
        print(f"Questions filled    : {total}")
        print(f"Expected quiz blocks: {total}")
        print(f"Actual quiz blocks  : {actual_blocks}")
        print("IMPORTANT: 'Create' was NOT clicked. Review the drawer in Chrome and click 'Create' manually.")

        input("\nPress ENTER here after you finish reviewing/saving to close Chrome...")
    finally:
        driver.quit()


def parse_args() -> argparse.Namespace:
    arg_parser = argparse.ArgumentParser(
        description="Auto-fill MCQ questions from a .txt file into HRMS Add Content -> Quiz."
    )
    arg_parser.add_argument(
        "file",
        nargs="?",
        default="Chapter-1.txt",
        help="Path to the MCQ .txt file (default: Chapter-1.txt)",
    )
    return arg_parser.parse_args()


if __name__ == "__main__":
    _configure_utf8_stdout()
    args = parse_args()
    run_upload(args.file)
