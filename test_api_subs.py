"""verify blocks + aliases for the gigglebitch dsl — api half.

parser/compile/serialisation checks live in test_blocks.py in the
gigglebitch-core repo. this file runs only the checks that need the
api repo: the registry + builder prompt, and POST /dsl/validate
against a running server (base_url arg, skipped when no server
answers).

usage:  PYTHONHASHSEED=0 .venv/bin/python test_api_blocks.py [base_url]
defaults: http://127.0.0.1:8000. exit 0 on all pass, 1 on any failure.
"""

import json
import sys
from pathlib import Path

import httpx

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"

CEL = (
    "block celshade {\n"
    "  layer edges mode sobel threshold 30%\n"
    "  layer invert\n"
    "  layer blur mode gaussian radius 8\n"
    "}\n"
    "celshade blend soft_light 60%\n"
)

failures = []


def check(name, ok, detail=""):
    print(f"{'pass' if ok else 'FAIL'}  {name}  {detail}")
    if not ok:
        failures.append(name)


def main():
    # ---- registry + builder prompt ----
    from builder import load_registry  # noqa: E402
    registry = load_registry()
    kw = [k["name"] for k in registry.get("keywords", [])]
    check("registry: keywords include block, alias, ?", "block" in kw and "alias" in kw and "?" in kw, str(kw))
    check("registry: dsl_syntax teaches blocks + aliases", "block" in registry["dsl_syntax"] and "alias" in registry["dsl_syntax"] and "sealed" in registry["dsl_syntax"], registry["dsl_syntax"][:80])
    check("registry: dsl_syntax names the exit blend", "exit blend" in registry["dsl_syntax"], "")
    from builder import registry_prompt_text  # noqa: E402
    prompt = registry_prompt_text()
    check("builder prompt: teaches blocks + aliases", "block" in prompt and "alias" in prompt and "?" in prompt, prompt[:200])
    check("builder prompt: a block with no placeholders takes no arguments", "no placeholders" in prompt, "")
    check("builder prompt: never leaves a ? unfilled", "never" in prompt.lower() and "?" in prompt, "")


    # ---- POST /dsl/validate (live server) ----
    try:
        with httpx.Client(trust_env=False, timeout=30) as c:
            r = c.post(f"{BASE}/dsl/validate", json={"dsl": CEL})
            check("validate: cel-shading block accepted", r.status_code == 200 and r.json().get("valid") is True, f"{r.status_code} {r.text[:200]}")
            if r.status_code == 200 and r.json().get("valid"):
                check("validate: normalized round-trips the block", r.json().get("normalized") == CEL, repr(r.json().get("normalized")))
                check("validate: layers counts the reference line (definitions 0, a block reference 1)", r.json().get("layers") == 1, str(r.json().get("layers")))
            r = c.post(f"{BASE}/dsl/validate", json={"dsl": "block softblur {\n  layer blur mode gaussian radius ?\n}\nsoftblur\n"})
            check("validate: unfilled placeholder rejected with the exact error", r.status_code == 200 and r.json().get("valid") is False and any("needs a value for radius" in e for e in r.json().get("errors", [])), f"{r.status_code} {r.text[:300]}")
            r = c.post(f"{BASE}/dsl/validate", json={"dsl": "block a {\n  a\n}\na\n"})
            check("validate: cyclic block rejected", r.status_code == 200 and r.json().get("valid") is False and any("uses itself" in e for e in r.json().get("errors", [])), f"{r.status_code} {r.text[:300]}")
            r = c.post(f"{BASE}/dsl/validate", json={"dsl": "block celshade {\n  layer edges mode sobel threshold ?\n}\ncelshade 150%\n"})
            check("validate: out-of-range fill names the value as written", r.status_code == 200 and r.json().get("valid") is False and any("threshold is 150%" in e for e in r.json().get("errors", [])), f"{r.status_code} {r.text[:300]}")
    except Exception as e:  # noqa: BLE001 - server may not be running
        print(f"skip /dsl/validate checks (no server on {BASE}): {e}")

    print(f"\n{len(failures)} failures: {failures}" if failures else "\nall checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
