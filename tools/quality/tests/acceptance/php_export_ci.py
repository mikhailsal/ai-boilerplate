"""Exercise the main gate of a PHP export on a GitHub-hosted runner."""

import os
import subprocess
import sys
from pathlib import Path

import yaml

from quality.boundedio import load_json, load_xml, read_bounded
from quality.ci.workflow import jobs, mapping, steps
from quality.policy import load_policy
from quality.process import Command, run
from quality.testing.junit import parse_junit
from quality.testing.model import Outcome
from quality.testkit.gitrepo import GitRepo
from quality.testkit.phpproject import php_project

WORKFLOW = ".github/workflows/quality.yml"
SMOKE_WORKFLOW = ".github/workflows/php-export.yml"
COMPONENT = "shop"


def prepare_project(repo: GitRepo) -> tuple[str, str]:
    """Arrange the two parents of the PR merge in the exported repository."""
    project = repo.path
    subprocess.run(("./quality", "bootstrap", "--core-only"), cwd=project, check=True)
    repo.git("switch", "-c", "php-fixture")
    component_path = f"apps/{COMPONENT}"
    php_project(project / component_path)
    subprocess.run(
        (
            "./quality",
            "component",
            "add",
            component_path,
            "--no-boundary-reason",
            "Pure calculations without a boundary.",
        ),
        cwd=project,
        check=True,
    )
    root = repo.git("rev-parse", "HEAD").strip()
    head = repo.commit_all("Add a PHP component")
    repo.git("switch", "--detach", root)
    readme = project / "README.md"
    readme.write_text(
        readme.read_text(encoding="utf-8").rstrip() + "\n\nPHP export fixture.\n", encoding="utf-8"
    )
    base = repo.commit_all("Describe the export fixture")
    repo.git("merge", "--no-ff", "--no-edit", head)
    return base, head


def gate_script(project: Path) -> str:
    """Read the real run step from the exported workflow."""
    document = mapping(yaml.safe_load((project / WORKFLOW).read_text(encoding="utf-8")))
    assert document is not None
    scripts = [step.get("run") for step in steps(jobs(document)["gate"])]
    matches = [
        script for script in scripts if isinstance(script, str) and "./quality gate " in script
    ]
    assert len(matches) == 1, "expected exactly one exported main gate script"
    return matches[0]


def run_gate(repo: GitRepo, head: str) -> None:
    """Run the exported gate step as Bash with the pull request environment."""
    env = {
        **os.environ,
        "EVENT": "pull_request",
        "TESTED": repo.head(),
        "PR_HEAD": head,
        "QUEUE_BASE": "",
        "QUEUE_HEAD": "",
        "PUSH_BEFORE": "",
        "BASELINE": str(repo.path / "absent-baseline.json"),
    }
    result = run(
        Command(
            (
                "bash",
                "--noprofile",
                "--norc",
                "-ex",
                "-o",
                "pipefail",
                "-c",
                gate_script(repo.path),
            ),
            cwd=repo.path,
            env=env,
            timeout=3300,
        )
    )
    sys.stdout.write(result.stdout_text())
    trace = result.stderr_text()
    sys.stderr.write(trace)
    assert result.ok, "the exported main gate failed"
    installs = [
        line.split() for line in trace.splitlines() if line.startswith("+ sudo apt-get install ")
    ]
    assert len(installs) == 1, "expected one real PHP package installation"
    assert {"php8.4-cli", "php8.4-xdebug"} <= set(installs[0])
    assert "php8.4-pcov" not in installs[0], "PCOV is only for the maintainer workflow"


def verify_reports(repo: GitRepo, base: str, head: str) -> None:
    """Check the tested tree, the actual PHPUnit result and Xdebug branch coverage."""
    reports = repo.path / "reports"
    report = mapping(load_json(reports / "report.json"))
    assert report is not None and report["exit_code"] == 0
    assert report["candidate"] == {
        "stage": "merge",
        "lane": "main",
        "queue": False,
        "base": base,
        "head": head,
        "tested": repo.head(),
        "tree": repo.git("rev-parse", "HEAD^{tree}").strip(),
        "base_tree": repo.git("rev-parse", f"{base}^{{tree}}").strip(),
    }
    assert isinstance(tested := report["tested"], list) and COMPONENT in tested
    junit = reports / "junit" / COMPONENT / "unit.xml"
    cases = parse_junit(read_bounded(junit), str(junit)).cases
    assert len(cases) == 1 and cases[0].name.endswith("::testSign")
    assert cases[0].outcome is Outcome.PASSED
    coverage = load_xml(reports / "coverage" / COMPONENT / "unit.cobertura.xml")
    for counter in ("lines", "branches"):
        assert (
            0
            < int(coverage.attrib[f"{counter}-covered"])
            == int(coverage.attrib[f"{counter}-valid"])
        )
    assert (reports / "native" / COMPONENT / "unit" / "clover.xml").is_file()


def main(project: Path, template_sha: str) -> None:
    """Verify that the exported gate provisions PHP and tests the fixture."""
    repo = GitRepo(project, project.with_name(f"{project.name}-home"))
    repo.home.mkdir()
    trailer = repo.git("log", "-1", "--format=%(trailers:key=Quality-Template,valueonly)")
    assert trailer.strip() == template_sha
    policy = load_policy(project).policy
    assert policy is not None and policy.repository.mode == "project"
    assert not (project / SMOKE_WORKFLOW).exists()
    base, head = prepare_project(repo)
    run_gate(repo, head)
    verify_reports(repo, base, head)


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve(), sys.argv[2])
