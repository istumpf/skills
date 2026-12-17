#!/usr/bin/env python3
"""Snapshot CI and review state for PRs, or wait until it settles.

For each PR prints its head, check states, the human review decision, and
whether each named reviewer has reviewed the current head, and the feedback
collect_feedback.py counts as unhandled. Comments carrying an
`ai-review-data:v1` JSON block also show their verdict and findings. With
--wait it polls on one deadline, prints a line whenever a PR's state changes,
and stops once every check is terminal and every named reviewer is current:
exit 0 when no person's feedback is left unhandled, 9 when some is, or 8 at the
deadline. Needs `gh` (authenticated).
"""

import argparse
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import time

AI_REVIEW_MARKER = "ai-review-data:v1"
PENDING = {"PENDING", "QUEUED", "IN_PROGRESS", "EXPECTED", "WAITING", "REQUESTED", ""}
PR_FIELDS = "number,url,headRefName,baseRefName,headRefOid,state,title,reviewDecision,statusCheckRollup"
TIMEOUT_EXIT = 8
FEEDBACK_EXIT = 9


def run(args):
    return subprocess.check_output(args, text=True).strip()


def gh_json(args):
    return json.loads(run(["gh", *args]) or "null")


def repo_args(repo):
    return ["-R", repo] if repo else []


def check_state(check):
    """CheckRun uses status/conclusion; StatusContext uses state."""
    if check.get("__typename") == "StatusContext" or "context" in check:
        return (check.get("state") or "PENDING").upper()
    if (check.get("status") or "").upper() not in ("", "COMPLETED"):
        return "PENDING"
    return (check.get("conclusion") or "PENDING").upper()


