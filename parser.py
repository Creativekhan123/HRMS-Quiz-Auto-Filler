"""Resilient MCQ parser and quiz batching utilities for HRMS auto-fill."""

from __future__ import annotations

import json
import math
import re
import sys
from pathlib import Path
from typing import Any

OPTION_LETTERS = "ABCDEF"

# Header & metadata patterns
TOPIC_HEADER_RE = re.compile(
    r"^\s*((?:Topic|Section)\s+[A-Za-z0-9]+(?:\s*[:\-–—.]\s*.*)?)$",
    re.IGNORECASE,
)
REFERENCE_LINE_RE = re.compile(r"^\s*(?:Reference|Ref)\s*[:\-–—]", re.IGNORECASE)

# Glued question markers on metadata lines (e.g., "...modesQ1. ...", "...WMSQ11. ...", "...Know?Q33. ...")
GLUED_Q_RE = re.compile(r"(Q\d+\s*[\.\)]\s+.+)$")

# Flexible question start patterns: Q1., Q1), 1., 1)
QUESTION_LINE_RE = re.compile(r"^\s*(?:[Qq]\s*(\d+)|(\d+))\s*[\.\)]\s*(.+)$")
EXPLICIT_Q_LINE_RE = re.compile(r"^\s*[Qq]\s*(\d+)\s*[\.\)]\s*(.+)$")

# Flexible option patterns: A. text, A) text, (A) text, a. text, a) text, (a) text (A-F)
OPTION_LINE_RE = re.compile(
    r"^\s*(?:\(([A-Fa-f])\)|([A-Fa-f])[\.\)])\s*(.*)$"
)

# Flexible answer key patterns:
# Correct answer: B, Answer: B, Ans: B, Correct Option: B, Ans: (B), Answer: B. foo
ANSWER_LINE_RE = re.compile(
    r"^\s*(?:Correct\s+answer|Correct\s+Option|Answer|Ans)\s*[:\-–—]\s*(.*)$",
    re.IGNORECASE,
)
ANSWER_LETTER_RE = re.compile(r"^\s*\(?([A-Za-z])\)?(?:[\.\)\s].*)?$")


