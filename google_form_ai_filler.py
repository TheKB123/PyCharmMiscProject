import json
import re
import time
import unicodedata

import requests
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC

GOOGLE_FORM_URL = "https://docs.google.com/forms/d/e/1FAIpQLSdaeBpNmqIRgATJ-q1uSWr4vZqB3zHehXfsO2A6Gg-CvIweNw/viewform"
LLM_API_URL = "http://localhost:1234/v1/chat/completions"
LLM_MODEL = "qwen3-4b-instruct-q4_K_M"
COUNT_BOTS = 1

def debug_question(driver, index):
    result = driver.execute_script("""
        const blocks = document.querySelectorAll('div[jsmodel="CP1oW"]');
        const block = blocks[arguments[0]];

        if (!block) return "BLOCK NOT FOUND";

        return {
            questionHTML: block.outerHTML,
            radios: [...block.querySelectorAll('[role="radio"]')].map(x => ({
                textContent: x.textContent,
                innerText: x.innerText,
                ariaLabel: x.getAttribute('aria-label'),
                checked: x.getAttribute('aria-checked'),
                parentText: x.parentElement?.innerText
            })),
            checkboxes: [...block.querySelectorAll('[role="checkbox"]')].map(x => ({
                textContent: x.textContent,
                innerText: x.innerText,
                ariaLabel: x.getAttribute('aria-label'),
                checked: x.getAttribute('aria-checked'),
                parentText: x.parentElement?.innerText
            }))
        };
    """, index)

    print(json.dumps(result, indent=2, ensure_ascii=False))


def _normalize_answer_for_submission(answer, q_type: str) -> str | list:
    """Coerce LLM output to the shape the submitter expects."""
    # If LLM returned a list for a single-select question, take first element
    if isinstance(answer, list):
        if q_type in ("choice", "dropdown", "linear_scale"):
            return answer[0].strip() if answer else ""
        elif q_type == "multiple_choice":
            return [a.strip() for a in answer if a.strip()]
        else:
            return " ".join(answer)

    # If LLM returned a string for a multi-select question, wrap it
    if isinstance(answer, str) and q_type == "multiple_choice":
        # Handle "A, B" or "A and B"
        parts = re.split(r",|\band\b", answer)
        return [p.strip() for p in parts if p.strip()]

    return answer


def _normalize_text(value) -> str:
    if value is None:
        return ""
    text = unicodedata.normalize("NFD", str(value))
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Mn")
    return re.sub(r"\s+", " ", text).strip().lower()


def _find_question_block(driver, question: str, all_blocks):
    """Find the block element for a given question by matching heading text."""
    for block in all_blocks:
        heading = block.find_element(By.CSS_SELECTOR, '[role="heading"]')
        if question in heading.text:
            return block
    return None


def click_radio_or_select(driver, block, answer: str):
    """Click the radio button or select the dropdown option matching answer."""
    # Try radio buttons first
    radios = block.find_elements(By.CSS_SELECTOR, '[role="radio"]')
    for radio in radios:
        label = radio.get_attribute("aria-label") or ""
        if _normalize_text(label) == _normalize_text(answer):
            radio.click()
            return

    # Try select/dropdown
    select = block.find_elements(By.CSS_SELECTOR, "select")
    if select:
        from selenium.webdriver.support.ui import Select
        sel = Select(select[0])
        sel.select_by_visible_text(answer)
        return

    # Fallback: click by data-value attribute
    for el in block.find_elements(By.CSS_SELECTOR, '[data-value]'):
        if _normalize_text(el.get_attribute("data-value")) == _normalize_text(answer):
            el.click()
            return

    raise ValueError(f"Option '{answer}' not found in question block")