def summarize_checks(rollup):
    counts, failing, pending = {}, [], []
    for check in rollup or []:
        state = check_state(check)
        counts[state] = counts.get(state, 0) + 1
        name = check.get("name") or check.get("context") or "?"
        if state in PENDING:
            pending.append(name)
        elif state in ("FAILURE", "ERROR", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED", "STARTUP_FAILURE"):
            failing.append(name)
    return {"counts": dict(sorted(counts.items())), "failing": sorted(set(failing)), "pending": sorted(set(pending))}


def ai_review(bodies, head):
    """Latest `ai-review-data:v1` block among comment bodies, with staleness against `head`."""
    for body in reversed(bodies):
        if AI_REVIEW_MARKER not in body:
            continue
        try:
            data = json.loads(body.split(AI_REVIEW_MARKER, 1)[1].split("-->", 1)[0])
        except (ValueError, IndexError):
            continue
        sha = data.get("commitSha") or ""
        return {"verdict": (data.get("verdict") or {}).get("overall"), "commit": sha[:7],
                "current": bool(sha) and (head.startswith(sha) or sha.startswith(head)),
                "findings": [{"severity": f.get("severity"), "title": f.get("title"), "file": f.get("file"),
                              "lines": f.get("line_range"), "detail": f.get("description")}
                             for f in data.get("findings") or []]}
    return None


def reviewer_current(login, head, head_time, reviews, comments, ai):
    """A reviewer is current when it reviewed the head commit or commented after the head was committed."""
    if any((r.get("user") or {}).get("login") == login and r.get("commit_id") == head for r in reviews):
        return True
    own = [c for c in comments if (c.get("user") or {}).get("login") == login]
    if ai is not None and any(AI_REVIEW_MARKER in (c.get("body") or "") for c in own):
        return ai["current"]
    return any((c.get("updated_at") or c.get("created_at") or "") >= head_time for c in own)


def collector():
    """collect_feedback.py from this directory, which decides what counts as handled."""
    here = Path(__file__).resolve().parent / "collect_feedback.py"
    spec = importlib.util.spec_from_file_location("collect_feedback", here)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def feedback_state(items):
    """Unhandled items split by author kind. A person's comment needs an answer; a bot's summary usually does not."""
    people = [{"source": i["source"], "author": i["author"], "url": i["url"]} for i in items if not i.get("bot")]
    return {"people": people, "bots": sum(1 for i in items if i.get("bot"))}


def snapshot(pr, repo, reviewers):
    """State of one PR. `pr` holds PR_FIELDS from `gh pr view/list`."""
    full = repo or pr["url"].split("github.com/", 1)[1].split("/pull/", 1)[0]
    head = pr["headRefOid"]
    comments = gh_json(["api", "--paginate", "--slurp", f"repos/{full}/issues/{pr['number']}/comments"])
    comments = [c for page in comments for c in page]
    reviews = gh_json(["api", "--paginate", "--slurp", f"repos/{full}/pulls/{pr['number']}/reviews"])
    reviews = [r for page in reviews for r in page]
    head_time = gh_json(["api", f"repos/{full}/commits/{head}", "--jq", "{d: .commit.committer.date}"])["d"]
    ai = ai_review([c.get("body") or "" for c in comments], head)
    owner, name = full.split("/")
    feedback = collector()
    items = feedback.feedback_items(pr, feedback.fetch_pr(owner, name, pr["number"]))
    return {"number": pr["number"], "url": pr["url"], "state": pr["state"], "head": head[:7],
            "review_decision": pr.get("reviewDecision") or None,
            "checks": summarize_checks(pr.get("statusCheckRollup")),
            "reviewers": {login: reviewer_current(login, head, head_time, reviews, comments, ai) for login in reviewers},
            "ai_review": ai, "feedback": feedback_state(items)}


def settled(state):
    return state["state"] != "OPEN" or (not state["checks"]["pending"] and all(state["reviewers"].values()))


def line(state):
    checks = state["checks"]
    parts = [f"#{state['number']} {state['state']} head={state['head']}",
             "checks " + (",".join(f"{k}={v}" for k, v in checks["counts"].items()) or "none")]
    if checks["failing"]:
        parts.append("failing: " + "; ".join(checks["failing"]))
    if checks["pending"]:
        parts.append("pending: " + "; ".join(checks["pending"]))
    parts.append(f"review={state['review_decision']}")
    parts += [f"{login}={'current' if ok else 'waiting'}" for login, ok in state["reviewers"].items()]
    feedback = state["feedback"]
    if feedback["people"] or feedback["bots"]:
        parts.append(f"unhandled: {len(feedback['people'])} from people, {feedback['bots']} from bots")
    ai = state["ai_review"]
    if ai:
        parts.append(f"ai={ai['verdict']}@{ai['commit']}" + ("" if ai["current"] else " (stale)"))
    return " | ".join(parts)


def report(state):
    lines = [line(state)]
    lines += [f"    - {f['source']} by {f['author']}: {f['url']}" for f in state["feedback"]["people"]]
    for f in (state["ai_review"] or {}).get("findings", []):
        where = f"{(f['file'] or '').split('/')[-1]}:{f['lines']}" if f["file"] else ""
        lines.append(f"    - {f['severity']}: {f['title']} [{where}] {f['detail'] or ''}".rstrip())
    return "\n".join(lines)


def load_prs(targets, repo, stack):
    if stack:
        prs = gh_json(["pr", "list", *repo_args(repo), "--state", "open", "--limit", "200", "--json", PR_FIELDS])
        return collector().build_stack(prs, targets[0])
    return [gh_json(["pr", "view", t, *repo_args(repo), "--json", PR_FIELDS]) for t in targets]


def main(argv=None, clock=time.monotonic, sleep=time.sleep, out=print):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("targets", nargs="*", help="PR numbers, URLs or head branches; defaults to the current branch")
    parser.add_argument("-R", "--repo", help="OWNER/REPO when not the current repository")
    parser.add_argument("--stack", action="store_true", help="expand the first target to its whole stack")
    parser.add_argument("--reviewer", action="append", default=[],
                        help="login whose review must cover the head (repeatable)")
    parser.add_argument("--wait", action="store_true", help="poll until checks finish and reviewers are current")
    parser.add_argument("--timeout", type=int, default=600, help="--wait deadline in seconds (default 600)")
    parser.add_argument("--interval", type=int, default=45, help="--wait poll interval in seconds (default 45)")
    parser.add_argument("--json", action="store_true", help="print JSON instead of lines")
    args = parser.parse_args(argv)
    targets = args.targets or [run(["git", "branch", "--show-current"])]
    deadline = clock() + args.timeout
    last = {}
    while True:
        states = [snapshot(pr, args.repo, args.reviewer) for pr in load_prs(targets, args.repo, args.stack)]
        if not args.wait:
            out(json.dumps(states, indent=2) if args.json else "\n".join(report(s) for s in states))
            return 0
        for state in states:
            text = line(state)
            if last.get(state["number"]) != text:
                last[state["number"]] = text
                out(text)
        done = all(settled(s) for s in states)
        if done or clock() >= deadline:
            out(("SETTLED" if done else "TIMEOUT") + ": " + "; ".join(
                f"#{s['number']} {'ok' if settled(s) else 'waiting'}" for s in states))
            if not done:
                return TIMEOUT_EXIT
            for state in states:
                for f in (state["ai_review"] or {}).get("findings", []):
                    out(f"    #{state['number']} {f['severity']}: {f['title']}")
            # Checks finishing says nothing about reviews: a person may have commented while they ran.
            unhandled = [(s["number"], f) for s in states if s["state"] == "OPEN" for f in s["feedback"]["people"]]
            for number, f in unhandled:
                out(f"FEEDBACK: #{number} {f['source']} by {f['author']}: {f['url']}")
            return FEEDBACK_EXIT if unhandled else 0
        sleep(min(args.interval, max(0, deadline - clock())))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, subprocess.CalledProcessError) as error:
        sys.exit(f"pr_status: {error}")