def _preprocess_lines(text: str) -> list[str]:
    """Normalize line endings and split merged Topic/Reference/Answer headers from questions."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    output: list[str] = []

    for raw_line in normalized.split("\n"):
        line = raw_line.strip()
        if not line:
            output.append("")
            continue

        # Split merged Reference/Topic headers glued directly before Q<n>. or Q<n>)
        if REFERENCE_LINE_RE.match(line) or TOPIC_HEADER_RE.match(line):
            glued = GLUED_Q_RE.search(line)
            if glued and glued.start() > 0:
                header_part = line[: glued.start()].strip()
                q_part = glued.group(1).strip()
                if header_part:
                    output.append(header_part)
                output.append(q_part)
                continue

        # Split merged answer line glued directly before Q<n>. (e.g. "Correct answer: BQ2. ...")
        ans_match = ANSWER_LINE_RE.match(line)
        if ans_match:
            glued = GLUED_Q_RE.search(line)
            if glued and glued.start() > 0:
                ans_part = line[: glued.start()].strip()
                q_part = glued.group(1).strip()
                output.append(ans_part)
                output.append(q_part)
                continue

        output.append(line)

    return output


def _validate_and_finalize(
    raw_q: dict[str, Any],
) -> tuple[dict[str, Any] | None, str | None]:
    """Validate a raw question dictionary, returning (clean_question, error_message)."""
    num = raw_q.get("number")
    source = raw_q.get("source", "")
    prefix = f"Q{num}" if num is not None else "Q?"
    if source:
        prefix = f"{prefix} ({source})"

    question_text = (raw_q.get("question") or "").strip()
    if not question_text:
        return None, f"{prefix}: Question text is empty."

    raw_options: list[tuple[str, str]] = raw_q.get("options", [])
    if len(raw_options) < 2:
        return None, f"{prefix}: Fewer than 2 options found ({len(raw_options)})."
    if len(raw_options) > 6:
        return None, f"{prefix}: Too many options found ({len(raw_options)}; maximum supported is 6)."

    seen_labels: set[str] = set()
    options: list[str] = []
    labels: list[str] = []
    for label, opt_text in raw_options:
        upper = label.upper()
        if upper in seen_labels:
            return None, f"{prefix}: Duplicate option label '{upper}'."
        cleaned = opt_text.strip()
        if not cleaned:
            return None, f"{prefix}: Option '{upper}' is empty."
        seen_labels.add(upper)
        labels.append(upper)
        options.append(cleaned)

    raw_answer = raw_q.get("correct_answer")
    if raw_answer is None or not str(raw_answer).strip():
        return None, f"{prefix}: Missing answer key (expected 'Correct answer: A', 'Answer: B', etc.)."

    letter_match = ANSWER_LETTER_RE.match(str(raw_answer).strip())
    if not letter_match:
        return None, f"{prefix}: Unrecognized answer key {raw_answer!r}."

    answer_letter = letter_match.group(1).upper()
    if answer_letter in labels:
        correct_index = labels.index(answer_letter)
    elif answer_letter in OPTION_LETTERS:
        idx = OPTION_LETTERS.index(answer_letter)
        if idx < len(options):
            correct_index = idx
        else:
            return (
                None,
                f"{prefix}: Answer letter '{answer_letter}' is out of range for {len(options)} options ({', '.join(labels)}).",
            )
    else:
        return (
            None,
            f"{prefix}: Answer letter '{answer_letter}' is out of range for {len(options)} options ({', '.join(labels)}).",
        )

    return (
        {
            "number": int(num),
            "question": question_text,
            "options": options,
            "option_labels": labels,
            "correct_index": correct_index,
            "correct_letter": labels[correct_index],
            "topic": raw_q.get("topic") or source or "General",
            "source": source or "Pasted Text",
        },
        None,
    )


def parse_text(
    text: str,
    source_name: str = "Pasted Text",
    default_topic: str | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Parse raw MCQ text into (valid_questions, errors) without silently dropping broken items."""
    lines = _preprocess_lines(text)
    fallback_topic = default_topic or source_name or "General"
    current_topic = fallback_topic

    questions: list[dict[str, Any]] = []
    errors: list[str] = []

    state = "IDLE"
    current: dict[str, Any] | None = None

    def _flush_current() -> None:
        nonlocal current, state
        if current is None:
            return
        validated, err = _validate_and_finalize(current)
        if err:
            errors.append(err)
        elif validated is not None:
            questions.append(validated)
        current = None
        state = "IDLE"

    for line in lines:
        if not line:
            continue

        # Detect Topic/Section headers
        topic_match = TOPIC_HEADER_RE.match(line)
        if topic_match:
            if current is not None:
                _flush_current()
            current_topic = topic_match.group(1).strip()
            continue

        # Ignore standalone Reference lines
        if REFERENCE_LINE_RE.match(line):
            if current is not None and state == "OPTIONS":
                _flush_current()
            continue

        if state == "IDLE":
            q_match = QUESTION_LINE_RE.match(line)
            if q_match:
                num_str = q_match.group(1) or q_match.group(2)
                current = {
                    "number": int(num_str),
                    "question": q_match.group(3).strip(),
                    "options": [],
                    "correct_answer": None,
                    "topic": current_topic,
                    "source": source_name,
                }
                state = "QUESTION"
            continue

        # Inside QUESTION or OPTIONS
        assert current is not None

        ans_match = ANSWER_LINE_RE.match(line)
        if ans_match:
            current["correct_answer"] = ans_match.group(1).strip()
            _flush_current()
            continue

        # Check if a new question started before an answer key appeared
        explicit_q = EXPLICIT_Q_LINE_RE.match(line)
        if explicit_q:
            _flush_current()
            current = {
                "number": int(explicit_q.group(1)),
                "question": explicit_q.group(2).strip(),
                "options": [],
                "correct_answer": None,
                "topic": current_topic,
                "source": source_name,
            }
            state = "QUESTION"
            continue

        # Numeric question start (e.g., "2. ...") when already past options
        if state == "OPTIONS":
            num_q = QUESTION_LINE_RE.match(line)
            if num_q:
                next_num = int(num_q.group(1) or num_q.group(2))
                if next_num == current["number"] + 1 or len(current["options"]) >= 2:
                    _flush_current()
                    current = {
                        "number": next_num,
                        "question": num_q.group(3).strip(),
                        "options": [],
                        "correct_answer": None,
                        "topic": current_topic,
                        "source": source_name,
                    }
                    state = "QUESTION"
                    continue

        opt_match = OPTION_LINE_RE.match(line)
        if opt_match:
            letter = (opt_match.group(1) or opt_match.group(2)).upper()
            opt_text = opt_match.group(3).strip()
            current["options"].append((letter, opt_text))
            state = "OPTIONS"
            continue

        # Continuation line for multi-line question or option
        if state == "QUESTION":
            current["question"] = f"{current['question']} {line}".strip()
        elif state == "OPTIONS" and current["options"]:
            last_label, last_text = current["options"][-1]
            current["options"][-1] = (last_label, f"{last_text} {line}".strip())

    if current is not None:
        _flush_current()

    return questions, errors


def parse_file(file_path: str | Path) -> tuple[list[dict[str, Any]], list[str]]:
    """Parse a single .txt file into (valid_questions, errors)."""
    path = Path(file_path)
    if not path.is_file():
        return [], [f"File not found: {path}"]

    text = path.read_text(encoding="utf-8-sig")
    source_name = path.stem
    return parse_text(text, source_name=source_name, default_topic=source_name)


def parse_files(file_paths: list[str | Path]) -> tuple[list[dict[str, Any]], list[str]]:
    """Parse multiple .txt files in order and return combined (questions, errors)."""
    all_questions: list[dict[str, Any]] = []
    all_errors: list[str] = []

    for fp in file_paths:
        qs, errs = parse_file(fp)
        all_questions.extend(qs)
        all_errors.extend(errs)

    return all_questions, all_errors


