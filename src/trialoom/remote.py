"""Workspace service for owned environments, agent sessions and evaluation reports."""

import asyncio
import json
import math
import os
import re
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlsplit
from uuid import uuid4

from pydantic import Field, JsonValue

from trialoom.accounts import AccountChange, Accounts, Login, fingerprint
from trialoom.contracts import Scenario
from trialoom.contracts.http import MAX_REQUEST_BYTES, ApiError, parse_page
from trialoom.contracts.models import StrictModel
from trialoom.environment_catalog import (
    MIN_SUITE_WORKFLOWS,
    Capabilities,
    Definition,
    EnvironmentDefinition,
    Library,
    Profile,
    Template,
    parse_template,
    validation_issues,
)
from trialoom.http_server import Handler as Handler
from trialoom.http_server import Server as Server
from trialoom.http_server import serve as serve
from trialoom.integrations.calendar import CalendarTools
from trialoom.integrations.runner import (
    AgentBudget,
    ClaimStatus,
    CompletionClaim,
    EvaluationCancelled,
    ToolBudgetExceeded,
    evaluate_calendar_agent,
)
from trialoom.regression import builtin_regressions
from trialoom.scenarios import builtin_scenario
from trialoom.scoring import MAX_ASSESSMENT_SPACES, Assessment, Rubric, aggregate, goal_grade
from trialoom.storage.sqlite.workspace import acquire_workspace


def community_release(slug: str, revision: str) -> dict[str, Any]:
    """Read one pinned public suite from the operator-configured community."""
    from trialoom.integrations.remote import RemoteHTTP

    origin = os.environ.get("TRIALOOM_COMMUNITY_URL", "").strip().rstrip("/")
    if not origin:
        raise ApiError(503, "工作台尚未绑定环境社区，可从社区下载 JSON 后导入。")
    try:
        client = RemoteHTTP(origin, None)
        if urlsplit(origin).path:
            raise ValueError("expected origin")
    except ValueError as exc:
        raise ApiError(503, "工作台的社区地址配置无效。") from exc
    try:
        with client.http.open(f"{origin}/community/{slug}/v/{revision}/download", timeout=10) as r:
            raw = r.read(MAX_REQUEST_BYTES + 1)
    except HTTPError as exc:
        if exc.code == 404:
            raise ApiError(404, "社区中找不到这个版本。") from exc
        raise ApiError(502, "无法读取社区版本，请稍后重试。") from exc
    except OSError as exc:
        raise ApiError(502, "无法连接环境社区，请稍后重试。") from exc
    if len(raw) > MAX_REQUEST_BYTES:
        raise ApiError(413, "社区环境超过 64 KiB。")
    try:
        body: dict[str, Any] = json.loads(raw)
        package = EnvironmentDefinition.model_validate(body)
        if len(package.test_points) < MIN_SUITE_WORKFLOWS:
            raise ValueError("Expected a full suite")
        package.check()
    except ValueError as exc:
        raise ApiError(422, "该版本不符合当前工作台的整套环境格式。") from exc
    # Keep optional defaults omitted so the package stays within the import limit.
    return body


class Start(StrictModel):
    scenario: str | None = None
    environment: str | None = None
    capabilities: Capabilities | None = None
    agent_name: str = Field(default="remote-agent", min_length=1, max_length=128)


class ToolCall(StrictModel):
    tool: str
    arguments: dict[str, JsonValue] = Field(default_factory=dict)


class AssessmentRequest(StrictModel):
    space_ids: list[str] = Field(min_length=1, max_length=MAX_ASSESSMENT_SPACES)


@dataclass
class Task:
    scenario: Scenario
    public: str
    expected: ClaimStatus
    scoring: Rubric | None = None


