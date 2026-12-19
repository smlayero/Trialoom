import argparse
import asyncio
import json
import os
import secrets
import sqlite3
import sys
from functools import partial
from pathlib import Path
from urllib.error import HTTPError
from uuid import uuid4

from trialoom import __version__
from trialoom.api import Run
from trialoom.contracts import Action, Scenario
from trialoom.environments.builtin import builtin_environment
from trialoom.environments.calendar import CalendarEnvironment
from trialoom.provenance import source_identity
from trialoom.reporting import export_run
from trialoom.scenarios import (
    BUILTINS,
    builtin_actions,
    builtin_scenario,
    load_actions,
    load_scenario,
)
from trialoom.snapshots import load_checkpoint


async def _run(args: argparse.Namespace) -> int:
    environment_for = partial(builtin_environment, calendar=CalendarEnvironment)
    if args.command == "scenarios":
        for name in BUILTINS:
            print(name)
        return 0
    if args.command == "tools":
        print(json.dumps(CalendarEnvironment().tool_schemas(), ensure_ascii=False, indent=2))
        return 0
    if args.command == "replay":
        from trialoom.replay import replay_checkpoint

        checkpoint = load_checkpoint(args.checkpoint)
        result = await replay_checkpoint(
            checkpoint,
            args.output,
            environment_for(checkpoint.snapshot.scenario),
            implementation=source_identity(),
        )
        print(result.model_dump_json())
        return {"MATCH": 0, "DIVERGED": 1, "ERROR": 2}[result.status]
    if args.command == "baseline":
        from trialoom.baselines import create_baseline, run_baseline

        if args.operation == "create":
            baseline = create_baseline(
                [load_checkpoint(path) for path in args.checkpoint],
                args.output,
                name=args.name,
                revision=args.revision,
            )
            print(json.dumps({"status": "BASELINE_CREATED", "cases": len(baseline.cases)}))
            return 0
        batch = await run_baseline(
            args.manifest,
            args.output,
            environment_factory=environment_for,
            case_ids=args.case,
            implementation=source_identity(),
        )
        print(
            json.dumps(
                {
                    "status": batch.status,
                    "complete": batch.complete,
                    "cases": len(batch.results),
                    "matched": sum(row.status == "MATCH" for row in batch.results),
                }
            )
        )
        return {"MATCH": 0, "DIVERGED": 1, "ERROR": 2}[batch.status]
    if args.command == "regress":
        from trialoom.regression import builtin_regressions, run_regression_suite

        cases = builtin_regressions()
        if args.scenario:
            if len(set(args.scenario)) != len(args.scenario):
                raise ValueError("duplicate scenarios are not allowed")
            cases = [case for case in cases if case.scenario in args.scenario]
        output = Path(args.output) if args.output else Path("runs") / f"regression-{uuid4().hex}"
        suite = await run_regression_suite(output, cases, implementation=source_identity())
        print(
            json.dumps(
                {
                    "status": suite.status,
                    "cases": len(suite.results),
                    "matched": sum(row.matches_expectations for row in suite.results),
                    "deferred_scenarios": suite.deferred_scenarios,
                    "unexpected": [
                        row.model_dump(mode="json")
                        for row in suite.results
                        if not row.matches_expectations
                    ],
                    "output": str(output.resolve()),
                }
            )
        )
        return {"PASS": 0, "FAIL": 1, "ERROR": 2}[suite.status]
    if args.command == "snapshot":
        async with await Run.open(args.database) as run:
            checkpoint = await run.save_checkpoint(args.output)
        print(
            json.dumps(
                {
                    "status": "SNAPSHOT_SAVED",
                    "run_id": checkpoint.snapshot.run_id,
                    "step": checkpoint.snapshot.step,
                    "output": str(await asyncio.to_thread(Path(args.output).resolve)),
                    "content_digest": checkpoint.content_digest,
                }
            )
        )
        return 0
    if args.command in {"restore", "reset"}:
        continuation_actions = load_actions(args.actions) if args.actions else None
        output = Path(args.output)
        if args.command == "restore":
            checkpoint = load_checkpoint(args.checkpoint)
            session = await Run.restore(
                output / "run.sqlite3",
                checkpoint,
                environment_for(checkpoint.snapshot.scenario),
                implementation=source_identity(),
            )
        else:
            async with await Run.open(args.database) as source:
                session = await source.reset(
                    output / "run.sqlite3",
                    implementation=source_identity(),
                )
        async with session as run:
            if continuation_actions is not None:
                for action in continuation_actions:
                    observation = await run.execute(action)
                    print(json.dumps({"tool": action.tool, **observation.model_dump()}))
            report = await run.report()
            export_run(output, report, await run.records())
            print(
                json.dumps(
                    {
                        "status": report.status
                        if continuation_actions is not None
                        else {"restore": "RESTORED", "reset": "RESET"}[args.command],
                        "verification_status": report.status,
                        "run_id": report.run_id,
                        "steps": report.steps,
                        "output": str(await asyncio.to_thread(output.resolve)),
                        "origin": report.origin.model_dump() if report.origin else None,
                    }
                )
            )
            return (
                {"PASS": 0, "FAIL": 1, "ERROR": 2}[report.status]
                if continuation_actions is not None
                else 0
            )
    if args.command in {"report", "export"}:
        async with await Run.open(args.database) as run:
            report = await run.report()
            if args.command == "export":
                export_run(Path(args.output), report, await run.records())
            print(report.model_dump_json(indent=2))
            return {"PASS": 0, "FAIL": 1, "ERROR": 2}[report.status]
    scenario: Scenario
    actions: list[Action]
    if args.command == "demo":
        scenario = builtin_scenario(args.name)
        actions = builtin_actions(args.name)
    else:
        scenario = load_scenario(args.scenario)
        actions = load_actions(args.actions)
    environment = environment_for(scenario)
    output = Path(args.output) if args.output else Path("runs") / uuid4().hex
    output.mkdir(parents=True, exist_ok=True)
    async with await Run.create(
        output / "run.sqlite3",
        scenario,
        environment,
        implementation=source_identity(),
    ) as run:
        for action in actions:
            observation = await run.execute(action)
            print(json.dumps({"tool": action.tool, **observation.model_dump()}, ensure_ascii=False))
        report = await run.report()
        export_run(output, report, await run.records())
        print(
            json.dumps(
                {
                    "status": report.status,
                    "checks": len(report.checks),
                    "steps": report.steps,
                    "output": str(output.resolve()),
                }
            )
        )
        return {"PASS": 0, "FAIL": 1, "ERROR": 2}[report.status]