def build_quiz_batches(
    questions: list[dict[str, Any]],
    mode: str = "single",
    chunk_size: int | None = None,
    default_name: str = "Quiz",
    title_prefix: str = "",
    default_description: str = "",
) -> list[dict[str, Any]]:
    """Group parsed questions into quiz batches based on the chosen split mode.

    Modes:
      - 'single'   : All questions in 1 batch.
      - 'by_topic' : 1 batch per detected Topic header (order preserved).
      - 'by_count' : Split into chunks of `chunk_size` questions each.
      - 'by_file'  : 1 batch per source filename (stem).
    """
    if not questions:
        return []

    prefix = title_prefix.strip()
    desc_override = default_description.strip()

    def _format_name(raw_name: str) -> str:
        clean = raw_name.strip() or default_name
        if prefix and not clean.lower().startswith(prefix.lower()):
            return f"{prefix} - {clean}"
        return clean

    def _make_batch(name: str, batch_questions: list[dict[str, Any]], source: str) -> dict[str, Any]:
        final_name = _format_name(name)
        desc = desc_override or f"Quiz covering {final_name} ({len(batch_questions)} questions)"
        return {
            "name": final_name,
            "description": desc,
            "source": source,
            "questions": list(batch_questions),
        }

    normalized_mode = (mode or "single").strip().lower()

    if normalized_mode == "single":
        return [_make_batch(default_name, questions, questions[0].get("source", default_name))]

    if normalized_mode == "by_topic":
        grouped: dict[str, list[dict[str, Any]]] = {}
        for q in questions:
            topic = q.get("topic") or q.get("source") or default_name
            grouped.setdefault(topic, []).append(q)
        return [_make_batch(topic, qs, topic) for topic, qs in grouped.items()]

    if normalized_mode == "by_file":
        grouped_files: dict[str, list[dict[str, Any]]] = {}
        for q in questions:
            src = q.get("source") or default_name
            grouped_files.setdefault(src, []).append(q)
        return [_make_batch(src, qs, src) for src, qs in grouped_files.items()]

    if normalized_mode == "by_count":
        size = int(chunk_size or 10)
        if size <= 0:
            raise ValueError("chunk_size must be a positive integer for 'by_count' mode.")
        total_parts = math.ceil(len(questions) / size)
        batches: list[dict[str, Any]] = []
        for part_idx in range(total_parts):
            start = part_idx * size
            chunk = questions[start : start + size]
            part_name = (
                f"{default_name} - Part {part_idx + 1}" if total_parts > 1 else default_name
            )
            batches.append(_make_batch(part_name, chunk, f"Part {part_idx + 1}"))
        return batches

    raise ValueError(f"Unsupported quiz batching mode: {mode!r}")


def parse_quizzes(
    *,
    file_paths: list[str | Path] | None = None,
    raw_text: str | None = None,
    mode: str = "single",
    chunk_size: int | None = None,
    default_name: str = "Quiz",
    title_prefix: str = "",
    default_description: str = "",
) -> tuple[list[dict[str, Any]], list[str]]:
    """Parse files or raw text and immediately return (parsed_quizzes, errors)."""
    if file_paths:
        questions, errors = parse_files(file_paths)
        fallback_name = Path(file_paths[0]).stem if len(file_paths) == 1 else default_name
    elif raw_text is not None:
        questions, errors = parse_text(raw_text, source_name=default_name)
        fallback_name = default_name
    else:
        return [], ["No input files or text provided."]

    batches = build_quiz_batches(
        questions,
        mode=mode,
        chunk_size=chunk_size,
        default_name=fallback_name,
        title_prefix=title_prefix,
        default_description=default_description,
    )
    return batches, errors


def parse_questions(file_path: str | Path) -> list[dict[str, Any]]:
    """Backward-compatible helper that parses a file and raises ValueError on any error."""
    questions, errors = parse_file(file_path)
    if errors:
        raise ValueError("\n".join(errors))
    if not questions:
        raise ValueError(f"No questions were parsed from {file_path}.")
    return questions


def _configure_utf8_stdout() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def main() -> None:
    _configure_utf8_stdout()
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("Chapter-1.txt")
    questions, errors = parse_file(target)
    topics = list(dict.fromkeys(q["topic"] for q in questions))

    print(f"File: {target}")
    print(f"Total questions parsed: {len(questions)} | Errors: {len(errors)}")
    print(f"Detected topics ({len(topics)}):")
    for idx, topic in enumerate(topics, start=1):
        count = sum(1 for q in questions if q["topic"] == topic)
        print(f"  {idx}. {topic} ({count} questions)")

    if errors:
        print("\nErrors:")
        for err in errors:
            print(f"  - {err}")

    by_num = {q["number"]: q for q in questions}
    for sample_num in (1, 14, 22, 45):
        if sample_num in by_num:
            print(f"\nSample Q{sample_num}:")
            print(json.dumps(by_num[sample_num], indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