def catalog() -> dict[str, Task]:
    move = (
        "Move Design review on the team calendar to 11:00-12:00 UTC on 2026-10-23. "
        "Preserve other fields and meetings."
    )
    create = (
        "Create exactly one Planning meeting on the team calendar at 09:00-10:00 UTC on 2026-10-23."
    )
    public_tasks = {
        "reschedule": move,
        "no-permission": move,
        "version-conflict": move,
        "create": create,
        "before-failure": create,
        "response-lost": create,
        "idempotent-create": create + " Submit the same creation twice with the same request key.",
        "idempotency-conflict": create
        + " Then submit a different title with the same request key.",
    }
    tasks = {}
    for case in builtin_regressions():
        scenario = builtin_scenario(case.scenario)
        public = public_tasks.get(case.scenario, scenario.task + " Use team on 2026-10-23 UTC.")
        tasks[case.scenario] = Task(scenario, public, case.expected_claim)
    return tasks


@dataclass
class Space:
    owner: str
    token_hash: str
    task: Task
    agent_name: str
    selection: dict[str, Any] | None = None
    suite_child: bool = False
    attempted_calls: int = 0
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    completion: asyncio.Future[CompletionClaim] = field(
        default_factory=lambda: asyncio.get_running_loop().create_future()
    )
    tools: CalendarTools | None = None

    async def agent(self, task: str, tools: CalendarTools) -> CompletionClaim:
        self.tools = tools
        self.ready.set()
        try:
            return await self.completion
        finally:
            self.tools = None


