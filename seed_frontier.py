#!/usr/bin/env python3
"""Seed the frontier with real Collatz subgoals, then have the instructor decompose them.

Two steps, both recorded on the blackboard:
  1. the hand-written TRUE seed subgoals from state/collatz_seed.json go into the
     frontier at depth 0;
  2. one real instructor call proposes ordered child subgoals, which are added at
     depth 1 with their declared dependencies.

Usage:
  python seed_frontier.py --dry-run     # show the assembled prompt, no quota spent
  python seed_frontier.py               # real call, then commit
"""
import argparse
import asyncio
import json
import os
import sys

import supervisor as S
from supervisor import Agent, Blackboard, BudgetGuard, Frontier, Task, assemble, git_commit

SEED = os.path.join(S.STATE, "collatz_seed.json")


def load_seed(path=SEED):
    with open(path) as f:
        return json.load(f)


def focus_prompt(task, frontier, bb):
    """Ask the instructor for ONE tactic-level child the thinker can actually close."""
    children = [t for t in frontier.tasks if task.id in t.depends_on]
    existing = "\n".join(f"- {t.id}: {t.title}" for t in children) or "(none)"
    extra = (
        "PROBLEM: Collatz conjecture: for every n : Nat with n > 0, the trajectory "
        "under T(n) = n/2 if even else 3n+1 eventually reaches 1.\n\n"
        f"FOCUS TASK {task.id}: {task.title}\n\n"
        f"Children already derived from it:\n{existing}\n\n"
        "Propose EXACTLY ONE next task, and make it tactic-level: a task a thinker can "
        "close in a SINGLE Lean 4 file that starts with `import Mathlib`, runs in under "
        "15 lines, and is finished by decide / simp / omega / norm_num / native_decide.\n"
        "It must restate the definition it needs inline (e.g. def T (n : Nat) : Nat := ...), "
        "and it must be a TRUE statement. No 'prove the conjecture'-style leaps.\n\n"
        'Return: {"tasks": [{"id": "t6", "title": "<the exact Lean-level claim>", '
        '"depth": 2, "depends_on": ["t1"], "rationale": "<one sentence>"}]}'
    )
    return assemble("instructor", None, bb, extra=extra)


def prompt_for(seed, bb):
    seeds = "\n".join(f"- {s['id']}: {s['title']}\n    why: {s['why']}" for s in seed["seeds"])
    extra = (
        f"PROBLEM: {seed['problem']}\n\n"
        f"These seed subgoals are already on the frontier. Decompose THEM into ordered,\n"
        f"smaller tasks. Reference the seed ids in depends_on. Do not restate the\n"
        f"conjecture. Do not propose anything you believe is false.\n\n"
        f"SEEDS:\n{seeds}\n\n"
        f"Return at most 5 tasks as the JSON schema in your instructions:\n"
        '{"tasks": [{"id": "t6", "title": "...", "depth": 1, '
        '"depends_on": ["s2_odd_step_even"], "rationale": "..."}]}'
    )
    return assemble("instructor", None, bb, extra=extra)


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--model", default="gemini-auto")
    ap.add_argument("--focus", help="decompose this existing task id only")
    a = ap.parse_args()

    seed = load_seed()
    bb = Blackboard()
    frontier = Frontier()
    budget = BudgetGuard()

    focus_task = next((t for t in frontier.tasks if t.id == a.focus), None) if a.focus else None
    if a.focus and not focus_task:
        print(f"no such task: {a.focus}")
        return 4
    prompt = focus_prompt(focus_task, frontier, bb) if focus_task else prompt_for(seed, bb)
    print(f"instructor prompt: {len(prompt)} chars (~{len(prompt)//4} tokens)")
    if a.dry_run:
        print("--- prompt preview ---")
        print(prompt[-1200:])
        print("\n(dry run: frontier untouched, no quota spent)")
        return 0

    if not focus_task:
        added = 0
        for s in seed["seeds"]:
            if frontier.add(Task(s["id"], s["title"], depth=0, depends_on=[])):
                added += 1
        print(f"seeded {added} top-level subgoals")
        bb.append("seed", {"added": added, "ids": [s["id"] for s in seed["seeds"]]}, 0, "supervisor")

    agent = Agent(model=a.model, budget=budget)
    try:
        text, outcome = await agent.call("instructor", prompt, cycle=0)
    finally:
        await agent.close()

    budget.charge(outcome, 0)
    print(f"instructor outcome={outcome} chars={len(text)}")
    if outcome != "ok":
        print("INSTRUCTOR_FAILED", outcome)
        bb.append("instructor_failed", {"outcome": outcome, "text": text[:800]}, 0, "instructor")
        return 2

    data = S.extract_json(text)
    if not data or "tasks" not in data:
        print("UNPARSABLE instructor output; raw text below")
        print(text[:2000])
        bb.append("instructor_unparsable", {"text": text[:2000]}, 0, "instructor")
        return 3

    seed_ids = {s["id"] for s in seed["seeds"]}
    accepted, rejected = [], []
    for t in data["tasks"]:
        tid, title = str(t.get("id", "")).strip(), str(t.get("title", "")).strip()
        deps = [str(d) for d in t.get("depends_on", [])]
        depth = int(t.get("depth", 1))
        # Only accept tasks that hang off known seeds/tasks and have a title.
        known = seed_ids | {x.id for x in frontier.tasks}
        if not tid or not title or any(d not in known for d in deps):
            rejected.append({"task": t, "reason": "missing id/title or unknown dependency"})
            continue
        if frontier.add(Task(tid, title, depth=depth, depends_on=deps)):
            accepted.append({"id": tid, "title": title, "depth": depth, "depends_on": deps})
        else:
            rejected.append({"task": t, "reason": "duplicate id"})

    bb.append("instructor", {"accepted": accepted, "rejected": rejected,
                             "credits": budget.credits_spent}, 0, "instructor")
    S.save_checkpoint(0, frontier, budget, {"seeded": True})
    print(f"accepted {len(accepted)}, rejected {len(rejected)}")
    for t in accepted:
        print(f"  + {t['id']} (d{t['depth']}) deps={t['depends_on']}: {t['title'][:100]}")
    for r in rejected:
        print(f"  - rejected: {r['reason']}")

    print("\n=== frontier ===")
    for t in frontier.tasks:
        print(f"  {t.id}\td{t.depth}\t{'[' + ','.join(t.depends_on) + ']' if t.depends_on else '[]'}\t{t.status}\t{t.title[:90]}")

    gc = git_commit(f"seed: {len(frontier.tasks)} Collatz subgoals from instructor "
                    f"({len(accepted)} accepted, {len(rejected)} rejected)")
    print("commit:", gc)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
