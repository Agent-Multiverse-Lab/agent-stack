import json
import os
import runpy
import subprocess
from xml.etree import ElementTree

import pytest
import yaml

from test import PROJECT_ROOT

report = runpy.run_path(str(PROJECT_ROOT / ".github/workflows/scripts/test_results.py"))["main"]


@pytest.mark.parametrize(("outcome", "offline", "services"), [
    ("", 0, 0), ("<skipped/>", 0, 1), ("<failure>private</failure>", 1, 1), ("<error/>", 1, 1),
])
def test_ci_keeps_durations_without_payload(tmp_path, monkeypatch, outcome, offline, services):
    monkeypatch.setenv("TEST_REPORT_DIR", str(tmp_path))
    xml = tmp_path / "raw"
    xml.write_text(f'<testsuite><testcase name="test_case[private]" time="1.2">{outcome}<system-out>private</system-out></testcase></testsuite>')
    assert report("offline", xml) == offline
    assert report("services", xml, "--deselect=test/local") == services
    output = tmp_path / "services.xml"
    assert "private" not in output.read_text()
    assert ElementTree.parse(output).find("testcase").get("time") == "1.2"
    assert (tmp_path / "services.txt").read_text().splitlines() == ["--deselect=test/local", "1.200s .test_case"]


def test_empty_report_does_not_pass(tmp_path, monkeypatch):
    monkeypatch.setenv("TEST_REPORT_DIR", str(tmp_path))
    xml = tmp_path / "raw"
    xml.write_text("<testsuite/>")
    assert report("e2e-api", xml) == 1


def test_parameterized_reports_retain_separate_cases(tmp_path, monkeypatch):
    monkeypatch.setenv("TEST_REPORT_DIR", str(tmp_path))
    source = tmp_path / "raw"
    source.write_text('<testsuite><testcase name="stream[alpha]"/><testcase name="stream[beta]"/></testsuite>')
    assert report("services", source) == 0
    names = [case.get("name") for case in ElementTree.parse(tmp_path / "services.xml").iter("testcase")]
    assert names == ["stream", "stream #2"]


def test_ci_tests_and_reports_are_required():
    jobs = yaml.safe_load((PROJECT_ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    required = jobs.pop("required")
    assert required["if"] == "always()" and set(required["needs"]) == set(jobs)
    assert set(jobs["system"]["strategy"]["matrix"]["suite"]) == {"e2e-api", "browser", "storage", "performance"}
    assert set(jobs["system"]["services"]) == {"postgres", "redis"}
    for group in ("backend-tests", "sandbox-integration", "frontend", "system"):
        upload, = [step for step in jobs[group]["steps"] if step.get("uses", "").startswith("actions/upload-artifact@")]
        assert upload["if"] == "always()" and upload["with"]["if-no-files-found"] == "error"


@pytest.mark.parametrize("outcome", ["success", "failure", "skipped", "cancelled"])
def test_ci_gate_checks_every_result(outcome):
    jobs = yaml.safe_load((PROJECT_ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    script = jobs["required"]["steps"][-1]["run"]
    results = {"frontend": {"result": "success"}, "system": {"result": outcome}}
    run = subprocess.run(["bash", "-e", "-c", script], env={**os.environ, "RESULTS": json.dumps(results)})
    assert run.returncode == (0 if outcome == "success" else 1)