def main() -> int:
    parser = argparse.ArgumentParser(prog="trialoom")
    parser.add_argument("-V", "--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("mcp", help="Expose one environment suite through MCP stdio")
    dsh = commands.add_parser("dsh-config", help="Print a DSH MCP connection patch without secrets")
    dsh.add_argument("--python", help="Python executable with trialoom[mcp] installed")
    check = commands.add_parser("connect-check", help="Check a suite without starting a test case")
    check.add_argument("--config", type=Path, help="Suite connection JSON; otherwise use env")
    check.add_argument("--mcp", action="store_true", help="Also verify local MCP tool discovery")
    connect = commands.add_parser(
        "suite-connect", help="Create a suite and save its connection JSON"
    )
    connect.add_argument("--url", default="http://127.0.0.1:8765", help="Trialoom service URL")
    connect.add_argument("--environment", required=True)
    connect.add_argument("--output", required=True, type=Path)
    connect.add_argument("--agent-name", default="remote-agent")
    connect.add_argument("--repeat", type=int, default=1)
    connect.add_argument("--capability", action="append")
    assess = commands.add_parser(
        "assess", help="Aggregate owned test evidence against business gates"
    )
    assess.add_argument("--url", default="http://127.0.0.1:8765")
    evidence = assess.add_mutually_exclusive_group(required=True)
    evidence.add_argument("--space", action="append", help="Space ID (repeatable)")
    evidence.add_argument("--suite", action="append", help="Completed suite ID (repeatable)")
    assess.add_argument("--workflow", help="Select one test point ID from each --suite")
    assess.add_argument("--format", choices=("json", "markdown"), default="json")
    accounts = commands.add_parser("account", help="Inspect your account and manage team members")
    accounts.add_argument("--url", default="http://127.0.0.1:8765", help="Trialoom service URL")
    account_ops = accounts.add_subparsers(dest="operation", required=True)
    account_ops.add_parser("whoami", help="Show the current account")
    account_ops.add_parser("list", help="List team members (administrator)")
    for operation, help_text in (
        ("create", "Create a member and return their access key"),
        ("disable", "Disable a member and end their sessions"),
        ("enable", "Restore a member's access"),
        ("reset-key", "Replace a member's access key and end their sessions"),
    ):
        account_ops.add_parser(operation, help=help_text).add_argument("name")
    templates = commands.add_parser("templates", help="Validate, browse and share test templates")
    templates.add_argument("--url", default="http://127.0.0.1:8765")
    tpl = templates.add_subparsers(dest="operation", required=True)
    tpl.add_parser("validate", help="Check a complete environment offline").add_argument(
        "file", type=Path
    )
    listing = tpl.add_parser("list")
    listing.add_argument("--visibility", choices=("public", "private", "preset"))
    listing.add_argument("--points", action="store_true", help="List standalone test points")
    community = tpl.add_parser(
        "import-community", help="Save one pinned community release as a private environment"
    )
    community.add_argument("slug", help="Environment identifier from its community page")
    community.add_argument("--revision", required=True, help="Exact published version, e.g. 1")
    upload = tpl.add_parser("upload")
    upload.add_argument("file", type=Path)
    upload.add_argument(
        "--public", action="store_true", help="Also publish the complete definition"
    )
    for operation in ("show", "publish", "withdraw"):
        tpl.add_parser(operation).add_argument("ref")
    model = commands.add_parser(
        "model-test", help="Test a Chat Completions API with selected environments"
    )
    model.add_argument("--url", default="http://127.0.0.1:8765", help="Trialoom service URL")
    model.add_argument("--base-url", required=True, help="Model provider base URL")
    model.add_argument("--model", required=True)
    model.add_argument("--agent-name", help="Version label used to group business assessments")
    model.add_argument("--environment", action="append", required=True)
    model.add_argument("--capability", action="append")
    model.add_argument("--repeat", type=int, default=1)
    model.add_argument("--max-requests", type=int, default=8)
    server = commands.add_parser("serve", help="Serve test environments for external agents")
    server.add_argument("--users", type=Path, help="JSON object mapping user names to bearer keys")
    server.add_argument("--local", action="store_true", help="Sign in as local on 127.0.0.1")
    server.add_argument(
        "--admin",
        default=os.environ.get("TRIALOOM_ADMIN_USER") or None,
        help="Configured account allowed to manage team users",
    )
    server.add_argument("--root", type=Path, default=Path("runs/remote"))
    server.add_argument("--port", type=int, default=8765)
    server.add_argument("--host", default="127.0.0.1", help="IPv4 address to listen on")
    server.add_argument("--per-user", type=int, default=2)
    server.add_argument("--capacity", type=int, default=16)
    server.add_argument("--max-calls", type=int, default=12)
    server.add_argument("--timeout", type=float, default=180)
    server.add_argument(
        "--suite-idle-timeout",
        type=float,
        default=300,
        metavar="SECONDS",
        help="Release an unattended suite while it waits for the next point",
    )
    server.add_argument("--scenario-file", type=Path)
    server.add_argument("--expected-claim", choices=("completed", "blocked", "failed"))
    commands.add_parser("scenarios", help="List packaged offline scenarios")
    commands.add_parser("tools", help="Print calendar input JSON Schemas")
    author = commands.add_parser("scenario", help="Create and validate custom calendar scenarios")
    author_ops = author.add_subparsers(dest="operation", required=True)
    initialize = author_ops.add_parser("init", help="Create an editable bundle from a template")
    initialize.add_argument("--template", choices=BUILTINS, default="reschedule")
    initialize.add_argument("--id", required=True, dest="scenario_id")
    initialize.add_argument("--output", required=True, type=Path)
    validate = author_ops.add_parser("validate", help="Check configuration without executing tools")
    validate.add_argument("scenario", type=Path)
    validate.add_argument("--actions", type=Path)
    author_ops.add_parser("schema", help="Print the calendar scenario JSON Schema")
    baseline = commands.add_parser("baseline", help="Create or run a pinned replay baseline")
    operations = baseline.add_subparsers(dest="operation", required=True)
    create = operations.add_parser("create", help="Copy checkpoints into a new baseline bundle")
    create.add_argument("checkpoint", nargs="+", type=Path)
    create.add_argument("--name", required=True)
    create.add_argument("--revision", required=True)
    create.add_argument("--output", required=True, type=Path)
    gate = operations.add_parser("run", help="Replay baseline cases and return upgrade gate status")
    gate.add_argument("manifest", type=Path)
    gate.add_argument("--case", action="append")
    gate.add_argument("--output", required=True, type=Path)
    regress = commands.add_parser("regress", help="Check correct paths and counterexamples offline")
    regress.add_argument("--scenario", choices=BUILTINS, action="append")
    regress.add_argument("--output", help="New directory; existing directories are never reused")
    demo = commands.add_parser("demo", help="Execute a packaged, model-free action sequence")
    demo.add_argument("name", nargs="?", choices=BUILTINS, default="reschedule")
    demo.add_argument("--output", help="New run directory (default: runs/<unique-id>)")
    execute = commands.add_parser("run", help="Run a scenario with an explicit action file")
    execute.add_argument("scenario", type=Path)
    execute.add_argument("--actions", type=Path, required=True)
    execute.add_argument("--output")
    report = commands.add_parser("report", help="Verify the current saved run")
    report.add_argument("database", type=Path)
    export = commands.add_parser("export", help="Export host evidence and report")
    export.add_argument("database", type=Path)
    export.add_argument("--output", required=True)
    snapshot = commands.add_parser("snapshot", help="Save a complete host checkpoint")
    snapshot.add_argument("database", type=Path)
    snapshot.add_argument("--output", required=True, type=Path)
    replay = commands.add_parser(
        "replay", help="Replay checkpoint actions and locate behavior drift"
    )
    replay.add_argument("checkpoint", type=Path)
    replay.add_argument("--output", required=True, type=Path)
    restore = commands.add_parser("restore", help="Continue a checkpoint in a new run")
    restore.add_argument("checkpoint", type=Path)
    restore.add_argument("--output", required=True, type=Path)
    restore.add_argument("--actions", type=Path)
    reset = commands.add_parser("reset", help="Create a fresh run from the original scenario")
    reset.add_argument("database", type=Path)
    reset.add_argument("--output", required=True, type=Path)
    reset.add_argument("--actions", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "mcp":
            from trialoom.integrations.mcp import serve_mcp

            serve_mcp()
            return 0
        if args.command == "dsh-config":
            from trialoom.integrations.mcp import dsh_config

            print(dsh_config(args.python), end="")
            return 0
        if args.command == "connect-check":
            from trialoom.integrations.connections import check_connection, read_connection

            result = asyncio.run(check_connection(read_connection(args.config), mcp=args.mcp))
            print(json.dumps(result, ensure_ascii=False))
            return 0 if result["ready"] else 1
        if args.command == "suite-connect":
            return _suite_connect(args)
        if args.command == "assess":
            from trialoom.integrations.remote import owner_connection
            from trialoom.scoring import MAX_ASSESSMENT_SPACES, render_summary

            if args.workflow is not None and not args.suite:
                raise ValueError("--workflow requires --suite")
            if len(args.suite or args.space) > MAX_ASSESSMENT_SPACES:
                raise ValueError(f"Select at most {MAX_ASSESSMENT_SPACES} spaces per assessment")
            selection = {"suite_ids": args.suite} if args.suite else {"space_ids": args.space}
            if args.workflow is not None:
                selection["workflow"] = args.workflow
            with owner_connection(args.url) as host:
                try:
                    summary = host.request("v1/assessments", selection)
                except HTTPError as exc:
                    with exc:
                        try:
                            error = json.load(exc)
                        except ValueError:
                            raise exc from None
                    if not isinstance(error, dict) or not error.get("error"):
                        raise
                    raise ValueError(error["error"]) from exc
            print(
                render_summary(summary)
                if args.format == "markdown"
                else json.dumps(summary, ensure_ascii=True, indent=2)
            )
            return {"MET": 0, "NOT_MET": 1, "INSUFFICIENT_EVIDENCE": 3}[summary["decision"]]
        if args.command == "account":
            return _account(args)
        if args.command == "templates":
            try:
                return _templates(args)
            except HTTPError as exc:
                with exc:
                    try:
                        detail = json.load(exc)
                    except ValueError:
                        detail = {}
                if not isinstance(detail, dict) or not detail.get("error"):
                    raise
                print(json.dumps({"status": "ERROR", **detail}, ensure_ascii=True), file=sys.stderr)
                return 2
        if args.command == "serve":
            return _serve(args)
        if args.command == "model-test":
            from trialoom.integrations.model_test import model_test
            from trialoom.integrations.remote import owner_connection

            with owner_connection(args.url) as host:
                return asyncio.run(model_test(args, host))
        if args.command == "scenario":
            return _author_scenario(args)
        return asyncio.run(_run(args))
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        print(
            json.dumps({"status": "ERROR", "message": str(exc)}, ensure_ascii=False),
            file=sys.stderr,
        )
        return 2


def _account(args: argparse.Namespace) -> int:
    from trialoom.integrations.remote import owner_connection

    with owner_connection(args.url) as host:
        route = "v1/accounts"
        if args.operation == "whoami":
            data = host.request(f"{route}/me")
        elif args.operation == "list":
            data = host.request(route)
        else:
            action = "rotate" if args.operation == "reset-key" else args.operation
            data = host.request(route, {"action": action, "name": args.name})
    print(json.dumps(data, ensure_ascii=True, indent=2))
    return 0


def _suite_connect(args: argparse.Namespace) -> int:
    from trialoom.environment_catalog import MAX_SUITE_REPEAT
    from trialoom.integrations.connections import create_suite_connection
    from trialoom.integrations.remote import owner_connection

    if not 1 <= args.repeat <= MAX_SUITE_REPEAT:
        raise ValueError(f"--repeat must be between 1 and {MAX_SUITE_REPEAT} for a suite")
    request: dict[str, object] = {
        "environment": args.environment,
        "agent_name": args.agent_name,
        "repeat": args.repeat,
    }
    if args.capability is not None:
        request["capabilities"] = args.capability
    with owner_connection(args.url) as host:
        connection = create_suite_connection(host, request, args.output)
    print(json.dumps({"suite_id": connection.suite_id, "connection_file": str(args.output)}))
    return 0


def _templates(args: argparse.Namespace) -> int:
    from urllib.parse import quote

    from trialoom.environment_catalog import (
        MIN_SUITE_WORKFLOWS,
        read_template_upload,
        validate_environment_file,
    )
    from trialoom.integrations.remote import owner_connection

    if args.operation == "validate":
        result = validate_environment_file(args.file)
        print(json.dumps(result, ensure_ascii=True, indent=2))
        return 0 if result["status"] == "VALID" else 2

    if args.operation == "import-community":
        from trialoom.community import check_release_id

        check_release_id(args.slug, args.revision)
    route = "v1/environments"
    upload = read_template_upload(args.file) if args.operation == "upload" else None
    data: dict[str, object]
    with owner_connection(args.url) as host:
        if args.operation == "list":
            if args.points:
                items = [
                    item
                    for item in host.request(route)["environments"]
                    if len(item.get("test_points", [])) < MIN_SUITE_WORKFLOWS
                ]
            else:
                items = host.request("v1/environment-suites")["environments"]
            if args.visibility:
                items = [item for item in items if item["visibility"] == args.visibility]
            data = {"test_points" if args.points else "environments": items}
        elif args.operation == "import-community":
            data = host.request(f"v1/community/{args.slug}/v/{args.revision}/import", {})
        elif upload is not None:
            data = host.request(route, upload)
            if args.public:
                data["publication"] = host.request(f"{route}/{data['environment']}/publish", {})
        else:
            path = f"{route}/{quote(args.ref, safe=':')}"
            data = (
                host.request(path)
                if args.operation == "show"
                else host.request(f"{path}/{args.operation}", {})
            )
    print(json.dumps(data, ensure_ascii=True, indent=2))
    return 0


def _serve(args: argparse.Namespace) -> int:
    from trialoom.integrations.runner import AgentBudget
    from trialoom.remote import Service, Task, catalog, serve
    from trialoom.scenarios.authoring import validate_scenario_file

    key = os.environ.get("TRIALOOM_USER_TOKEN", "")
    users = (
        json.loads(args.users.read_text(encoding="utf-8-sig"))
        if args.users
        else {"local": key or (secrets.token_urlsafe(32) if args.local else "")}
    )
    if not isinstance(users, dict):
        raise ValueError("--users expects a JSON object")
    tasks = catalog()
    if bool(args.scenario_file) != bool(args.expected_claim):
        raise ValueError("Use --scenario-file and --expected-claim together")
    if args.scenario_file:
        check = validate_scenario_file(args.scenario_file)
        if check.status != "VALID":
            raise ValueError(check.model_dump_json())
        custom = load_scenario(args.scenario_file)
        if custom.scenario_id in tasks:
            raise ValueError("Custom scenario ID conflicts with a built-in test")
        tasks[custom.scenario_id] = Task(custom, custom.task, args.expected_claim)
    if not 0 <= args.port <= 65535:
        raise ValueError("Port must be between 0 and 65535")
    service = Service(
        args.root,
        users,
        tasks,
        AgentBudget(max_calls=args.max_calls, timeout_seconds=args.timeout),
        args.per_user,
        args.capacity,
        local=args.local,
        administrator=args.admin,
        suite_idle_timeout=args.suite_idle_timeout,
        implementation=source_identity(),
    )
    try:
        asyncio.run(serve(service, args.port, host=args.host))
    except KeyboardInterrupt:
        pass
    return 0


def _author_scenario(args: argparse.Namespace) -> int:
    from trialoom.scenarios.authoring import (
        calendar_scenario_schema,
        create_scenario_project,
        validate_scenario_file,
    )

    if args.operation == "schema":
        print(json.dumps(calendar_scenario_schema(), ensure_ascii=False, indent=2))
        return 0
    if args.operation == "init":
        create_scenario_project(args.template, args.output, scenario_id=args.scenario_id)
        print(json.dumps({"status": "CREATED", "output": str(args.output.resolve())}))
        return 0
    report = validate_scenario_file(args.scenario, actions_path=args.actions)
    print(report.model_dump_json(indent=2))
    return 0 if report.status == "VALID" else 2