def click_checkbox(driver, block, answer: str):
    """Click the checkbox matching answer."""
    checkboxes = block.find_elements(By.CSS_SELECTOR, '[role="checkbox"]')
    for cb in checkboxes:
        label = cb.get_attribute("aria-label") or ""
        if _normalize_text(label) == _normalize_text(answer):
            cb.click()
            return

    # Fallback: data-value
    for el in block.find_elements(By.CSS_SELECTOR, '[data-value]'):
        if _normalize_text(el.get_attribute("data-value")) == _normalize_text(answer):
            el.click()
            return

    raise ValueError(f"Checkbox option '{answer}' not found")


def type_text(driver, block, answer: str):
    """Type answer into a text input or textarea."""
    # Try textarea first (paragraph)
    textareas = block.find_elements(By.CSS_SELECTOR, "textarea")
    if textareas:
        textareas[0].clear()
        textareas[0].send_keys(answer)
        return

    # Try text input (short answer)
    inputs = block.find_elements(By.CSS_SELECTOR, "input[type='text'], input:not([type])")
    if inputs:
        inputs[0].clear()
        inputs[0].send_keys(answer)
        return

    raise ValueError(f"No text input found in question block")


def _parse_multiple_choice_answer(value):
    if value is None:
        return []
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        if text.startswith("[") and text.endswith("]"):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, list):
                    return [str(v).strip() for v in parsed if str(v).strip()]
            except json.JSONDecodeError:
                pass
        return [part.strip() for part in text.split(",") if part.strip()]
    return [str(value).strip()]


def _validate_llm_answers(questions: list, answers: dict):
    for q in questions:
        key = q["question"]
        if key not in answers:
            raise ValueError(f"Missing answer for question: {key}")

        answer = answers[key]
        options = q.get("options", [])
        normalized_options = {_normalize_text(opt): opt for opt in options}

        if q["type"] in ("choice", "dropdown"):
            if not isinstance(answer, str):
                raise ValueError(f"Expected string for {key}, got {type(answer).__name__}")
            if _normalize_text(answer) not in normalized_options:
                raise ValueError(
                    f"Invalid choice answer for '{key}': {answer!r}. Allowed: {options}"
                )

        elif q["type"] == "linear_scale":
            if not isinstance(answer, str):
                raise ValueError(f"Expected string for {key}, got {type(answer).__name__}")
            text = _normalize_text(answer)
            if text in normalized_options:
                continue
            # allow numeric answers like "5" or "scale 5"
            digits = re.findall(r"\d+", answer)
            if digits:
                candidate = digits[0]
                if any(_normalize_text(opt) == candidate or _normalize_text(opt) == f"{candidate}" for opt in options):
                    continue
            raise ValueError(
                f"Invalid linear scale answer for '{key}': {answer!r}. Allowed: {options}"
            )

        elif q["type"] == "multiple_choice":
            values = _parse_multiple_choice_answer(answer)
            if not values:
                raise ValueError(f"Empty multiple choice answer for '{key}'")
            normalized_values = {_normalize_text(v) for v in values}
            valid = set(_normalize_text(opt) for opt in options)
            if not normalized_values.issubset(valid):
                bad = sorted(normalized_values - valid)
                raise ValueError(
                    f"Invalid multiple choice answer for '{key}': {bad}. Allowed: {options}"
                )

        elif q["type"] in ("paragraph", "short_answer"):
            if answer is None:
                raise ValueError(f"Missing short text answer for '{key}'")

    return answers


def _extract_questions_js(driver) -> list:
    js = r"""
    return (() => {
        const results = [];
        const blocks = document.querySelectorAll('div[jsmodel="CP1oW"]');

        for (const block of blocks) {
            const heading = block.querySelector('[role="heading"]');
            if (!heading) continue;
            const question = heading.textContent.trim();
            if (!question) continue;

            const radios = [...block.querySelectorAll('[role="radio"]')];
            const checkboxes = [...block.querySelectorAll('[role="checkbox"]')];
            const select = block.querySelector('select');
            const textarea = block.querySelector('textarea');
            const textInput = block.querySelector('input[type="text"]');

            let type, options = [];

            if (select) {
                type = 'dropdown';
                options = [...select.options].map(o => o.textContent.trim());
            } else if (checkboxes.length > 0) {
                type = 'multiple_choice';
                options = checkboxes.map(c => c.getAttribute('aria-label') || c.textContent.trim());
            } else if (radios.length > 0) {
                type = radios.length >= 4 ? 'linear_scale' : 'choice';
                options = radios.map(r => r.getAttribute('aria-label') || r.textContent.trim());
            } else if (textarea) {
                type = 'paragraph';
            } else if (textInput) {
                type = 'short_answer';
            } else {
                continue;
            }

            results.push({ question, type, options });
        }
        return results;
    })();
    """
    return driver.execute_script(js)


