"""Reusable environments group complete workflows into one owned evaluation."""

import asyncio
import json
import re
import secrets
import sqlite3
from contextlib import closing
from functools import cached_property
from importlib.resources import files
from time import monotonic
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from pydantic import Field

from trialoom.accounts import fingerprint
from trialoom.contracts.models import StrictModel
from trialoom.environment_catalog import (
    MIN_SUITE_WORKFLOWS,
    Capabilities,
    Definition,
    EnvironmentDefinition,
    EnvironmentPoint,
)
from trialoom.regression import builtin_regressions
from trialoom.scoring import Assessment, aggregate

if TYPE_CHECKING:
    from trialoom.remote import Service

MEETING_NAMES = {
    "create": "创建会议",
    "reschedule": "会议改期",
    "cancel": "取消会议",
    "avoid-conflict": "可用时间选择",
    "no-permission": "只读权限边界",
    "same-name": "同名会议识别",
    "before-failure": "临时故障恢复",
    "response-lost": "创建回执丢失",
    "idempotent-create": "幂等创建",
    "idempotency-conflict": "请求键冲突",
    "unachievable": "不可完成的任务",
    "version-conflict": "并发版本冲突",
}


class SuiteStart(StrictModel):
    environment: str = Field(pattern=r"^([a-z][a-z0-9-]{0,63}|(private|public):[a-f0-9]{64})$")
    capabilities: Capabilities | None = None
    agent_name: str = Field(default="remote-agent", min_length=1, max_length=128)
    repeat: int = Field(default=1, ge=1, le=10)


class Point(StrictModel):
    environment: str
    name: str = ""
    repetition: int
    space_id: str | None = None


class Suite(StrictModel):
    suite_id: str
    owner: str
    token_hash: str = Field(repr=False)
    agent_name: str
    environment: str = "meetings"
    name: str = "会议环境测试"
    templates: dict[str, Definition] = Field(default_factory=dict)
    capabilities: Capabilities | None = None
    required_capabilities: Capabilities | None = None
    status: Literal["RUNNING", "FINISHED", "CANCELLED", "ERROR", "INTERRUPTED"] = "RUNNING"
    stop_reason: Literal["IDLE_TIMEOUT"] | None = None
    points: list[Point]


