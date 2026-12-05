"""verify the gigglebitch dsl — api half: POST /dsl/validate.

parser/converter/registry checks live in test_dsl_v2.py in the
gigglebitch-core repo. this file runs only the /dsl/validate checks
against a running server (base_url arg, skipped when no server
answers).

usage:  PYTHONHASHSEED=0 .venv/bin/python test_api_dsl_v2.py [base_url]
defaults: http://127.0.0.1:8000. exit 0 on all pass, 1 on any failure.
"""

import sys

import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"

failures = []


def check(name, ok, detail=""):
    print(f"{'pass' if ok else 'FAIL'}  {name}  {detail}")
    if not ok:
        failures.append(name)


def main():
    # ---- POST /dsl/validate, when a server answers ----
    try:
        c = httpx.Client(base_url=BASE, timeout=30, trust_env=False)
        c.get("/health").raise_for_status()
        server_up = True
    except Exception:
        server_up = False
        print("skip  /dsl/validate checks (no server on " + BASE + ")")
    if server_up:
        r = c.post("/dsl/validate", json={
            "dsl": "layer channel_shift amount 3% fade screen 80%\nlayer scanline bands 12 fade normal\n",
            "seed": 343})
        body = r.json()
        check("/dsl/validate accepts a good dsl",
              r.status_code == 200 and body.get("valid") is True and body.get("layers") == 2,
              r.text[:200])
        check("/dsl/validate normalizes (values as written)",
              body.get("normalized", "").startswith("layer channel_shift amount 3% fade screen 80%"),
              body.get("normalized", "")[:120])
        r = c.post("/dsl/validate", json={
            "dsl": "layer scnaline bands 12 fade normal\nlayer scanline bandz 4 fade normal\n",
            "seed": 343})
        body = r.json()
        check("/dsl/validate rejects with every error, dsl:line:col",
              r.status_code == 200 and body.get("valid") is False
              and len(body.get("errors", [])) == 2
              and body["errors"][0].startswith("dsl:1:")
              and body["errors"][1].startswith("dsl:2:"),
              r.text[:300])
        r = c.post("/dsl/validate", json={"dsl": "use preset vhs_ghost\n", "seed": 343})
        check("/dsl/validate resolves use preset",
              r.status_code == 200 and r.json().get("valid") is True, r.text[:200])
        r = c.get("/builder/primitives")
        reg2 = r.json()
        check("/builder/primitives carries keywords + new dsl_syntax",
              r.status_code == 200 and "keywords" in reg2
              and "layer <effect>" in reg2.get("dsl_syntax", ""), "")

    print()
    if failures:
        print(f"{len(failures)} FAILURES: {failures}")
        raise SystemExit(1)
    print("all checks passed")


if __name__ == "__main__":
    main()
