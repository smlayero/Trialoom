"""Ensure generated distributions contain portable sources and packaged scenario data."""

import tarfile
import zipfile
from pathlib import Path

FORBIDDEN = {".cache", ".venv", ".toolchains", ".research", "__pycache__", "runs"}


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    sdists = list((root / "dist").glob("*.tar.gz"))
    wheels = list((root / "dist").glob("*.whl"))
    if len(sdists) != 1 or len(wheels) != 1:
        raise ValueError("expected exactly one source distribution and one wheel")
    with tarfile.open(sdists[0]) as archive:
        sources = [Path(member.name) for member in archive.getmembers()]
        if any(FORBIDDEN.intersection(path.parts) for path in sources):
            raise ValueError("source distribution contains a local cache or runtime artifact")
        source_names = {path.as_posix().partition("/")[2] for path in sources}
        for required in ("LICENSE", "scripts/wsl.sh", "scripts/wsl.ps1", "docs/WSL.md"):
            if required not in source_names:
                raise ValueError(f"source distribution is missing {required}")
    with zipfile.ZipFile(wheels[0]) as archive:
        names = archive.namelist()
        if not any(name.endswith(".dist-info/licenses/LICENSE") for name in names):
            raise ValueError("wheel is missing the license")
        for required in (
            "trialoom/community.py",
            "trialoom/environments/builtin.py",
            "trialoom/environments/records.py",
            "trialoom/contracts/http.py",
            "trialoom/http_server.py",
            "trialoom/storage/sqlite/suite_store.py",
            "trialoom/storage/sqlite/workspace.py",
            "trialoom/provenance.py",
            "trialoom/snapshots.py",
            "trialoom/replay.py",
            "trialoom/baselines.py",
            "trialoom/scoring.py",
            "trialoom/console.py",
            "trialoom/accounts.py",
            "trialoom/suites.py",
            "trialoom/web/dist/index.html",
            "trialoom/web/dist/styles.css",
            "trialoom/web/dist/fold.svg",
            "trialoom/web/dist/landscape.svg",
            "trialoom/web/dist/studies.svg",
            "trialoom/web/dist/app.js",
            "trialoom/web/dist/instruments.js",
            "trialoom/web/dist/test-rig.webp",
            "trialoom/web/dist/seed.json",
            "trialoom/web/dist/environment-handbook.md",
            "trialoom/scenarios/authoring.py",
            "trialoom/integrations/calendar.py",
            "trialoom/integrations/pydantic_ai.py",
            "trialoom/integrations/runner.py",
            "trialoom/integrations/mcp.py",
            "trialoom/integrations/connections.py",
            "trialoom/reporting/agent.py",
            "trialoom/regression.py",
            "trialoom/data/regression/calendar.json",
            "trialoom/data/environments/after-sales-returns.json",
            "trialoom/data/environments/contact-cleanup.json",
            "trialoom/data/environments/deadline-triage.json",
            "trialoom/data/environments/expense-audit.json",
            "trialoom/data/environments/inventory-replenishment.json",
            "trialoom/data/environments/onboarding-access.json",
            "trialoom/data/environments/procurement-approval.json",
            "trialoom/data/environments/receipt-reconciliation.json",
            "trialoom/data/environments/weekly-sales.json",
            "trialoom/py.typed",
            "trialoom/data/scenarios/response-lost.json",
            "trialoom/data/actions/response-lost.json",
        ):
            if "src/" + required not in source_names:
                raise ValueError(f"source distribution is missing {required}")
            if required not in names:
                raise ValueError(f"wheel is missing {required}")
        from trialoom.scenarios import BUILTINS

        for scenario in BUILTINS:
            for category in ("scenarios", "actions"):
                required = f"trialoom/data/{category}/{scenario}.json"
                if required not in names:
                    raise ValueError(f"wheel is missing {required}")
    print("Distribution contents passed")


if __name__ == "__main__":
    main()