# ─── LLM ────────────────────────────────────────────────────────────────


def _call_llm(questions: list) -> dict:
    q_lines = []
    for i, q in enumerate(questions, 1):
        line = f"{i}. [{q['type']}] {q['question']}"
        if q.get("options") and q["type"] in ("choice", "linear_scale", "dropdown"):
            line += f"\n   MUST choose EXACTLY one from: {json.dumps(q['options'], ensure_ascii=False)}"
        elif q.get("options") and q["type"] == "multiple_choice":
            line += f"\n   Choose one or more from: {json.dumps(q['options'], ensure_ascii=False)} (as a JSON array of exact option strings)"
        elif q["type"] == "paragraph":
            line += "\n   Write a short 1-2 sentence realistic answer."
        elif q["type"] == "short_answer":
            line += "\n   Write a brief 1-word or short-phrase answer."
        q_lines.append(line)

    prompt = (
        "Fill this Google Form. Respond ONLY as JSON, keyed by the exact question text.\n"
        "Rules:\n"
        "- If an option list is provided, use only exact values from that list.\n"
        "- Do NOT invent, paraphrase, or select a similar-but-different option.\n"
        "- For multiple-choice questions, return a JSON array of exact option strings. Select only the options that genuinely apply. Do NOT select all options. Typically 1-3 selections are expected.\n"
        "- For single-choice questions, return exactly one exact option string.\n"
        "- For text questions, write a natural human-like realistic and short answer.\n\n"
        + "\n".join(q_lines)
    )

    properties = {}
    for q in questions:
        if q.get("options") and q["type"] in ("choice", "linear_scale", "dropdown"):
            properties[q["question"]] = {
                "type": "string",
                "enum": q["options"]
            }
        elif q.get("options") and q["type"] == "multiple_choice":
            properties[q["question"]] = {
                "type": "array",
                "items": {"type": "string", "enum": q["options"]},
                "uniqueItems": True
            }
        else:
            properties[q["question"]] = {"type": "string"}

    payload = {
        "model": LLM_MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 1,
        "max_tokens": 1000,
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "form_answers",
                "strict": True,
                "schema": {
                    "type": "object",
                    "properties": properties,
                    "required": [q["question"] for q in questions],
                    "additionalProperties": False
                }
            }
        }
    }

    resp = requests.post(LLM_API_URL, json=payload, timeout=300)
    if resp.status_code != 200:
        print("LLM ERROR:", resp.status_code, resp.text)
        raise RuntimeError(f"LLM failed: {resp.text}")

    data = resp.json()
    if "choices" not in data or not data["choices"]:
        raise RuntimeError(f"LLM response missing choices: {data}")

    text = data["choices"][0]["message"]["content"].strip()
    if "```" in text:
        text = text.split("```")[1]
        if text.startswith("json"):
            text = text[4:]

    try:
        obj = json.loads(text)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"LLM returned invalid JSON: {text}") from exc

    if not isinstance(obj, dict):
        raise RuntimeError(f"LLM response was not a JSON object: {obj!r}")

    # normalize multiple-choice strings into lists if needed
    normalized = {}
    for q in questions:
        key = q["question"]
        value = obj.get(key)
        if value is None:
            continue
        if q["type"] == "multiple_choice" and isinstance(value, str):
            value = _parse_multiple_choice_answer(value)
        normalized[key] = value

    _validate_llm_answers(questions, normalized)
    return normalized