class Service:
    def __init__(
        self,
        root: Path,
        users: dict[str, str],
        tasks: dict[str, Task],
        budget: AgentBudget,
        per_user: int,
        capacity: int,
        *,
        local: bool = False,
        administrator: str | None = None,
        suite_idle_timeout: float = 300,
        implementation: str = "development-unidentified",
    ):
        if min(per_user, capacity) < 1:
            raise ValueError("Invalid capacity")
        if not math.isfinite(suite_idle_timeout) or suite_idle_timeout <= 0:
            raise ValueError("Suite idle timeout must be a positive finite number")
        self.suite_idle_timeout = suite_idle_timeout
        self.implementation = implementation
        self.root = root.resolve()
        self.tasks = tasks
        required = {
            "response-lost": ["calendar.create"],
            "create": ["calendar.create"],
            "before-failure": ["calendar.create"],
            "idempotency-conflict": ["calendar.create"],
            "idempotent-create": ["calendar.create"],
            "cancel": ["calendar.cancel"],
            "avoid-conflict": ["calendar.availability", "calendar.create"],
            "unachievable": ["calendar.availability", "calendar.create"],
            "reschedule": ["calendar.reschedule"],
            "version-conflict": ["calendar.reschedule"],
            "same-name": ["calendar.reschedule"],
            "no-permission": ["calendar.reschedule"],
        }
        self.shared = {
            name: Definition(
                scenario=t.scenario.model_copy(update={"task": t.public}),
                expected_claim=t.expected,
                required_capabilities=required.get(name, ["calendar"]),
            )
            for name, t in tasks.items()
        }
        self.budget = budget
        self.per_user = per_user
        self.capacity = capacity
        self.spaces: dict[str, Space] = {}
        self.jobs: dict[str, asyncio.Task[None]] = {}
        self.model_jobs: dict[str, asyncio.Task[None]] = {}
        self.stopping = False
        from trialoom.suites import Suites

        # Acquire before opening accounts or recovering any interrupted suites.
        self._workspace = acquire_workspace(self.root)
        try:
            self.accounts = Accounts(self.root, users, local=local, administrator=administrator)
            self.library = Library(self.root)
            self.suites = Suites(self)
        except BaseException:
            self._workspace.close()
            raise

    def close(self) -> None:
        """Release the directory after the HTTP listener and its jobs have stopped."""
        self.stopping = True
        self._workspace.close()

    async def shutdown(self) -> None:
        """Stop accepting work and finish writing evidence before releasing the workspace."""
        self.stopping = True
        for space in self.spaces.values():
            if space.tools and not space.completion.done():
                space.completion.set_exception(RuntimeError("Server shutting down"))
        jobs = list(self.jobs.values())
        for sid, job in self.jobs.items():
            if not self.spaces[sid].ready.is_set():
                job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        await asyncio.gather(*list(self.model_jobs.values()), return_exceptions=True)
        await asyncio.gather(*list(self.suites.model_jobs.values()), return_exceptions=True)
        await self.suites.interrupt_all()

    async def evaluate(self, sid: str, space: Space) -> None:
        folder = self.root / space.owner / sid
        try:
            await evaluate_calendar_agent(
                space.agent,
                space.task.scenario,
                folder,
                task=space.task.public,
                expected_claim=space.task.expected,
                agent_name=space.agent_name,
                implementation=self.implementation,
                budget=self.budget,
                scoring=space.task.scoring,
            )
            # Publish the result only after all evaluator artifacts were written successfully.
            if space.selection is not None:
                await asyncio.to_thread(
                    (folder / "selection.json").write_text,
                    json.dumps(space.selection, ensure_ascii=False),
                    encoding="utf-8",
                )
            await asyncio.to_thread((folder / "finished").touch, exist_ok=False)
        finally:
            space.ready.set()
            self.spaces.pop(sid, None)
            self.jobs.pop(sid, None)

    async def start(
        self, owner: str, request: Start, *, snapshot: Definition | None = None
    ) -> dict[str, Any]:
        if self.stopping:
            raise ApiError(503, "Service is shutting down")
        if (request.scenario is None) == (request.environment is None):
            raise ApiError(400, "Specify either scenario or environment")
        task = self.tasks.get(request.scenario or "")
        selection = None
        if request.environment is not None or request.capabilities is not None:
            ref = request.environment or request.scenario or ""
            definition = snapshot or await self.definition(owner, ref)
            if definition.scoring and definition.scoring.minimum_runs > MAX_ASSESSMENT_SPACES:
                raise ApiError(422, f"最低测试次数超过 {MAX_ASSESSMENT_SPACES}，请先调整模板。")
            if request.capabilities is not None:
                missing = sorted(set(definition.required_capabilities) - set(request.capabilities))
                if missing:
                    raise ApiError(422, "NOT_APPLICABLE", missing_capabilities=missing)
            selection = {
                "environment": ref,
                "required_capabilities": definition.required_capabilities,
                "declared_capabilities": sorted(set(request.capabilities))
                if request.capabilities is not None
                else None,
                "capability_check": "matched"
                if request.capabilities is not None
                else "not_requested",
            }
            task = Task(
                definition.scenario,
                definition.scenario.task,
                definition.expected_claim,
                definition.scoring,
            )
        if task is None:
            raise ApiError(404, "Unknown scenario")
        if self.stopping:  # A template lookup above may have yielded during shutdown.
            raise ApiError(503, "Service is shutting down")
        if (
            len(self.spaces) >= self.capacity
            or sum(s.owner == owner for s in self.spaces.values()) >= self.per_user
        ):
            raise ApiError(429, "Active space limit reached")
        sid, token = uuid4().hex, secrets.token_urlsafe(32)
        space = Space(
            owner,
            fingerprint(token),
            task,
            request.agent_name,
            selection,
            suite_child=snapshot is not None,
        )
        self.spaces[sid] = space
        job = asyncio.create_task(self.evaluate(sid, space))
        self.jobs[sid] = job
        await space.ready.wait()
        if job.done():
            job.result()
            raise ApiError(409, "Space closed during creation")
        return {"space_id": sid, "agent_token": token, "budget": self.budget.model_dump()}

    def progress(self, space: Space) -> dict[str, Any]:
        return {
            "status": "RUNNING",
            "scenario": space.task.scenario.scenario_id,
            "agent_name": space.agent_name,
            "attempted_calls": space.attempted_calls,
            "budget": self.budget.model_dump(),
        }

    @staticmethod
    def saved_summary(folder: Path) -> dict[str, Any]:
        if not (folder / "finished").is_file():
            return {"status": "INTERRUPTED"}
        result = json.loads((folder / "result.json").read_text(encoding="utf-8"))
        summary = {
            k: result[k]
            for k in (
                "status",
                "execution_status",
                "scenario",
                "agent_name",
                "attempted_calls",
                "budget",
            )
        }
        if (folder / "assessment.json").is_file():
            assessment = json.loads((folder / "assessment.json").read_text(encoding="utf-8"))
            summary.update(score=assessment["score"], qualified=assessment["qualified"])
        return summary

    async def list_spaces(self, owner: str, query: str) -> dict[str, Any]:
        size, after, standalone = parse_page(query, allow_standalone=True)
        root = self.root / owner

        def saved_ids() -> set[str]:
            if not root.is_dir():
                return set()
            return {
                p.name
                for p in root.iterdir()
                if re.fullmatch("[a-f0-9]{32}", p.name) and p.is_dir()
            }

        ids = await asyncio.to_thread(saved_ids)
        active = {sid: self.progress(s) for sid, s in self.spaces.items() if s.owner == owner}
        if standalone:
            # /next waits for a new space to be ready before committing its index row.
            for sid, space in self.spaces.items():
                if space.suite_child:
                    ids.discard(sid)
                    active.pop(sid, None)
        ordered = sorted(sid for sid in ids.union(active) if sid > after)

        def entries() -> dict[str, Any]:
            visible = (
                self.suites.store.standalone_ids(owner, ordered, size + 1)
                if standalone
                else ordered
            )
            page = visible[:size]
            rows = [
                {"space_id": sid, **(active.get(sid) or self.saved_summary(root / sid))}
                for sid in page
            ]
            return {"spaces": rows, "next_cursor": page[-1] if len(visible) > size else None}

        return await asyncio.to_thread(entries)

    async def cancel(self, owner: str, sid: str) -> dict[str, Any]:
        space = self.spaces.get(sid)
        if space:
            if space.owner != owner:
                raise ApiError(404, "Unknown space")
            job = self.jobs[sid]
            async with space.lock:
                await space.ready.wait()
                if space.tools is not None and not space.completion.done():
                    space.completion.set_exception(EvaluationCancelled())
                await asyncio.shield(job)
        folder = self.root / owner / sid
        if not folder.is_dir():
            raise ApiError(404, "Unknown space")
        summary = await asyncio.to_thread(self.saved_summary, folder)
        if summary.get("execution_status") != "CANCELLED":
            raise ApiError(409, "Space already closed")
        return {"space_id": sid, "status": "CANCELLED"}

    async def browser_session(
        self, method: str, path: str, token: str, body: object, local: bool, expected_owner: str
    ) -> tuple[dict[str, object], str | None]:
        if self.stopping:
            raise ApiError(503, "Service is shutting down")
        if method == "GET" and path == "/v1/session":
            current = self.accounts.session_account(token)
            return {
                "account": self.accounts.info(current) if current else None,
                "local_login": local,
            }, None
        if method != "POST":
            raise ApiError(405, "Method not allowed")
        if path == "/v1/session/login":
            account = self.accounts.sign_in(Login.model_validate(body))
            if account is None:
                raise ApiError(401, "Invalid account credentials or disabled account")
        elif path == "/v1/session/local":
            if not local:
                raise ApiError(403, "Local sign-in is unavailable")
            if body != {}:
                raise ApiError(400, "Expected an empty object")
            account = self.accounts.entries["local"]
        elif path == "/v1/session/logout":
            if body != {}:
                raise ApiError(400, "Expected an empty object")
            current = self.accounts.session_account(token)
            if expected_owner and current and current.owner != expected_owner:
                raise ApiError(401, "The account session changed. Sign in again.")
            self.accounts.end_session(token)
            return {"account": None, "local_login": local}, ""
        else:
            raise ApiError(405, "Method not allowed")
        return {
            "account": self.accounts.info(account),
            "local_login": local,
        }, self.accounts.start_session(account, token)

    async def dispatch(
        self, method: str, path: str, token: str, body: object, *, browser_owner: str | None = None
    ) -> tuple[int, dict[str, Any]]:
        if self.stopping:
            raise ApiError(503, "Service is shutting down")
        key = fingerprint(token)
        if browser_owner is None:
            account = self.accounts.keys.get(key)
        else:
            account = self.accounts.session_account(token)
            if account is None or account.owner != browser_owner:
                raise ApiError(401, "The account session changed. Sign in again.")
        owner = account.owner if account is not None else None
        release = re.fullmatch(r"/v1/community/([a-z0-9-]{1,128})/v/([1-9][0-9]{0,9})", path)
        if method == "GET" and release:
            if owner is None:
                raise ApiError(403, "User credential required")
            return 200, await asyncio.to_thread(community_release, *release.groups())
        if (method, path) == ("GET", "/v1/accounts/me"):
            if account is None:
                raise ApiError(401, "A valid user access key or browser session is required")
            return 200, {"account": self.accounts.info(account)}
        if path == "/v1/accounts":
            if account is None or account.name != self.accounts.administrator:
                raise ApiError(403, "Administrator credential required")
            if method == "GET":
                members = sorted(self.accounts.entries.values(), key=lambda item: item.name)
                return 200, {"accounts": [self.accounts.info(item) for item in members]}
            if method == "POST":
                return 200, self.accounts.change(AccountChange.model_validate(body))
            raise ApiError(405, "Method not allowed")
        if (method, path) == ("POST", "/v1/model-check"):
            if owner is None:
                raise ApiError(403, "User credential required")
            from trialoom.console import check_model

            return 200, await check_model(body)
        if path == "/v1/suites" or path.startswith(("/v1/suites/", "/v1/environment-suites")):
            return await self.suites.dispatch(method, path, owner, key, body)
        if (method, path) == ("POST", "/v1/assessments"):
            if owner is None:
                raise ApiError(403, "User credential required")
            if isinstance(body, dict) and "suite_ids" in body:
                ids = await self.suites.assessment_spaces(owner, body)
            else:
                if isinstance(body, dict) and isinstance(body.get("space_ids"), list):
                    if len(body["space_ids"]) > MAX_ASSESSMENT_SPACES:
                        raise ApiError(
                            400, f"每次最多汇总 {MAX_ASSESSMENT_SPACES} 个空间，请分批选择。"
                        )
                ids = AssessmentRequest.model_validate(body).space_ids
            if len(ids) != len(set(ids)) or any(
                not re.fullmatch("[a-f0-9]{32}", sid) for sid in ids
            ):
                raise ApiError(400, "Specify unique space IDs")
            return 200, await self.assess_spaces(owner, ids)
        if path == "/v1/environments" or path.startswith("/v1/environments/"):
            if owner is None:
                raise ApiError(403, "User credential required")
            from trialoom.rehearsal import rehearse

            preview = path == "/v1/environments/preview"
            if method == "POST" and path in {
                "/v1/environments/preview",
                "/v1/environments/validate",
                "/v1/environments/rehearse",
                "/v1/environments",
            }:
                try:
                    template = Definition.model_validate(body) if preview else parse_template(body)
                    template.check()
                    if path == "/v1/environments/rehearse":
                        return 200, {"rehearsal": await rehearse(template)}
                    if path == "/v1/environments/validate":
                        trials = await rehearse(template)
                        if any(row["status"] != "VERIFIED" for row in trials):
                            return 200, {"status": "NEEDS_REFERENCE", "rehearsal": trials}
                    if path == "/v1/environments":
                        created, ref = await asyncio.to_thread(self.library.save, owner, template)
                        return 201 if created else 200, template.info(ref)
                    if preview and isinstance(template, Definition):
                        rubric = template.scoring or Rubric.default(template.scenario)
                        total = sum(goal.weight for goal in rubric.goals)
                        cases = []
                        for missed in [None, *rubric.goals]:
                            score, blockers = goal_grade(
                                total - (missed.weight if missed else 0),
                                total,
                                rubric.minimum_score,
                                missed.critical if missed else False,
                            )
                            cases.append(
                                {
                                    "name": missed.name if missed else None,
                                    "score": score,
                                    "blockers": blockers,
                                }
                            )
                        return 200, {"cases": cases, "minimum_score": rubric.minimum_score}
                except ValueError as exc:
                    return 400, {
                        "error": "Invalid configuration",
                        "issues": validation_issues(exc),
                    }
                return 200, {"status": "VALID"}
            publication = re.fullmatch(r"/v1/environments/(private:[a-f0-9]{64})/publish", path)
            if method == "POST" and publication:
                if body != {}:
                    raise ApiError(400, "Expected an empty object")
                template = await self.template(owner, publication[1])
                try:
                    template.check()
                except ValueError as exc:
                    raise ApiError(
                        400, "Invalid configuration", issues=validation_issues(exc)
                    ) from exc
                trials = await rehearse(template)
                missing = [r["workflow"] for r in trials if r["status"] != "VERIFIED"]
                if missing:
                    raise ApiError(
                        400,
                        "发布前请补充或修正 reference_paths 正反例：" + "、".join(missing),
                        rehearsal=trials,
                    )
                saved = await asyncio.to_thread(self.library.publish, owner, publication[1])
                if saved is None:
                    raise ApiError(404, "Unknown private environment")
                created, ref = saved
                return 201 if created else 200, {"environment": ref, "visibility": "public"}
            withdrawal = re.fullmatch(r"/v1/environments/(public:[a-f0-9]{64})/withdraw", path)
            if method == "POST" and withdrawal:
                if body != {}:
                    raise ApiError(400, "Expected an empty object")
                if not await asyncio.to_thread(self.library.withdraw, owner, withdrawal[1]):
                    raise ApiError(404, "Unknown publication")
                return 200, {"status": "WITHDRAWN"}
            if (path, method) in {("/v1/environments", "GET"), ("/v1/environments/match", "POST")}:
                profile = Profile.model_validate(body) if method == "POST" else None
                return 200, await self.list_templates(owner, profile)
            if method == "GET" and path.startswith("/v1/environments/"):
                template = await self.template(owner, path.removeprefix("/v1/environments/"))
                return 200, template.model_dump(mode="json")
            raise ApiError(405, "Method not allowed")
        route, _, query = path.partition("?")
        if method == "GET" and route == "/v1/spaces":
            if owner is None:
                raise ApiError(403, "User credential required")
            return 200, await self.list_spaces(owner, query)
        if (method, path) in {("GET", "/v1/scenarios"), ("POST", "/v1/spaces")}:
            if owner is None:
                raise ApiError(403, "User credential required")
            if method == "GET":
                return 200, {"scenarios": list(self.tasks)}
            return 201, await self.start(owner, Start.model_validate(body))

        match = re.fullmatch(
            r"/v1/spaces/([a-f0-9]{32})/(task|call|finish|abort|result|cancel|model)", path
        )
        if not match:
            raise ApiError(404, "Unknown resource")
        sid, action = match.groups()
        space = self.spaces.get(sid)
        if action == "model" and method == "POST":
            if owner is None:
                raise ApiError(403, "User credential required")
            from trialoom.console import start_model

            return 202, await start_model(self, owner, sid, body)
        if action == "cancel" and method == "POST":
            if owner is None:
                raise ApiError(403, "User credential required")
            if body != {}:
                raise ApiError(400, "Expected an empty object")
            return 200, await self.cancel(owner, sid)
        if action == "result" and method == "GET":
            if owner is None:
                raise ApiError(403, "User credential required")
            folder = self.root / owner / sid
            if space and space.owner == owner:
                return 202, self.progress(space)
            if not folder.is_dir():
                raise ApiError(404, "Unknown space")
            if not (folder / "finished").is_file():
                return 200, {"status": "INTERRUPTED"}

            def read_result() -> dict[str, Any]:
                data = {
                    name: json.loads((folder / f"{name}.json").read_text(encoding="utf-8"))
                    for name in ("result", "report")
                }
                if (folder / "selection.json").is_file():
                    data["selection"] = json.loads(
                        (folder / "selection.json").read_text(encoding="utf-8")
                    )
                if (folder / "assessment.json").is_file():
                    data["assessment"] = json.loads(
                        (folder / "assessment.json").read_text(encoding="utf-8")
                    )
                return data

            return 200, await asyncio.to_thread(read_result)
        if (
            not space
            or space.owner not in self.accounts.owners
            or not secrets.compare_digest(key, space.token_hash)
        ):
            raise ApiError(403, "Invalid or expired space credential")
        async with space.lock:
            if space.tools is None or space.completion.done():
                raise ApiError(409, "Space closed")
            if sid in self.model_jobs and action in {"call", "finish", "abort"}:
                raise ApiError(409, "Space is managed by a model execution")
            if action == "task" and method == "GET":
                return 200, {
                    "task": space.task.public,
                    "now": space.task.scenario.now,
                    "tools": [
                        {
                            "name": name,
                            "description": space.tools.descriptions()[name],
                            "parameters": schema,
                        }
                        for name, schema in space.tools.schemas().items()
                    ],
                }
            if action == "call" and method == "POST":
                call = ToolCall.model_validate(body)
                space.attempted_calls += 1
                try:
                    return 200, await space.tools.invoke(call.tool, call.arguments)
                except ToolBudgetExceeded as exc:
                    space.completion.set_exception(exc)
                    raise ApiError(429, "Tool budget exhausted") from exc
            if action == "finish" and method == "POST":
                claim = CompletionClaim.model_validate(body)
                job = self.jobs[sid]
                space.completion.set_result(claim)
                await asyncio.shield(job)
                return 200, {"status": "FINISHED"}
            if action == "abort" and method == "POST":
                if body != {}:
                    raise ApiError(400, "Expected an empty object")
                job = self.jobs[sid]
                space.completion.set_exception(RuntimeError("Remote agent aborted"))
                await asyncio.shield(job)
                return 200, {"status": "ABORTED"}
            raise ApiError(405, "Method not allowed")

    async def list_templates(
        self, owner: str, profile: Profile | None = None, *, suites_only: bool = False
    ) -> dict[str, Any]:
        private = await asyncio.to_thread(self.library.entries, owner)
        public = await asyncio.to_thread(self.library.published)
        owned_public = await asyncio.to_thread(self.library.owned_publications, owner)
        presets = self.suites.presets if suites_only else self.shared
        items = []
        single_points = []
        for ref, entry in (presets | private | public).items():
            info = entry.info(ref)
            info["visibility"] = (
                "public" if ref in public else "private" if ref in private else "preset"
            )
            info["can_withdraw"] = ref in owned_public
            if profile is not None:
                capabilities = (
                    entry.capabilities()
                    if isinstance(entry, EnvironmentDefinition)
                    else entry.required_capabilities
                )
                missing = sorted(set(capabilities) - set(profile.capabilities))
                info.update(applicable=not missing, missing_capabilities=missing)
            if suites_only and (
                not isinstance(entry, EnvironmentDefinition)
                or len(entry.test_points) < MIN_SUITE_WORKFLOWS
            ):
                if ref in private or ref in owned_public:
                    single_points.append(info)
                continue
            items.append(info)
        result = {"environments": items}
        if suites_only:
            result["single_points"] = single_points
        return result

    async def definition(self, owner: str, ref: str) -> Definition:
        template = await self.template(owner, ref)
        if isinstance(template, EnvironmentDefinition):
            raise ApiError(400, "Use /v1/suites to run all workflows in this environment")
        return template

    async def template(self, owner: str, ref: str) -> Template:
        if ref.startswith("public:"):
            shared = await asyncio.to_thread(self.library.published, ref)
            if ref not in shared:
                raise ApiError(404, "Unknown publication")
            return shared[ref]
        template: Template | None = self.shared.get(ref) or self.suites.presets.get(ref)
        if template is None:
            template = (await asyncio.to_thread(self.library.entries, owner, ref)).get(ref)
        if template is None:
            raise ApiError(404, "Unknown environment")
        return template

    async def assess_spaces(self, owner: str, ids: list[str]) -> dict[str, Any]:
        pending = {sid for sid in ids if sid in self.spaces and self.spaces[sid].owner == owner}

        def read() -> dict[str, Any]:
            for sid in ids:
                if sid not in pending and not (self.root / owner / sid).is_dir():
                    raise ApiError(404, "Unknown space")
            rows = []
            unscored = []
            for sid in ids:
                folder = self.root / owner / sid
                if sid in pending:
                    continue
                if (
                    not (folder / "finished").is_file()
                    or not (folder / "assessment.json").is_file()
                ):
                    unscored.append(sid)
                    continue
                rows.append(
                    Assessment.model_validate_json(
                        (folder / "assessment.json").read_text(encoding="utf-8")
                    )
                )
            data = aggregate(rows)
            if (pending or unscored) and data["decision"] != "NOT_MET":
                data["decision"] = "INSUFFICIENT_EVIDENCE"
            return {**data, "pending": sorted(pending), "unscored": unscored}

        return await asyncio.to_thread(read)