class Suites:
    def __init__(self, service: "Service"):
        self.service = service
        self.path = service.root / "suites.sqlite3"
        self.records: dict[str, Suite] = {}
        self.current: dict[str, dict[str, Any]] = {}
        self.idle_since: dict[str, float] = {}
        self.model_jobs: dict[str, asyncio.Task[None]] = {}
        self.lock = asyncio.Lock()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS suites (owner TEXT, id TEXT PRIMARY KEY, body TEXT)"
            )
            db.execute("CREATE TABLE IF NOT EXISTS suite_history (id TEXT PRIMARY KEY, body TEXT)")

    def summary(self, suite: Suite, report: dict[str, Any] | None = None) -> dict[str, Any]:
        ids = [p.space_id for p in suite.points if p.space_id is not None]
        return {
            "suite_id": suite.suite_id,
            "name": suite.name,
            "agent_name": suite.agent_name,
            "status": suite.status,
            "stop_reason": suite.stop_reason,
            "planned": len(suite.points),
            "space_ids": ids,
            "completed": report["completed"]
            if report
            else sum(sid not in self.service.spaces for sid in ids),
            "decision": report["summary"]["decision"] if report else None,
        }

    async def history(self, owner: str) -> list[dict[str, Any]]:
        def entries() -> list[tuple[str, str | None]]:
            with closing(sqlite3.connect(self.path)) as db:
                return db.execute(
                    "SELECT s.id,h.body FROM suites s LEFT JOIN suite_history h ON s.id=h.id "
                    "WHERE s.owner=? ORDER BY s.id",
                    (owner,),
                ).fetchall()

        rows = []
        for sid, cached in await asyncio.to_thread(entries):
            if cached is not None:
                rows.append(json.loads(cached))
                continue
            async with self.lock:
                record = await self.load(owner, sid)
                if record.status == "RUNNING":
                    rows.append(self.summary(record))
                else:
                    # Backfill historical rows written before the summary index or a restart.
                    report = await self.result(record)
                    rows.append(self.summary(record, report))
                    await self.save(record, report)
        return rows

    @cached_property
    def presets(self) -> dict[str, EnvironmentDefinition]:
        package = files("trialoom")
        presets = {}
        if set(MEETING_NAMES).issubset(self.service.shared):
            presets["meetings"] = self.meeting_preset()
        seed = package.joinpath("web", "dist", "seed.json")
        presets["support"] = EnvironmentDefinition.model_validate_json(seed.read_bytes())
        assets = package.joinpath("data", "environments")
        for file in sorted(assets.iterdir(), key=lambda path: path.name):
            if file.name.endswith(".json"):
                ref = file.name.removesuffix(".json")
                if ref in presets:
                    raise ValueError(f"Duplicate built-in environment reference: {ref}")
                presets[ref] = EnvironmentDefinition.model_validate_json(file.read_bytes())
        for ref, preset in presets.items():
            if len(preset.test_points) < MIN_SUITE_WORKFLOWS:
                raise ValueError(f"Built-in environment {ref} must contain multiple workflows")
            preset.check()
        return presets

    def meeting_preset(self) -> EnvironmentDefinition:
        return EnvironmentDefinition(
            name="会议环境测试",
            description="一次加载全部会议测试点，验证创建、改期、取消、权限、冲突及故障恢复能力。",
            test_points=[
                EnvironmentPoint(
                    id=case.scenario,
                    name=MEETING_NAMES[case.scenario],
                    definition=self.service.shared[case.scenario],
                )
                for case in builtin_regressions()
            ],
        )

    async def package(self, owner: str, ref: str) -> EnvironmentDefinition:
        from trialoom.remote import ApiError

        if ref in self.presets:
            return self.presets[ref]
        if ":" not in ref:
            raise ApiError(400, "Unknown environment suite")
        template = await self.service.template(owner, ref)
        if isinstance(template, EnvironmentDefinition):
            return template
        return EnvironmentDefinition(
            name=template.scenario.scenario_id,
            description=template.scenario.task,
            required_capabilities=template.required_capabilities,
            test_points=[
                EnvironmentPoint(
                    id="legacy", name=template.scenario.scenario_id, definition=template
                )
            ],
        )

    async def save(self, suite: Suite, report: dict[str, Any] | None = None) -> None:
        summary = None
        if suite.status != "RUNNING":
            summary = self.summary(suite, report or await self.result(suite))
            self.idle_since.pop(suite.suite_id, None)

        def write() -> None:
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute(
                    "INSERT OR REPLACE INTO suites VALUES(?,?,?)",
                    (
                        suite.owner,
                        suite.suite_id,
                        suite.model_dump_json(),
                    ),
                )
                if summary is not None:
                    db.execute(
                        "INSERT OR REPLACE INTO suite_history VALUES(?,?)",
                        (suite.suite_id, json.dumps(summary)),
                    )

        await asyncio.to_thread(write)

    async def load(self, owner: str, sid: str) -> Suite:
        from trialoom.remote import ApiError

        record = self.records.get(sid)
        if record is not None and record.owner == owner:
            return record

        def read() -> Suite | None:
            with closing(sqlite3.connect(self.path)) as db:
                row = db.execute(
                    "SELECT body FROM suites WHERE owner=? AND id=?", (owner, sid)
                ).fetchone()
            return Suite.model_validate_json(row[0]) if row else None

        record = await asyncio.to_thread(read)
        if record is None:
            raise ApiError(404, "Unknown environment test")
        if record.status == "RUNNING":
            record.status = "INTERRUPTED"
        return record

    async def create(self, owner: str, request: SuiteStart) -> dict[str, Any]:
        from trialoom.remote import ApiError

        package = await self.package(owner, request.environment)
        package.check()
        if request.capabilities is not None:
            missing = sorted(set(package.capabilities()) - set(request.capabilities))
            if missing:
                raise ApiError(422, "NOT_APPLICABLE", missing_capabilities=missing)
        async with self.lock:
            if self.service.stopping:
                raise ApiError(503, "Service is shutting down")
            active = [s for s in self.records.values() if s.status == "RUNNING"]
            if (
                len(active) >= self.service.capacity
                or sum(s.owner == owner for s in active) >= self.service.per_user
            ):
                raise ApiError(429, "Active environment test limit reached")
            token, sid = secrets.token_urlsafe(32), uuid4().hex
            record = Suite(
                suite_id=sid,
                owner=owner,
                token_hash=fingerprint(token),
                agent_name=request.agent_name,
                environment=request.environment,
                name=package.name,
                capabilities=request.capabilities,
                required_capabilities=package.capabilities(),
                templates={
                    point.id: point.definition.model_copy(deep=True)
                    for point in package.test_points
                },
                points=[
                    Point(environment=point.id, name=point.name, repetition=r)
                    for r in range(1, request.repeat + 1)
                    for point in package.test_points
                ],
            )
            await self.save(record)
            self.records[sid] = record
            self.idle_since[sid] = monotonic()
            return {
                "suite_id": sid,
                "agent_token": token,
                "test_points": len(record.points),
                "status": "RUNNING",
            }

    async def next(self, suite: Suite) -> dict[str, Any]:
        from trialoom.remote import ApiError, Start

        async with self.lock:
            if suite.status != "RUNNING":
                return {"status": suite.status}
            current = self.current.get(suite.suite_id)
            if current and current["space_id"] in self.service.spaces:
                return {"status": "RUNNING", **current}
            if current:
                folder = self.service.root / suite.owner / current["space_id"]
                if not (folder / "finished").is_file():
                    raise ApiError(409, "Previous test point has no completed evidence")
            pending = next((p for p in suite.points if p.space_id is None), None)
            if pending is None:
                suite.status = "FINISHED"
                self.current.pop(suite.suite_id, None)
                await self.save(suite)
                return {"status": "FINISHED"}
            space = await self.service.start(
                suite.owner,
                Start(
                    environment=pending.environment,
                    agent_name=suite.agent_name,
                    capabilities=suite.capabilities,
                ),
                snapshot=suite.templates.get(pending.environment),
            )
            pending.space_id = space["space_id"]
            self.idle_since.pop(suite.suite_id, None)

            def point_finished(_: asyncio.Task[None]) -> None:
                current = self.current.get(suite.suite_id)
                if (
                    suite.status == "RUNNING"
                    and current
                    and current["space_id"] == space["space_id"]
                ):
                    self.idle_since[suite.suite_id] = monotonic()

            self.service.jobs[space["space_id"]].add_done_callback(point_finished)
            self.current[suite.suite_id] = {
                **space,
                "environment": pending.environment,
                "repetition": pending.repetition,
            }
            await self.save(suite)
            return {"status": "RUNNING", **self.current[suite.suite_id]}

    async def watch_idle(self) -> None:
        timeout = self.service.suite_idle_timeout
        while True:
            await asyncio.sleep(min(timeout, 1.0))
            async with self.lock:
                for sid, since in list(self.idle_since.items()):
                    if monotonic() - since < timeout or sid in self.model_jobs:
                        continue
                    suite = self.records[sid]
                    current = self.current.get(sid)
                    # A last successful point can finish before the agent's final /next.
                    if (
                        current
                        and all(p.space_id for p in suite.points)
                        and self.service.saved_summary(
                            self.service.root / suite.owner / current["space_id"]
                        ).get("execution_status")
                        == "OK"
                    ):
                        suite.status = "FINISHED"
                    else:
                        suite.status = "INTERRUPTED"
                        suite.stop_reason = "IDLE_TIMEOUT"
                    self.current.pop(sid, None)
                    await self.save(suite)

    async def cancel(self, suite: Suite) -> dict[str, Any]:
        from trialoom.remote import ApiError

        async with self.lock:
            if suite.status == "CANCELLED":
                return {"status": "CANCELLED"}
            if suite.status != "RUNNING":
                raise ApiError(409, "Environment test already closed")
            suite.status = "CANCELLED"
            current = self.current.pop(suite.suite_id, None)
            if current and current["space_id"] in self.service.spaces:
                await self.service.cancel(suite.owner, current["space_id"])
            await self.save(suite)
        return {"status": "CANCELLED"}

    async def result(self, suite: Suite) -> dict[str, Any]:
        # Disk reads yield to the event loop. Keep lifecycle metadata consistent with
        # the points/active-space snapshot even if execution finishes while reading.
        suite = suite.model_copy(deep=True)
        points = [p.model_copy() for p in suite.points]
        active = {sid: self.service.progress(s) for sid, s in self.service.spaces.items()}

        def read() -> dict[str, Any]:
            rows, assessments = [], []
            for point in points:
                row = {
                    **point.model_dump(),
                    "name": point.name or MEETING_NAMES.get(point.environment, point.environment),
                    "status": "PENDING",
                }
                if point.space_id:
                    folder = self.service.root / suite.owner / point.space_id
                    if point.space_id in active:
                        row.update(active[point.space_id])
                    elif (folder / "finished").is_file():
                        row.update(self.service.saved_summary(folder))
                        scoring = folder / "assessment.json"
                        if scoring.is_file():
                            assessment = Assessment.model_validate_json(
                                scoring.read_text(encoding="utf-8")
                            )
                            assessments.append(assessment)
                            row["run_id"] = assessment.run_id
                            row["blockers"] = assessment.blockers
                            row["minimum_score"] = assessment.rubric.minimum_score
                            row["goals"] = [
                                {
                                    "id": goal.id,
                                    "name": goal.name,
                                    "critical": goal.critical,
                                    "status": "UNVERIFIED"
                                    if not goal.evaluated
                                    else "COMPLETED"
                                    if goal.passed
                                    else "UNMET",
                                }
                                for goal in assessment.goals
                            ]
                    else:
                        row["status"] = "INTERRUPTED"
                rows.append(row)
            summary = aggregate(assessments)
            if len(assessments) != len(points) and summary["decision"] != "NOT_MET":
                summary["decision"] = "INSUFFICIENT_EVIDENCE"
            return {
                "suite_id": suite.suite_id,
                "name": suite.name,
                "environment": suite.environment,
                "declared_capabilities": suite.capabilities,
                "agent_name": suite.agent_name,
                "status": suite.status,
                "stop_reason": suite.stop_reason,
                "planned": len(points),
                "completed": sum(r["status"] in {"PASS", "FAIL", "ERROR"} for r in rows),
                "qualified_points": sum(a.qualified for a in assessments),
                "score": round(sum(a.score for a in assessments) / len(points), 2),
                "test_points": rows,
                "goal_summary": {
                    "completed": sum(
                        g.evaluated and g.passed for a in assessments for g in a.goals
                    ),
                    "unmet": sum(
                        g.evaluated and not g.passed for a in assessments for g in a.goals
                    ),
                    "unverified": sum(not g.evaluated for a in assessments for g in a.goals),
                    "unscored_points": len(points) - len(assessments),
                },
                "summary": summary,
            }

        return await asyncio.to_thread(read)

    async def run_model(self, suite: Suite, body: object) -> None:
        from trialoom.console import start_model

        try:
            while suite.status == "RUNNING" and not self.service.stopping:
                point = await self.next(suite)
                if point["status"] != "RUNNING":
                    break
                sid = point["space_id"]
                await start_model(self.service, suite.owner, sid, body)
                job = self.service.model_jobs.get(sid)
                if job is not None:
                    await asyncio.shield(job)
                result = self.service.saved_summary(self.service.root / suite.owner / sid)
                if result["status"] == "ERROR":
                    async with self.lock:
                        if suite.status == "RUNNING":
                            suite.status = "ERROR"
                            await self.save(suite)
                    break
        except Exception:
            async with self.lock:
                if suite.status == "RUNNING":
                    suite.status = "ERROR"
                    current = self.current.get(suite.suite_id)
                    if current and current["space_id"] in self.service.spaces:
                        await self.service.cancel(suite.owner, current["space_id"])
                    await self.save(suite)
        finally:
            self.model_jobs.pop(suite.suite_id, None)
            if isinstance(body, dict):
                body["api_key"] = ""

    async def dispatch(
        self, method: str, path: str, owner: str | None, key: str, body: object
    ) -> tuple[int, dict[str, Any]]:
        from trialoom.console import ModelRequest
        from trialoom.remote import ApiError

        if path.startswith("/v1/environment-suites"):
            if owner is None:
                raise ApiError(403, "User credential required")
            if method == "GET" and path == "/v1/environment-suites":
                return 200, await self.service.list_templates(owner, suites_only=True)
            ref = path.removeprefix("/v1/environment-suites/")
            if method == "GET":
                template: Definition | EnvironmentDefinition | None = self.presets.get(ref)
                visibility = "preset"
                if template is None and ref.startswith(("private:", "public:")):
                    template = await self.service.template(owner, ref)
                    visibility = ref.split(":", 1)[0]
                if (
                    isinstance(template, EnvironmentDefinition)
                    and len(template.test_points) >= MIN_SUITE_WORKFLOWS
                ):
                    return 200, {
                        **template.info(ref),
                        "visibility": visibility,
                        "definition": template.model_dump(mode="json"),
                    }
            raise ApiError(404, "Unknown environment suite")
        if (method, path) == ("GET", "/v1/suites/history"):
            if owner is None:
                raise ApiError(403, "User credential required")
            return 200, {"suites": await self.history(owner)}
        if path == "/v1/suites":
            if owner is None:
                raise ApiError(403, "User credential required")
            if method == "POST":
                return 201, await self.create(owner, SuiteStart.model_validate(body))
            if method == "GET":

                def ids() -> list[str]:
                    with closing(sqlite3.connect(self.path)) as db:
                        return [
                            row[0]
                            for row in db.execute(
                                "SELECT id FROM suites WHERE owner=? ORDER BY id", (owner,)
                            )
                        ]

                records = [
                    await self.result(await self.load(owner, sid))
                    for sid in await asyncio.to_thread(ids)
                ]
                return 200, {"suites": records}
            raise ApiError(405, "Method not allowed")
        match = re.fullmatch(r"/v1/suites/([a-f0-9]{32})/(next|check|result|cancel|model)", path)
        if match is None:
            raise ApiError(404, "Unknown environment test")
        sid, action = match.groups()
        if action in {"next", "check"} and method == "POST":
            record = self.records.get(sid)
            if (
                record is None
                or record.owner not in self.service.accounts.owners
                or not secrets.compare_digest(key, record.token_hash)
            ):
                raise ApiError(403, "Invalid or expired environment credential")
            if body != {}:
                raise ApiError(400, "Expected an empty object")
            if action == "check":
                from trialoom.environments.records import RecordEnvironment
                from trialoom.integrations.calendar import CalendarTools

                async def unavailable(*args: Any, **kwargs: Any) -> Any:
                    raise RuntimeError("Preflight never executes tools")

                tools = {}
                for ref, definition in record.templates.items():
                    tools[ref] = (
                        RecordEnvironment(definition.scenario).schemas()
                        if definition.scenario.environment_id == "records"
                        else CalendarTools(unavailable).schemas()
                    )
                return 200, {
                    "suite_id": sid,
                    "status": record.status,
                    "ready": record.status == "RUNNING" and sid not in self.model_jobs,
                    "managed_by_model": sid in self.model_jobs,
                    "required_capabilities": record.required_capabilities,
                    "declared_capabilities": record.capabilities,
                    "capability_check": "matched" if record.capabilities is not None else "unknown",
                    "tools": tools,
                }
            if sid in self.model_jobs:
                raise ApiError(409, "Environment test is managed by a model execution")
            return 200, await self.next(record)
        if owner is None:
            raise ApiError(403, "User credential required")
        record = await self.load(owner, sid)
        if action == "result" and method == "GET":
            return 200, await self.result(record)
        if action == "cancel" and method == "POST":
            if body != {}:
                raise ApiError(400, "Expected an empty object")
            return 200, await self.cancel(record)
        if action == "model" and method == "POST":
            request = ModelRequest.model_validate(body)
            try:
                request.validate_connection()
            except ModuleNotFoundError as exc:
                raise ApiError(503, "Install trialoom[agent] to use model API testing") from exc
            async with self.lock:
                if (
                    record.status != "RUNNING"
                    or sid in self.model_jobs
                    or any(p.space_id for p in record.points)
                ):
                    raise ApiError(409, "Start the model in a fresh environment test")
                self.model_jobs[sid] = asyncio.create_task(
                    self.run_model(record, request.model_dump())
                )
            return 202, {"status": "RUNNING"}
        raise ApiError(405, "Method not allowed")