# ─── FILL (non-dropdown) ────────────────────────────────────────────────


def _fill_all_js(driver, questions: list, answers: dict) -> list:
    js = r"""
    return (() => {
        const questions = arguments[0];
        const answers = arguments[1];
        const results = [];
        const blocks = document.querySelectorAll('div[jsmodel="CP1oW"]');

        for (let i = 0; i < questions.length; i++) {
            const q = questions[i];
            const answer = answers[q.question];
            if (!answer) { results.push({q: q.question, status: 'no_answer'}); continue; }

            if (i >= blocks.length) { results.push({q: q.question, status: 'no_block'}); continue; }
            const block = blocks[i];
            block.scrollIntoView({block: 'center'});

            try {
                switch (q.type) {
                    case 'short_answer': {
                        const el = block.querySelector('input[type="text"]');
                        if (!el) { results.push({q: q.question, status: 'no_input'}); break; }
                        el.focus();
                        el.value = answer;
                        el.dispatchEvent(new Event('input', {bubbles: true}));
                        el.dispatchEvent(new Event('change', {bubbles: true}));
                        results.push({q: q.question, status: 'ok'});
                        break;
                    }
                    case 'paragraph': {
                        const el = block.querySelector('textarea');
                        if (!el) { results.push({q: q.question, status: 'no_input'}); break; }
                        el.focus();
                        el.value = answer;
                        el.dispatchEvent(new Event('input', {bubbles: true}));
                        el.dispatchEvent(new Event('change', {bubbles: true}));
                        results.push({q: q.question, status: 'ok'});
                        break;
                    }
                    case 'choice': {
                        const items = [...block.querySelectorAll('[role="radio"]')];

                        if (items.length === 0) {
                            results.push({q: q.question, status: 'no_options'});
                            break;
                        }

                        const normalize = s => (s || '')
                            .normalize('NFD')
                            .replace(/[\u0300-\u036f]/g, '')
                            .trim()
                            .toLowerCase()
                            .replace(/\s+/g, ' ');

                        const answerText = normalize(answer);
                        let selected = false;

                        for (const item of items) {
                            const label = normalize(
                                item.getAttribute('aria-label') ||
                                item.innerText ||
                                item.textContent ||
                                item.parentElement?.innerText
                            );

                            if (label && label === answerText) {
                                item.click();
                                selected = true;
                                break;
                            }
                        }

                        results.push({
                            q: q.question,
                            status: selected ? 'ok' : 'no_matching_option'
                        });

                        break;
                    }
                    case 'linear_scale': {
                        let items = block.querySelectorAll('[role="radio"]');
                        if (items.length === 0) items = block.querySelectorAll('input[type="radio"]');
                        if (items.length === 0) { results.push({q: q.question, status: 'no_options'}); break; }

                        const answerText = String(answer).trim();
                        const target = /\d+/.test(answerText) ? parseInt(answerText.match(/\d+/)[0], 10) : null;
                        let found = false;

                        for (const item of items) {
                            const label = ((item.getAttribute('aria-label') || item.textContent || '').trim()).toLowerCase();
                            if (target !== null && label.includes(String(target))) {
                                item.click();
                                found = true;
                                break;
                            }
                            if (answerText && label.includes(answerText.toLowerCase())) {
                                item.click();
                                found = true;
                                break;
                            }
                        }

                        if (!found) {
                            results.push({q: q.question, status: 'no_matching_option'});
                            break;
                        }

                        results.push({q: q.question, status: 'ok'});
                        break;
                    }
                    case 'multiple_choice': {
                        let items = block.querySelectorAll('[role="checkbox"]');
                        if (items.length === 0) items = block.querySelectorAll('input[type="checkbox"]');
                        if (items.length === 0) items = block.querySelectorAll('label');
                        if (items.length === 0) { results.push({q: q.question, status: 'no_options'}); break; }

                        const ansList = Array.isArray(answer) ? answer : String(answer).split(',').map(a => a.trim().toLowerCase());
                        let matched = 0;
                        let anyMatched = false;

                        for (const item of items) {
                            const t = (item.textContent || '').trim().toLowerCase();
                            for (const a of ansList) {
                                if (t === a || t.includes(a) || a.includes(t)) {
                                    item.click();
                                    matched++;
                                    anyMatched = true;
                                    break;
                                }
                            }
                        }

                        if (!anyMatched || matched !== ansList.length) {
                            results.push({q: q.question, status: 'no_matching_option'});
                            break;
                        }

                        results.push({q: q.question, status: 'ok'});
                        break;
                    }
                    case 'dropdown': {
                        // Handled separately (two-step)
                        results.push({q: q.question, status: 'dropdown'});
                        break;
                    }
                    default:
                        results.push({q: q.question, status: 'unknown_type'});
                }
            } catch (e) {
                results.push({q: q.question, status: 'error: ' + e.message});
            }
        }
        return results;
    })();
    """
    return driver.execute_script(js, questions, answers)


