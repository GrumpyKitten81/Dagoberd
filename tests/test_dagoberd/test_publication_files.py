from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_issue_forms_require_sanitized_structured_reports():
    directory = ROOT / ".github" / "ISSUE_TEMPLATE"
    config = yaml.safe_load((directory / "config.yml").read_text(encoding="utf-8"))
    assert config["blank_issues_enabled"] is False
    for name in ("bug_report", "feature_request", "security_report"):
        form = yaml.safe_load((directory / f"{name}.yml").read_text(encoding="utf-8"))
        assert form["name"] and form["description"]
        assert "labels" not in form
        assert "public" in form["body"][0]["attributes"]["value"].lower()
        fields = [field for field in form["body"] if field["type"] == "textarea"]
        assert fields and all(field["validations"]["required"] for field in fields)
        privacy = next(field for field in form["body"] if field.get("id") == "privacy")
        assert all(option["required"] for option in privacy["attributes"]["options"])


def test_workflows_pin_actions_and_limit_credentials():
    for path in (ROOT / ".github" / "workflows").glob("*.yml"):
        workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert workflow["permissions"] == {"contents": "read"}
        for job in workflow["jobs"].values():
            if path.name != "release.yml":
                assert job.get("permissions", {"contents": "read"}) == {"contents": "read"}
            if "uses" in job:
                assert re.fullmatch(r"\./\.github/workflows/[\w-]+\.yml", job["uses"])
                called = yaml.safe_load((ROOT / job["uses"]).read_text(encoding="utf-8"))
                assert "workflow_call" in called[True]
                continue
            assert 0 < job["timeout-minutes"] <= 30
            for step in job["steps"]:
                if "uses" in step:
                    assert re.fullmatch(r"[\w/-]+@[0-9a-f]{40}", step["uses"])
                    if step["uses"].startswith("actions/checkout@"):
                        assert step["with"]["persist-credentials"] is False
                if "gh release upload" in step.get("run", ""):
                    assert "${{" not in step["run"]
                    assert step["env"]["RELEASE_TAG"]


def test_release_assets_require_quality_full_validation_and_independent_security():
    directory = ROOT / ".github" / "workflows"
    release = yaml.safe_load((directory / "release.yml").read_text(encoding="utf-8"))
    jobs = release["jobs"]
    assert set(jobs["artifacts"]["needs"]) == {"quality", "validation", "security"}
    assert "if" not in jobs["artifacts"]
    for name, filename in (("quality", "quality"), ("validation", "ci"), ("security", "security")):
        assert jobs[name]["uses"] == f"./.github/workflows/{filename}.yml"
        assert "if" not in jobs[name]
    validation = yaml.safe_load((directory / "ci.yml").read_text(encoding="utf-8"))
    assert validation[True]["workflow_call"]["inputs"]["full"]["default"] is True
    security = yaml.safe_load((directory / "security.yml").read_text(encoding="utf-8"))
    assert security[True]["workflow_call"]["inputs"]["audit"]["default"] is True
    assert "needs" not in security["jobs"]["dependency-audit"]
    assert security["jobs"]["dependency-audit"]["uses"] == "./.github/workflows/dependencies.yml"
