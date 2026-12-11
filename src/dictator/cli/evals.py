"""Small repeatable, model-backed checks with synthetic inputs and isolated conversation IDs."""
import json
import secrets
import sqlite3
import time
from contextlib import closing

CASES = {
    "arithmetic": ("Reply with just the integer. What is 17 multiplied by 9?", "153"),
    "retention": (("Remember this sample label for the next message: VIOLET-42. Reply OK.",
                   "Reply with just the sample label I gave you."), "VIOLET-42"),
    "availability": ("Sample shifts in UTC: Ana 09–14, Bo 11–15, Cy 10–13. Return only their common interval "
                     "as HH:MM-HH:MM.", "11:00-13:00"),
    "allocation": ("A sample team has a budget of 100 points. Dev receives 45 and design receives 28. "
                   "Reply with just the remainder.", "27"),
    "order": ("Sort sample delivery IDs R9, R2 and R5 by numeric suffix. Reply only with comma-separated IDs "
              "without spaces.", "R2,R5,R9"),
    "extract": ("From the synthetic record 'name Acme / ref X-54 / stage pending', return just the reference.", "X-54"),
}
SUITES = {"quick": ("arithmetic", "retention"), "team": ("availability", "allocation"), "work": ("order", "extract"),
          "cases": tuple(CASES), "default": tuple(CASES)}


def check(api, key):
    prompt, expected = CASES[key]
    chat = "-77777" + str(time.time_ns()) + str(secrets.randbelow(1000))
    started = time.monotonic()
    answer, error = "", ""
    for message in (prompt if isinstance(prompt, tuple) else (prompt,)):
        answer = ""
        for line in api.stream("/v1/message", {"chat": chat, "text": message, "stream": True}):
            if "reply" in line:
                answer = str(line["reply"] or "")
            elif line.get("error"):
                error = str(line["error"])
            elif line.get("stopped"):
                error = "stopped"
        if error:
            break
    return {"case": key, "passed": not error and answer.strip() == expected, "error": error,
            "seconds": round(time.monotonic() - started, 2)}


def save_comparison(path, key, report):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY, suite TEXT, result TEXT)")
        previous = db.execute("SELECT result FROM runs WHERE suite=? ORDER BY id DESC LIMIT 1", (key,)).fetchone()
        db.execute("INSERT INTO runs(suite,result) VALUES(?,?)", (key, json.dumps(report)))
    old = {r["case"]: r for r in json.loads(previous[0])} if previous else {}
    return {r["case"]: ("passed" if r["passed"] else "failed") for r in report if r["case"] in old
            and r["passed"] != old[r["case"]]["passed"]}


def command(args):
    from ..core.paths import Paths
    from .client import ApiClient

    if args.list:
        print(json.dumps(SUITES, indent=2))
        return 0
    selected = (args.case,) if args.case else SUITES[args.suite]
    api = ApiClient()
    results = [check(api, name) for name in selected]
    key = args.case or args.suite
    changes = save_comparison(Paths.default().ensure().state_file("evals.sqlite"), key, results)
    if args.json:
        print(json.dumps({"suite": key, "results": results, "changes": changes}, indent=2))
    else:
        for item in results:
            name = item["case"]
            print(f"{name}: {'PASS' if item['passed'] else 'FAIL'} ({item['seconds']} s)"
                  + (f" · {item['error']}" if item["error"] else "")
                  + (" · changed since last run" if name in changes else ""))
    return int(not all(item["passed"] for item in results))