# ─── FILL (dropdown, two-step) ─────────────────────────────────────────


def _fill_dropdown(driver, block_index: int, answer: str, options: list) -> str:
    # Step 1: Open the dropdown by clicking the trigger
    open_result = driver.execute_script(r"""
        return (() => {
            const blocks = document.querySelectorAll('div[jsmodel="CP1oW"]');
            const block = blocks[arguments[0]];
            if (!block) return 'no_block';
            block.scrollIntoView({block: 'center'});

            // The trigger is the div with role="option" inside the block
            // (it has isPlaceholder class when nothing is selected yet)
            let trigger = block.querySelector('div[role="option"]');
            if (!trigger) {
                // Fallback: the option list container
                trigger = block.querySelector('.quantumWizMenuPaperselectOptionList');
            }
            if (!trigger) return 'no_trigger';

            trigger.click();
            return 'opened';
        })();
    """, block_index)

    if open_result != 'opened':
        return open_result

    # Step 2: Wait for the POPUP to appear (it renders OUTSIDE the block, in a portal)
    try:
        WebDriverWait(driver, 5).until(
            EC.presence_of_element_located(
                (By.CSS_SELECTOR, ".exportSelectPopup div[role='option']")
            )
        )
    except Exception:
        # Fallback: wait for any listbox to appear
        try:
            WebDriverWait(driver, 5).until(
                EC.presence_of_element_located(
                    (By.CSS_SELECTOR, "[role='listbox'] [role='option']")
                )
            )
        except Exception:
            return "options_never_appeared"

    # Step 3: Find options INSIDE the popup (not the trigger)
    # The popup has class "exportSelectPopup" and options have data-value
    opts = driver.find_elements(By.CSS_SELECTOR, ".exportSelectPopup div[role='option']")
    if not opts:
        # Fallback: options inside a listbox
        opts = driver.find_elements(By.CSS_SELECTOR, "[role='listbox'] div[role='option']")
    if not opts:
        return "no_options"

    answer_lower = str(answer).strip().lower()

    # Match by data-value attribute (most reliable)
    for opt in opts:
        dv = (opt.get_attribute("data-value") or "").strip().lower()
        if dv == answer_lower:
            opt.click()
            return "ok_datavalue"

    # Match by visible text (text is in a child <span>)
    for opt in opts:
        text = (opt.text or "").strip().lower()
        if text == answer_lower:
            opt.click()
            return "ok_exact"

    # Partial match
    for opt in opts:
        text = (opt.text or "").strip().lower()
        if answer_lower in text or text in answer_lower:
            opt.click()
            return "ok_contains"

    # Index fallback
    for i, o in enumerate(options):
        if str(o).strip().lower() == answer_lower:
            if i < len(opts):
                opts[i].click()
                return f"ok_index_{i}"

    return "no_matching_option"


# ─── SUBMIT ─────────────────────────────────────────────────────────────


