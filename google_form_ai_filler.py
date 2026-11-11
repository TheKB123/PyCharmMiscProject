import requests
import json
import time
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC

GOOGLE_FORM_URL = "https://docs.google.com/forms/d/e/1FAIpQLSdaeBpNmqIRgATJ-q1uSWr4vZqB3zHehXfsO2A6Gg-CvIweNw/viewform"
LLM_API_URL = "http://localhost:1234/v1/chat/completions"
LLM_MODEL = "qwen3-4b-instruct-q4_K_M"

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

def _extract_questions_js(driver) -> list:
    js = """
    return (() => {
        const results = [];
        const blocks = document.querySelectorAll('div[jsmodel="CP1oW"]');

        for (const block of blocks) {
            const raw = block.getAttribute('data-params');
            if (!raw) continue;

            const qMatch = raw.match(/^\\%\\.@\\.\\[\\d+,"([^"]*)"/);
            if (!qMatch) continue;
            const question = qMatch[1].trim();
            if (!question) continue;

            const tMatch = raw.match(/^\\%\\.@\\.\\[\\d+,"[^"]*",null,(\\d+)/);
            if (!tMatch) continue;
            const typeNum = parseInt(tMatch[1]);

            const options = [];
            const optRegex = /"([^"]*)",null,null,null,false/g;
            let m;
            while ((m = optRegex.exec(raw)) !== null) {
                options.push(m[1]);
            }

            const roleRadios = block.querySelectorAll('[role="radio"]').length;
            let type;
            switch (typeNum) {
                case 1:  type = 'paragraph'; break;
                case 2:  type = 'choice'; break;
                case 3:  type = 'multiple_choice'; break;
                case 4:  type = 'dropdown'; break;
                case 5:  type = (roleRadios > 1) ? 'linear_scale' : 'short_answer'; break;
                default: type = 'unknown';
            }

            results.push({question: question, type: type, options: options});
        }
        return results;
    })();
    """
    return driver.execute_script(js)


# ─── LLM ───────────────────────────────────────────────────────────────────────

