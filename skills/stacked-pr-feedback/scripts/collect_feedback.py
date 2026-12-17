#!/usr/bin/env python3
"""Collect unhandled feedback for a stacked PR chain as JSON.

Rebuilds all state from GitHub and local Git on every run: the stack comes from
PR base/head links, and handled feedback is recognized by resolved threads or
by replies carrying MARKER. Needs `gh` (authenticated) and the stack's branches
fetched locally for owner attribution.
"""

import argparse
import json
from pathlib import Path
import subprocess
import sys

MARKER = "<!-- stacked-pr-feedback -->"
PR_FIELDS = "number,url,headRefName,baseRefName,headRefOid,state,title"
QUERY = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      reviews(first: 100) {
        totalCount
        nodes { id state body url submittedAt lastEditedAt author { login __typename } }
      }
      comments(first: 100) {
        totalCount
        nodes { id databaseId body url createdAt lastEditedAt author { login __typename } }
      }
      reviewThreads(first: 100) {
        totalCount
        nodes {
          id isResolved isOutdated path line originalLine
          comments(first: 50) {
            nodes { id databaseId body url createdAt lastEditedAt author { login __typename } }
          }
        }
      }
    }
  }
}
"""


def run(args, cwd=None):
    return subprocess.check_output(args, cwd=cwd, text=True).strip()


def gh_json(args, cwd=None):
    return json.loads(run(["gh", *args], cwd))


def build_stack(prs, start):
    """Return the chain of PRs containing `start`, ordered from trunk upward."""
    by_head = {pr["headRefName"]: pr for pr in prs}
    by_base = {}
    for pr in prs:
        by_base.setdefault(pr["baseRefName"], []).append(pr)
    current = next((pr for pr in prs if start in (str(pr["number"]), pr["headRefName"], pr["url"])), None)
    if current is None:
        raise ValueError(f"No open PR matches {start!r}")
    chain = [current]
    while chain[0]["baseRefName"] in by_head:
        chain.insert(0, by_head[chain[0]["baseRefName"]])
    while True:
        children = by_base.get(chain[-1]["headRefName"], [])
        if len(children) != 1:
            # Zero children ends the stack; several mean a branching tree the caller must choose from.
            if len(children) > 1:
                raise ValueError("Stack branches above #%d: %s" % (
                    chain[-1]["number"], ", ".join("#%d" % c["number"] for c in children)))
            return chain
        chain.append(children[0])


def author(node):
    return (node.get("author") or {}).get("login", "ghost")


def is_bot(node):
    """Apps post as Bot accounts; REST-style logins end in [bot]."""
    who = node.get("author") or {}
    return who.get("__typename") == "Bot" or who.get("login", "").endswith("[bot]")


def touched_at(node):
    """When a comment last changed: its edit time, else its creation time."""
    return max(node["createdAt"], node.get("lastEditedAt") or "")


def handled_comment_urls(nodes):
    """Map URLs our top-level replies answered (`in-reply-to: <url>`) to our latest such reply."""
    urls = {}
    for node in nodes:
        if MARKER in node["body"]:
            for line in node["body"].splitlines():
                if line.startswith("in-reply-to: "):
                    url = line.split(" ", 1)[1].strip()
                    if url not in urls or touched_at(node) > urls[url]["at"]:
                        urls[url] = {"at": touched_at(node), "id": node.get("databaseId")}
    return urls


def edited_after(node, replied_at):
    """True when the author changed the body after our reply, so the reply no longer covers it."""
    return bool(replied_at) and (node.get("lastEditedAt") or "") > replied_at


def feedback_items(pr, data):
    items = []
    replies = data["comments"]["nodes"]
    answered = handled_comment_urls(replies)
    for thread in data["reviewThreads"]["nodes"]:
        comments = thread["comments"]["nodes"]
        if thread["isResolved"] or not comments:
            continue
        replied_at = max((touched_at(c) for c in comments if MARKER in c["body"]), default=None)
        edited = any(edited_after(c, replied_at) for c in comments if MARKER not in c["body"])
        if MARKER in comments[-1]["body"] and not edited:
            continue
        items.append({
            "id": thread["id"], "pr": pr["number"], "source": "thread",
            "author": author(comments[0]), "bot": is_bot(comments[0]), "url": comments[0]["url"],
            "reply_to": comments[0]["databaseId"],
            "path": thread["path"], "line": thread["line"] or thread["originalLine"],
            "outdated": thread["isOutdated"], "edited": edited,
            "comments": [{"author": author(c), "body": c["body"]} for c in comments],
        })
    for review in data["reviews"]["nodes"]:
        reply = answered.get(review["url"])
        edited = edited_after(review, reply and reply["at"])
        if review["body"].strip() and MARKER not in review["body"] and (not reply or edited):
            items.append({"id": review["id"], "pr": pr["number"], "source": "review",
                          "author": author(review), "bot": is_bot(review), "url": review["url"],
                          "state": review["state"],
                          "edited": edited, "our_reply": reply and reply["id"],
                          "comments": [{"author": author(review), "body": review["body"]}]})
    for comment in replies:
        reply = answered.get(comment["url"])
        edited = edited_after(comment, reply and reply["at"])
        if MARKER not in comment["body"] and (not reply or edited):
            items.append({"id": comment["id"], "pr": pr["number"], "source": "comment",
                          "author": author(comment), "bot": is_bot(comment), "url": comment["url"],
                          "edited": edited, "our_reply": reply and reply["id"],
                          "comments": [{"author": author(comment), "body": comment["body"]}]})
    return items


def truncated(data):
    return [key for key in ("reviews", "comments", "reviewThreads")
            if data[key]["totalCount"] > len(data[key]["nodes"])]


def fetch_pr(owner, name, number, cwd=None):
    """Reviews, conversation comments and review threads of one PR."""
    data = gh_json(["api", "graphql", "-f", "query=" + QUERY, "-F", "owner=" + owner,
                    "-F", "name=" + name, "-F", "number=%d" % number], cwd)
    return data["data"]["repository"]["pullRequest"]


def owner_pr(stack, path, line, ref, cwd=None):
    """Lowest PR whose own commits introduced `path:line` at `ref`, or None if it predates the stack."""
    if not path or not line:
        return None
    try:
        blame = run(["git", "blame", "--porcelain", "-L", f"{line},{line}", ref, "--", path], cwd)
    except subprocess.CalledProcessError:
        return None
    commit = blame.split()[0]
    for pr in stack:
        inside_head = subprocess.run(["git", "merge-base", "--is-ancestor", commit, pr["headRefOid"]],
                                     cwd=cwd).returncode == 0
        inside_base = subprocess.run(["git", "merge-base", "--is-ancestor", commit, "origin/" + pr["baseRefName"]],
                                     cwd=cwd).returncode == 0
        if inside_head and not inside_base:
            return pr["number"]
    return None


def needs_sync(stack, merged):
    """The bottom PR targets a branch whose PR already merged: retarget and rebase it."""
    merged_heads = {pr["headRefName"]: pr["number"] for pr in merged}
    base = stack[0]["baseRefName"]
    return {"pr": stack[0]["number"], "merged_parent": merged_heads[base]} if base in merged_heads else None


def collect(start, local=None, cwd=None):
    info = gh_json(["repo", "view", "--json", "nameWithOwner,defaultBranchRef"], cwd)
    repo = info["nameWithOwner"]
    owner, name = repo.split("/")
    prs = gh_json(["pr", "list", "--state", "open", "--limit", "200", "--json", PR_FIELDS], cwd)
    merged = gh_json(["pr", "list", "--state", "merged", "--limit", "50", "--json", PR_FIELDS], cwd)
    if not any(start in (str(pr["number"]), pr["headRefName"], pr["url"]) for pr in prs):
        done = next((pr for pr in merged if start in (str(pr["number"]), pr["headRefName"], pr["url"])), None)
        if done:
            # The whole stack up to `start` has merged: nothing left to handle.
            return {"repository": repo, "trunk": info["defaultBranchRef"]["name"], "stack": [],
                    "merged": done["number"], "sync": None, "items": [], "warnings": []}
    stack = build_stack(prs, start)
    items, warnings = [], []
    for pr in stack:
        data = fetch_pr(owner, name, pr["number"], cwd)
        for key in truncated(data):
            warnings.append("#%d has more %s than fetched; check the PR page" % (pr["number"], key))
        items.extend(feedback_items(pr, data))
    if local:
        for finding in json.loads(Path(local).read_text()):
            items.append({"source": "local", **finding})
    heads = {pr["number"]: pr["headRefOid"] for pr in stack}
    for item in items:
        if item.get("path") and item.get("pr") in heads:
            item["owner_pr"] = owner_pr(stack, item["path"], item.get("line"), heads[item["pr"]], cwd)
    return {
        "repository": repo,
        "trunk": info["defaultBranchRef"]["name"],
        "stack": [{k: pr[k] for k in ("number", "url", "headRefName", "baseRefName", "headRefOid")}
                  for pr in stack],
        "merged": None,
        "sync": needs_sync(stack, merged),
        "items": items,
        "warnings": warnings,
    }


def first_line(item):
    body = next((c["body"] for c in item.get("comments", []) if c["body"].strip()), item.get("body", ""))
    text = " ".join(body.split())
    return text[:160] + ("..." if len(text) > 160 else "")


def summary(result):
    """One line per unhandled item, for reading without the full JSON."""
    lines = ["stack: " + " <- ".join("#%d" % pr["number"] for pr in result["stack"]) if result["stack"]
             else "stack: none open"]
    if result["merged"]:
        lines.append("merged: #%d and everything below it" % result["merged"])
    if result["sync"]:
        lines.append("sync: #%(pr)d targets merged #%(merged_parent)d" % result["sync"])
    lines += ["warning: " + warning for warning in result["warnings"]]
    for item in result["items"]:
        where = "%s:%s" % (item["path"], item.get("line")) if item.get("path") else ""
        flags = [flag for flag in ("bot", "edited", "outdated") if item.get(flag)]
        owner = item.get("owner_pr")
        head = " ".join(part for part in (
            "#%s" % item.get("pr", "?"), item["source"], item.get("author", ""),
            "(%s)" % ", ".join(flags) if flags else "", where,
            "owner #%s" % owner if owner and owner != item.get("pr") else "", item.get("url", "")) if part)
        lines.append(head + "\n    " + first_line(item))
    lines.append("%d unhandled item(s)" % len(result["items"]))
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("start", nargs="?", help="any PR in the stack (number, URL, or head branch); "
                        "defaults to the current branch")
    parser.add_argument("--local", help="JSON list of local review findings to triage with GitHub feedback")
    parser.add_argument("--summary", action="store_true",
                        help="one line per unhandled item instead of JSON; read the JSON before triaging an item")
    args = parser.parse_args()
    start = args.start or run(["git", "branch", "--show-current"])
    try:
        result = collect(start, args.local)
        print(summary(result) if args.summary else json.dumps(result, indent=2))
    except (ValueError, subprocess.CalledProcessError) as error:
        sys.exit(f"collect_feedback: {error}")


if __name__ == "__main__":
    main()