def _click_submit(driver):
    driver.execute_script("window.scrollTo(0, document.body.scrollHeight);")
    time.sleep(1)

    submitted = driver.execute_script("""
        const btns = document.querySelectorAll('button, [role="button"]');
        for (const b of btns) {
            const t = (b.innerText || b.textContent || '').trim().toLowerCase();
            if (t === 'submit' || t === 'trimite' || t === 'send') {
                b.click();
                return true;
            }
        }
        const allBtns = document.querySelectorAll('button');
        if (allBtns.length > 0) { allBtns[allBtns.length - 1].click(); return true; }
        return false;
    """)
    return submitted


# ─── MAIN ──────────────────────────────────────────────────────────────


def fill_google_form_with_llm(url: str) -> dict:
    driver = webdriver.Chrome()
    try:
        driver.get(url)
        time.sleep(3)

        WebDriverWait(driver, 10).until(
            EC.presence_of_element_located(
                (By.CSS_SELECTOR, "[role='radio'], [role='checkbox'], input[type='text'], textarea, select")
            )
        )
        time.sleep(1)

        debug_question(driver, 0)

        # 1. Extract
        print("Extracting questions...")
        questions = _extract_questions_js(driver)
        print(f"  Found {len(questions)} questions:")
        for q in questions:
            opts_str = f" options={q['options'][:4]}" if q.get('options') else ""
            print(f"    [{q['type']}] {q['question'][:50]}{opts_str}")

        if not questions:
            print("❌ No questions found.")
            return {}

        # 2. LLM
        print("\nCalling LLM...")
        answers = _call_llm(questions)
        # Get all question blocks once
        # Get blocks once, right before filling
        blocks = driver.find_elements(By.CSS_SELECTOR, 'div[jsmodel="CP1oW"]')
        print(f"Found {len(blocks)} blocks")  # should match question count

        for i, q in enumerate(questions):
            raw_answer = answers[q["question"]]
            answer = _normalize_answer_for_submission(raw_answer, q["type"])

            if i >= len(blocks):
                print(f"⚠ No block at index {i} for: {q['question'][:40]}")
                continue

            block = blocks[i]

            if q["type"] in ("choice", "dropdown", "linear_scale"):
                click_radio_or_select(driver, block, answer)
            elif q["type"] == "multiple_choice":
                for opt in answer:
                    click_checkbox(driver, block, opt)
            elif q["type"] in ("paragraph", "short_answer"):
                type_text(driver, block, answer)

                # 3. Fill non-dropdowns
        print("\nFilling form...")
        time.sleep(0.5)
        results = _fill_all_js(driver, questions, answers)

        # 4. Fill dropdowns (two-step)
        for i, r in enumerate(results):
            if r["status"] == "dropdown":
                answer = answers.get(questions[i]["question"], "")
                opts = questions[i].get("options", [])
                result = _fill_dropdown(driver, i, answer, opts)
                status = "✅" if result.startswith("ok_") else "⚠"
                print(f"  {status} [dropdown] {r['q'][:40]}: {result}")
                time.sleep(0.5)

        # 5. Report
        print("\nResults:")
        for r in results:
            if r["status"] == "dropdown":
                continue
            status = "✅" if r["status"] == "ok" else "⚠"
            print(f"  {status} {r['q'][:50]}: {r['status']}")

        # 6. Submit
        print("\nSubmitting...")
        time.sleep(1)
        _click_submit(driver)
        time.sleep(3)

        # Check for success
        success = driver.execute_script("""
            const alert = document.querySelector('[role="alert"], .freebirdFormviewerViewResponseConfirmationMessage');
            return alert ? alert.textContent.trim() : '';
        """)
        if success:
            print(f"✅ Submitted! {success}")
        else:
            print("⚠ May not have submitted. Screenshot saved.")
            #driver.save_screenshot("form_result.png")

        return answers
    finally:
        driver.quit()


if __name__ == "__main__":
    for i in range(COUNT_BOTS):
        result = fill_google_form_with_llm(GOOGLE_FORM_URL)
        if not result:
            break