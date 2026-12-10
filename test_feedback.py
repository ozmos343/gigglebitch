"""feedback endpoints: POST /feedback (public) + GET /feedback (session-gated).

usage:  .venv/bin/python test_feedback.py [base_url]
defaults: http://127.0.0.1:8000. needs the server running (./run_api.sh).
exit 0 on all pass, 1 on any failure. prints one line per check.
"""
import json
import os
import sys

import httpx

_argv = sys.argv[1:] if __name__ == "__main__" else []
BASE = os.environ.get("GIGGLE_API_BASE") or (_argv[0] if _argv else "http://127.0.0.1:8000")

passed = 0
failed = []


def check(name, ok, extra=""):
    global passed
    if ok:
        passed += 1
        print(f"pass  {name}  {extra}")
    else:
        failed.append(name)
        print(f"FAIL  {name}  {extra}")


# trust_env=False: localhost api calls must not go via any proxy
# from the environment (httpx chokes on the sandbox proxy vars).
c = httpx.Client(base_url=BASE, timeout=10, trust_env=False)

# 1. a normal send works, no token, and echoes an id
r = c.post("/feedback", json={"message": "test feedback: the scanlines sing",
                              "name": "tester", "contact": "@tester"})
check("POST /feedback 200, no token", r.status_code == 200, str(r.status_code))
try:
    body = r.json()
except Exception:
    body = {}
check("POST /feedback returns ok + id", body.get("ok") is True and isinstance(body.get("id"), int), str(body)[:120])

# 2. empty message is a 400, not a stored row
r = c.post("/feedback", json={"message": "   "})
check("empty message -> 400", r.status_code == 400, str(r.status_code))

# 3. over-long message is a 400
r = c.post("/feedback", json={"message": "x" * 5001})
check("over-long message -> 400", r.status_code == 400, str(r.status_code))

# 4. missing message field is a 422 (pydantic), not a 500
r = c.post("/feedback", json={"name": "no message here"})
check("missing message -> 422", r.status_code == 422, str(r.status_code))

# 5. the read side needs a session: no token -> 401
r = c.get("/feedback")
check("GET /feedback without a session -> 401", r.status_code == 401, str(r.status_code))

# 6. a bogus session token -> 401, not a leak
r = c.get("/feedback", headers={"Authorization": "Bearer nonsense-token"})
check("GET /feedback with a bogus token -> 401", r.status_code == 401, str(r.status_code))

# 7. rate limit: 5 per ip per 10 min. one send already went through
# above, so 4 more are allowed and the 5th past the cap is a 429.
statuses = []
for i in range(5):
    rr = c.post("/feedback", json={"message": f"rate test {i}"})
    statuses.append(rr.status_code)
check("rate limit allows up to the cap then 429s",
      statuses.count(200) == 4 and statuses.count(429) == 1, str(statuses))

# 8. the routes are listed
r = c.get("/")
routes = r.json().get("routes", []) if r.status_code == 200 else []
check("GET / lists POST /feedback + GET /feedback",
      any("POST /feedback" in x for x in routes) and any("GET /feedback" in x for x in routes))

print(f"\n{passed} passed, {len(failed)} failed: {failed}")
sys.exit(1 if failed else 0)
