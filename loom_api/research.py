from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from .schemas import ChatCompletionRequest, Message
from .store import Store
from .utils import extract_json

log = logging.getLogger("loom.research")

_PROJECT_LOCKS: dict[str, asyncio.Lock] = {}
_PROJECT_LOCKS_GUARD = asyncio.Lock()
_PROJECT_RUNS: asyncio.Semaphore | None = None


class ResearchOperatingSystem:
    """Persistent, adaptive research tree managed by an Executive."""

    def __init__(self, engine: Any, store: Store):
        self.engine = engine
        self.store = store

    @staticmethod
    def _confidence(value: Any) -> float:
        try:
            return max(0.0, min(1.0, float(value)))
        except (TypeError, ValueError):
            return 0.0

    def _metric(self, name: str, value: float = 1.0, labels: dict[str, str] | None = None) -> None:
        metrics = getattr(self.engine, "metrics", None)
        if metrics is not None:
            if hasattr(metrics, "inc"):
                metrics.inc(name, value, labels=labels)
            elif hasattr(metrics, "observe"):
                metrics.observe(name, value, labels=labels)

    @staticmethod
    def _list(value: Any) -> list[Any]:
        return value if isinstance(value, list) else ([value] if value not in (None, "") else [])

    async def create_project(
        self,
        objective: str,
        *,
        budget: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        objective = objective.strip()
        if not objective:
            raise ValueError("objective is required")
        return await self.store.create_research_project(
            objective=objective,
            budget=budget or {},
            metadata=metadata or {},
        )

    async def get_project(self, project_id: str) -> dict[str, Any] | None:
        project = await self.store.get_research_project(project_id)
        if not project:
            return None
        project["nodes"] = await self.store.list_research_nodes(project_id)
        project["memory"] = await self.store.list_research_memory(project_id)
        project["permissions"] = await self.store.list_research_permissions(project_id)
        project["evidence"] = await self.store.list_research_evidence(project_id)
        return project

    async def list_projects(self, limit: int = 100) -> list[dict[str, Any]]:
        return await self.store.list_research_projects(limit=limit)

    async def cancel_project(self, project_id: str) -> bool:
        project = await self.store.get_research_project(project_id)
        if not project or project["status"] in {"completed", "failed", "cancelled"}:
            return False
        await self.store.update_research_project(project_id, status="cancelled", finished_at=_now())
        await self.store.execute(
            "UPDATE research_nodes SET status='cancelled', updated_at=? WHERE project_id=? AND status IN ('queued','running')",
            (_now(), project_id),
        )
        return True

    def _budget_limits(self, project: dict[str, Any]) -> tuple[int, int, float]:
        budget = project.get("budget") or {}
        max_cycles = max(1, min(100, int(budget.get("max_cycles", 8))))
        max_nodes = max(1, min(200, int(budget.get("max_nodes", 24))))
        min_confidence = max(0.0, min(1.0, float(budget.get("min_confidence", 0.85))))
        return max_cycles, max_nodes, min_confidence

    async def _ask_json(self, prompt: str, model: str = "gemini-auto") -> dict[str, Any]:
        last_error: Exception | None = None
        for attempt in range(3):
            try:
                reply = await self.engine.chat(
                    ChatCompletionRequest(
                        model=model,
                        messages=[Message(role="user", content=prompt)],
                        response_format={"type": "json_object"},
                        cache=False,
                        temporary=True,
                        retries=0,
                        timeout=180.0,
                    )
                )
                text = reply.choices[0].message.content or ""
                value = extract_json(text)
                if isinstance(value, dict):
                    return value
            except Exception as exc:
                last_error = exc
                if attempt < 2:
                    await asyncio.sleep(0.25 * (2 ** attempt))
        if last_error:
            raise last_error
        return {}

    async def plan(self, project: dict[str, Any]) -> dict[str, Any]:
        prompt = (
            "You are the Executive of an autonomous Research Operating System. "
            "Understand the objective, estimate complexity, and create an adaptive research strategy. "
            "Do not solve the objective yourself. Return one JSON object with keys: "
            "complexity (low|medium|high), strategy (string), initial_workers (list of objects with "
            "objective and specialization), termination (string), merge_rules (list of strings), "
            "verification (list of strings).\n\nObjective:\n" + project["objective"]
        )
        try:
            plan = await self._ask_json(prompt)
        except Exception as exc:
            log.warning("research planning failed; using fallback plan: %s", exc)
            plan = {}
        if not plan:
            plan = {
                "complexity": "medium",
                "strategy": "Research the objective, critique assumptions, verify conclusions, and synthesize.",
                "initial_workers": [{"objective": "Investigate the objective and identify the strongest evidence.", "specialization": "researcher"}],
                "termination": "Stop when confidence is high and no meaningful uncertainty remains.",
                "merge_rules": ["Merge redundant findings and retain supporting evidence."],
                "verification": ["Cross-check conclusions against independent evidence."],
            }
        await self.store.update_research_project(project["id"], strategy=plan, status="researching")

        executive = await self.store.create_research_node(
            project_id=project["id"],
            objective=project["objective"],
            kind="executive",
            status="completed",
            depth=0,
            metadata={"created_by": "system", "role": "plan_allocate_terminate"},
        )

        workers = plan.get("initial_workers") or []
        if not isinstance(workers, list):
            workers = []
        if not workers:
            workers = [{"objective": "Investigate the objective and identify the strongest evidence.", "specialization": "researcher"}]
        for item in workers[:8]:
            if isinstance(item, dict):
                objective = str(item.get("objective") or "Investigate the project objective.")
                specialization = str(item.get("specialization") or "researcher")
            else:
                objective = str(item)
                specialization = "researcher"
            await self.store.create_research_node(
                project_id=project["id"],
                objective=objective,
                kind=specialization,
                parent_id=executive["id"],
                depth=1,
                metadata={"created_by": "executive"},
            )
        await self._refresh_progress(project["id"])
        return plan

    async def run_project(self, project_id: str) -> dict[str, Any]:
        async with _PROJECT_LOCKS_GUARD:
            lock = _PROJECT_LOCKS.setdefault(project_id, asyncio.Lock())
        async with lock:
            global _PROJECT_RUNS
            if _PROJECT_RUNS is None:
                _PROJECT_RUNS = asyncio.Semaphore(
                    max(1, int(getattr(self.engine.settings, "max_research_projects", 4)))
                )
            async with _PROJECT_RUNS:
                return await self._run_project_unlocked(project_id)

    async def _run_project_unlocked(self, project_id: str) -> dict[str, Any]:
        project = await self.store.get_research_project(project_id)
        if not project:
            raise KeyError(project_id)
        if project["status"] in {"completed", "cancelled", "failed"}:
            return await self.get_project(project_id) or project

        existing_nodes = await self.store.list_research_nodes(project_id)
        if not existing_nodes:
            await self.plan(project)
        else:
            await self.store.update_research_project(project_id, status="researching")
        max_cycles, max_nodes, min_confidence = self._budget_limits(project)

        for cycle in range(max_cycles):
            await self.store.recover_expired_research_leases()
            project = await self.store.get_research_project(project_id)
            if not project or project["status"] == "cancelled":
                break
            nodes = await self.store.list_research_nodes(project_id)
            active = [node for node in nodes if node["status"] in {"queued", "running"}]

            if not active:
                break
            semaphore = asyncio.Semaphore(max(1, min(8, int(project.get("budget", {}).get("max_parallel", 4)))))

            async def run_bounded(node: dict[str, Any]) -> None:
                async with semaphore:
                    await self._run_worker(project, node)

            await asyncio.gather(*(run_bounded(node) for node in active))

            nodes = await self.store.list_research_nodes(project_id)
            await self._critique_and_adapt(project, nodes, max_nodes)

            nodes = await self.store.list_research_nodes(project_id)
            completed = [node for node in nodes if node["status"] == "completed"]
            confidence = sum(float(node["confidence"] or 0.0) for node in completed) / max(1, len(completed))
            await self.store.update_research_project(project_id, progress={
                "cycle": cycle + 1,
                "nodes": len(nodes),
                "completed": len(completed),
                "confidence": round(confidence, 4),
            })
            if confidence >= min_confidence and len(completed) >= len(nodes):
                break

        await self._synthesize(project_id)
        await self._refresh_progress(project_id)
        return await self.get_project(project_id) or {}

    async def _run_worker(self, project: dict[str, Any], node: dict[str, Any]) -> None:
        started = asyncio.get_running_loop().time()
        current = await self.store.get_research_project(project["id"])
        if not current or current["status"] == "cancelled":
            await self.store.update_research_node(node["id"], status="cancelled", lease_until=None)
            return
        attempts = int(node.get("attempts") or 0) + 1
        await self.store.update_research_node(
            node["id"],
            status="running",
            attempts=attempts,
            started_at=_now(),
            lease_until=_now() + int(project.get("budget", {}).get("node_timeout_seconds", 180)),
            last_error=None,
        )
        memory = await self.store.search_research_memory(
            project["id"],
            f"{project['objective']} {node['objective']} {node['kind']}",
            limit=12,
        )
        memory_text = "\n".join(
            f"- [{entry['kind']}] {entry['key']}: {entry['value']} (confidence={entry['confidence']:.2f})"
            for entry in memory[-30:]
        )
        parent_context = ""
        if node.get("parent_id"):
            parent = await self.store.get_research_node(node["parent_id"])
            if parent:
                parent_context = f"\nParent summary: {parent.get('summary') or 'No summary yet.'}"

        special_context = ""
        if node["kind"] == "verifier":
            evidence_id = (node.get("metadata") or {}).get("evidence_id")
            evidence_rows = await self.store.list_research_evidence(project["id"])
            evidence = next((row for row in evidence_rows if row["id"] == evidence_id), None)
            if evidence:
                special_context = (
                    "\nIndependent verification target:\n"
                    f"Claim: {evidence['claim']}\nSource: {evidence['source']}\nSupport: {evidence['support']}\n"
                    "Use evidence_verdicts with one verdict (verified|rejected|uncertain), confidence, and support."
                )

        prompt = (
            "You are an independent persistent research worker. Focus only on the assigned objective. "
            "Do not solve unrelated work. Report a concise structured JSON object with keys: summary, "
            "evidence (list of objects or strings), confidence (0-1), uncertainties (list), "
            "next_actions (list), claims (list of objects with claim, source, support, confidence), "
            "expansion_requests (list of objects with objective, rationale), "
            "evidence_verdicts (list of objects with claim, verdict (verified|rejected|uncertain), confidence, support), "
            "memory_updates (list of objects with kind, key, value, confidence)."
            f"\n\nProject objective: {project['objective']}"
            f"\nAssigned objective: {node['objective']}"
            f"\nSpecialization: {node['kind']}"
            f"{parent_context}"
            f"{special_context}"
            f"\nVerified project memory:\n{memory_text or 'No verified memory yet.'}"
        )
        try:
            result = await self._ask_json(prompt)
        except Exception as exc:
            log.warning("research worker %s failed: %s", node["id"], exc)
            status = "queued" if attempts < 3 else "failed"
            await self.store.update_research_node(
                node["id"], status=status, summary=f"Worker execution failed: {exc}",
                uncertainties=["Execution failure"], next_actions=["Retry or replace this branch."],
                last_error=f"{type(exc).__name__}: {exc}", lease_until=None,
            )
            self._metric("loom_research_worker_failures_total", labels={"kind": str(node["kind"])})
            return

        summary = str(result.get("summary") or "No concise result returned.")
        evidence = self._list(result.get("evidence"))
        uncertainties = [str(item) for item in self._list(result.get("uncertainties"))]
        next_actions = [str(item) for item in self._list(result.get("next_actions"))]
        confidence = self._confidence(result.get("confidence", 0.0))
        await self.store.update_research_node(
            node["id"],
            status="completed",
            summary=summary,
            evidence=evidence if isinstance(evidence, list) else [evidence],
            uncertainties=uncertainties if isinstance(uncertainties, list) else [str(uncertainties)],
            next_actions=next_actions if isinstance(next_actions, list) else [str(next_actions)],
            confidence=confidence,
        )
        self._metric("loom_research_workers_total", labels={"status": "completed", "kind": str(node["kind"])} )
        self._metric("loom_research_worker_latency_ms", (asyncio.get_running_loop().time() - started) * 1000,
                     labels={"kind": str(node["kind"])} )
        for claim in self._list(result.get("claims")):
            if isinstance(claim, dict):
                claim_text = str(claim.get("claim") or "").strip()
                if claim_text:
                    await self.store.add_research_evidence(
                        project_id=project["id"],
                        claim=claim_text,
                        source=str(claim.get("source") or ""),
                        support=str(claim.get("support") or ""),
                        confidence=self._confidence(claim.get("confidence", confidence)),
                        status="unverified",
                        source_node_id=node["id"],
                    )

        for verdict in self._list(result.get("evidence_verdicts")):
            if not isinstance(verdict, dict):
                continue
            claim_text = str(verdict.get("claim") or "").strip()
            if not claim_text:
                continue
            evidence_rows = await self.store.list_research_evidence(project["id"])
            evidence_row = next((row for row in evidence_rows if row["claim"] == claim_text), None)
            verdict_status = str(verdict.get("verdict") or "uncertain").lower()
            if verdict_status not in {"verified", "rejected", "uncertain"}:
                verdict_status = "uncertain"
            if evidence_row:
                await self.store.update_research_evidence(
                    evidence_row["id"],
                    status=verdict_status,
                    confidence=self._confidence(verdict.get("confidence", 0.0)),
                    support=str(verdict.get("support") or ""),
                    verifier_node_id=node["id"],
                )

        for request in self._list(result.get("expansion_requests")):
            if not isinstance(request, dict):
                continue
            objective = str(request.get("objective") or "").strip()
            if objective:
                await self.store.request_research_expansion(
                    project_id=project["id"],
                    requesting_node_id=node["id"],
                    parent_node_id=node.get("parent_id"),
                    objective=objective,
                    rationale=str(request.get("rationale") or ""),
                    metadata={"source_depth": node["depth"]},
                )

        updates = self._list(result.get("memory_updates"))
        if isinstance(updates, list):
            for update in updates:
                if not isinstance(update, dict):
                    continue
                key = str(update.get("key") or "").strip()
                value = str(update.get("value") or "").strip()
                if key and value:
                    await self.store.set_research_memory(
                        project_id=project["id"],
                        kind=str(update.get("kind") or "finding"),
                        key=key,
                        value=value,
                        confidence=self._confidence(update.get("confidence", confidence)),
                        source_node_id=node["id"],
                    )

    async def _critique_and_adapt(
        self,
        project: dict[str, Any],
        nodes: list[dict[str, Any]],
        max_nodes: int,
    ) -> None:
        completed = [node for node in nodes if node["status"] == "completed"]
        if not completed:
            return

        remaining_slots = max(0, max_nodes - len(nodes))
        existing = {" ".join(str(node["objective"]).lower().split()) for node in nodes}

        pending = await self.store.list_research_permissions(project["id"], status="pending")
        created = 0
        for permission in pending:
            if remaining_slots <= created:
                await self.store.resolve_research_permission(permission["id"], "deferred")
                continue

            requesting = await self.store.get_research_node(permission["requesting_node_id"])
            parent_id = permission.get("parent_node_id")
            parent = await self.store.get_research_node(parent_id) if parent_id else None
            if requesting is None:
                await self.store.resolve_research_permission(permission["id"], "rejected")
                continue

            depth = int((parent or {"depth": 0}).get("depth") or 0) + 1
            objective = str(permission["objective"]).strip()
            normalized = " ".join(objective.lower().split())
            if depth > 8 or normalized in existing:
                await self.store.resolve_research_permission(permission["id"], "rejected")
                continue

            child = await self.store.create_research_node(
                project_id=project["id"],
                parent_id=parent_id or (parent["id"] if parent else None),
                objective=objective,
                kind="specialist",
                depth=depth,
                metadata={
                    "created_by": "parent_permission",
                    "permission_id": permission["id"],
                    "rationale": permission["rationale"],
                },
            )
            await self.store.resolve_research_permission(permission["id"], "approved", child["id"])
            existing.add(normalized)
            created += 1

        evidence_rows = await self.store.list_research_evidence(project["id"], status="unverified", limit=20)
        existing_objectives = {" ".join(str(node["objective"]).lower().split()) for node in nodes}
        executive = next((node for node in nodes if node["kind"] == "executive"), None)
        verifier_created = 0
        for evidence in evidence_rows:
            if remaining_slots <= created + verifier_created:
                break
            objective = f"Independently verify claim: {evidence['claim']}"
            normalized = " ".join(objective.lower().split())
            if normalized in existing_objectives:
                continue
            await self.store.create_research_node(
                project_id=project["id"],
                parent_id=executive["id"] if executive else None,
                objective=objective,
                kind="verifier",
                depth=1 if executive else 0,
                metadata={"evidence_id": evidence["id"]},
            )
            existing_objectives.add(normalized)
            verifier_created += 1

    async def _synthesize(self, project_id: str) -> None:
        project = await self.store.get_research_project(project_id)
        if not project or project["status"] == "cancelled":
            return
        nodes = await self.store.list_research_nodes(project_id)
        memory = await self.store.search_research_memory(project_id, project["objective"], limit=50)
        evidence_rows = await self.store.list_research_evidence(project_id, limit=100)
        node_summaries = "\n".join(
            f"- [{node['kind']}] {node['summary'][:1200]} (confidence={node['confidence']:.2f}; uncertainties={node['uncertainties'][:5]})"
            for node in nodes[:50]
        )
        evidence_text = "\n".join(
            f"- [{row['status']}] {row['claim']} (confidence={row['confidence']:.2f}; support={row['support'] or 'none'})"
            for row in evidence_rows[:100]
        )
        memory_text = "\n".join(
            f"- {entry['kind']}/{entry['key']}: {str(entry['value'])[:1500]}"
            for entry in memory[:50]
        )
        prompt = (
            "Synthesize all verified findings into the strongest robust final solution. "
            "Resolve conflicts explicitly, rank remaining uncertainties, and stop when no meaningful investigation remains. "
            "Return JSON with: answer (string), confidence (0-1), evidence (list), limitations (list), next_actions (list).\n\n"
            f"Objective: {project['objective']}\nWorker summaries:\n{node_summaries}\n"
            f"Evidence ledger:\n{evidence_text or 'None'}\nProject memory:\n{memory_text or 'None'}"
        )
        try:
            result = await self._ask_json(prompt)
            initial_limitations: list[str] = []
        except Exception as exc:
            log.warning("research synthesis failed: %s", exc)
            result = {}
            initial_limitations = [f"Synthesis failed: {type(exc).__name__}"]
        answer = str(result.get("answer") or "Unable to synthesize a final answer.")
        confidence = self._confidence(result.get("confidence", 0.0))
        evidence = self._list(result.get("evidence"))
        rejected_claims = {row["claim"] for row in evidence_rows if row["status"] == "rejected"}
        verified_claims = {row["claim"] for row in evidence_rows if row["status"] == "verified"}
        conflicting_claims = sorted(rejected_claims & verified_claims)
        limitations = initial_limitations + [str(item) for item in self._list(result.get("limitations"))]
        next_actions = [str(item) for item in self._list(result.get("next_actions"))]

        budget = project.get("budget") or {}
        if conflicting_claims:
            confidence = min(confidence, 0.0 if conflicting_claims else confidence)
            limitations.extend([f"Contradictory evidence claim: {claim}" for claim in conflicting_claims])

        if budget.get("strict_verification"):
            verification_prompt = (
                "Independently critique the proposed synthesis for unsupported claims, contradictions, "
                "missing evidence, and dangerous overconfidence. Return JSON with keys: verdict "
                "(pass|fail), confidence (0-1), flaws (list), limitations (list).\n\n"
                f"Objective: {project['objective']}\nSynthesis: {answer}\nEvidence: {json.dumps(evidence)}"
            )
            try:
                verification = await self._ask_json(verification_prompt)
                verification_verdict = str(verification.get("verdict") or "fail").lower()
                verification_confidence = self._confidence(verification.get("confidence", 0.0))
                flaws = [str(item) for item in self._list(verification.get("flaws"))]
                limitations.extend([str(item) for item in self._list(verification.get("limitations"))])
                if verification_verdict != "pass":
                    confidence = min(confidence, verification_confidence)
                    limitations.extend([f"Independent verification flaw: {flaw}" for flaw in flaws])
            except Exception as exc:
                confidence = 0.0
                limitations.append(f"Independent verification failed: {type(exc).__name__}")
        await self.store.set_research_memory(
            project_id=project_id,
            kind="decision",
            key="synthesis",
            value=answer,
            confidence=confidence,
            metadata={"evidence": evidence, "limitations": limitations, "next_actions": next_actions},
        )
        self._metric("loom_research_projects_total", labels={"status": "completed" if confidence >= 0.5 else "needs_review"})
        await self.store.update_research_project(
            project_id,
            status="completed" if confidence >= 0.5 else "needs_review",
            finished_at=_now() if confidence >= 0.5 else None,
            progress={"confidence": round(confidence, 4), "nodes": len(nodes), "completed": len([n for n in nodes if n["status"] == "completed"])},
        )

    async def _refresh_progress(self, project_id: str) -> None:
        project = await self.store.get_research_project(project_id)
        nodes = await self.store.list_research_nodes(project_id)
        if not project:
            return
        completed = [node for node in nodes if node["status"] == "completed"]
        confidence = sum(float(node["confidence"] or 0.0) for node in completed) / max(1, len(completed))
        await self.store.update_research_project(project_id, progress={
            "nodes": len(nodes), "completed": len(completed), "confidence": round(confidence, 4)
        })


def _now() -> int:
    import time
    return int(time.time())