def _call_llm(questions: list) -> dict:
    q_lines = []
    for i, q in enumerate(questions, 1):
        line = f"{i}. [{q['type']}] {q['question']}"
        if q.get("options") and q["type"] in ("choice", "linear_scale", "dropdown"):
            line += f"\n   MUST choose EXACTLY one from: {json.dumps(q['options'], ensure_ascii=False)}"
        elif q.get("options") and q["type"] == "multiple_choice":
            line += f"\n   Choose one or more from: {json.dumps(q['options'], ensure_ascii=False)} (comma-separated)"
        elif q["type"] == "paragraph":
            line += "\n   Write a short 1-2 sentence realistic answer."
        elif q["type"] == "short_answer":
            line += "\n   Write a brief 1-word or short-phrase answer."
        q_lines.append(line)

    prompt = (
        "Fill this Google Form. Respond ONLY as JSON: {\"question text\": \"answer\"}\n"
        "Rules:\n"
        "- If 'MUST choose from' is listed, pick exactly one. Do NOT invent.\n"
        "- If no options listed, write a natural realistic answer.\n\n"
        + "\n".join(q_lines)
    )

    properties = {}
    for q in questions:
        if q.get("options") and q["type"] in ("choice", "linear_scale", "dropdown"):
            properties[q["question"]] = {"type": "string", "enum": q["options"]}
        else:
            properties[q["question"]] = {"type": "string"}

    payload = {
        "model": LLM_MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0,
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

    text = resp.json()["choices"][0]["message"]["content"].strip()
    if "```" in text:
        text = text.split("```")[1]
        if text.startswith("json"):
            text = text[4:]
    return json.loads(text)


# ─── FILL (non-dropdown) ───────────────────────────────────────────────────────

def _fill_all_js(driver, questions: list, answers: dict) -> list:
    js = """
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
                            .replace(/[\\u0300-\\u036f]/g, '')
                            .trim()
                            .toLowerCase()
                            .replace(/\\s+/g, ' ');
                    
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

                        if (q.type === 'linear_scale') {
                            const m = answer.match(/\\d+/);
                            const target = m ? parseInt(m[0]) : 1;
                            let done = false;
                            for (const item of items) {
                                const t = (item.textContent || '').trim();
                                if (t === String(target)) { item.click(); done = true; break; }
                            }
                            if (!done && target >= 1 && target <= items.length) {
                                items[target - 1].click();
                            } else if (!done && items.length > 0) {
                                items[0].click();
                            }
                        } else {
                            const a = answer.toLowerCase().trim();
                            let done = false;
                            for (const item of items) {
                                const t = (item.textContent || '').trim().toLowerCase();
                                if (t === a || t.includes(a) || a.includes(t)) {
                                    item.click(); done = true; break;
                                }
                            }
                            if (!done && items.length > 0) { items[0].click(); }
                        }
                        results.push({q: q.question, status: 'ok'});
                        break;
                    }
                    case 'multiple_choice': {
                        let items = block.querySelectorAll('[role="checkbox"]');
                        if (items.length === 0) items = block.querySelectorAll('input[type="checkbox"]');
                        if (items.length === 0) items = block.querySelectorAll('label');
                        if (items.length === 0) { results.push({q: q.question, status: 'no_options'}); break; }

                        const ansList = answer.split(',').map(a => a.trim().toLowerCase());
                        let matched = 0;
                        for (const item of items) {
                            const t = (item.textContent || '').trim().toLowerCase();
                            for (const a of ansList) {
                                if (t === a || t.includes(a) || a.includes(t)) {
                                    item.click();
                                    matched++;
                                    break;
                                }
                            }
                        }
                        if (matched === 0 && items.length > 0) { items[0].click(); }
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


# ─── FILL (dropdown, two-step) ─────────────────────────────────────────────────

def _fill_dropdown(driver, block_index: int, answer: str, options: list) -> str:
    # Step 1: Open the dropdown
    open_result = driver.execute_script("""
        return (() => {
            const blocks = document.querySelectorAll('div[jsmodel="CP1oW"]');
            const block = blocks[arguments[0]];
            if (!block) return 'no_block';
            block.scrollIntoView({block: 'center'});
            let trigger = block.querySelector('[role="listbox"]');
            if (!trigger) trigger = block.querySelector('div[tabindex="0"]');
            if (!trigger) return 'no_trigger';
            trigger.click();
            return 'opened';
        })();
    """, block_index)

    if open_result != 'opened':
        return open_result

    # Step 2: Wait for options, then click the matching one
    try:
        WebDriverWait(driver, 5).until(
            lambda d: len(d.find_elements(By.CSS_SELECTOR, '[role="option"]')) > 0
        )
    except Exception:
        return "options_never_appeared"

    opts = driver.find_elements(By.CSS_SELECTOR, '[role="option"]')
    answer_lower = answer.lower().strip()

    # Exact match
    for opt in opts:
        if opt.text.strip().lower() == answer_lower:
            opt.click()
            return "ok_exact"

    # Contains match
    for opt in opts:
        t = opt.text.strip().lower()
        if answer_lower in t or t in answer_lower:
            opt.click()
            return "ok_contains"

    # Index-based fallback
    for i, o in enumerate(options):
        if o.lower().strip() == answer_lower:
            if i < len(opts):
                opts[i].click()
            return f"ok_index_{i}"

    if opts:
        opts[0].click()
        return "fallback_first"
    return "no_options"


# ─── SUBMIT ────────────────────────────────────────────────────────────────────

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


# ─── MAIN ──────────────────────────────────────────────────────────────────────

def fill_google_form_with_llm(url: str) -> dict:
    driver = webdriver.Chrome()
    try:
        driver.get(url)
        time.sleep(3)
        WebDriverWait(driver, 15).until(
            EC.presence_of_element_located((By.CSS_SELECTOR, "div[jsmodel='CP1oW']"))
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
        for q, a in answers.items():
            print(f"  {q[:50]}: {a}")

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
            driver.save_screenshot("form_result.png")

        return answers
    finally:
        driver.quit()


if __name__ == "__main__":
    result = fill_google_form_with_llm(GOOGLE_FORM_URL)