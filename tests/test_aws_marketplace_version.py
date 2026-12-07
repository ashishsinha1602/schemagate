"""The change set publish.yml sends AWS Marketplace for each release.

The container listing (AWS Marketplace, "schemagate - Text-to-SQL MCP Server")
was created by hand at 1.25.0. Every release after that adds a version through
scripts/aws_marketplace_version.py; these tests pin what that version looks
like, because a wrong one is only discovered by AWS, after the image scan,
and a listed version cannot be edited -- only restricted.
"""
from __future__ import annotations

import importlib.util
import json
import pathlib
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "aws_marketplace_version.py"
REPO = "709825985650.dkr.ecr.us-east-1.amazonaws.com/xmagnet/schemagate"
PRODUCT = "prod-io6w642pcolzm"


def _load():
    spec = importlib.util.spec_from_file_location("aws_marketplace_version", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _details(tag: str = "v1.26.0") -> dict:
    (change,) = _load().change_set(PRODUCT, tag, REPO)
    assert change["ChangeType"] == "AddDeliveryOptions"
    assert change["Entity"] == {"Type": "ContainerProduct@1.0", "Identifier": PRODUCT}
    return change["DetailsDocument"]


def test_the_version_is_the_tag_without_its_v():
    d = _details("v1.26.0")
    assert d["Version"]["VersionTitle"] == "1.26.0"
    assert "releases/tag/v1.26.0" in d["Version"]["ReleaseNotes"]


def test_the_image_is_pinned_to_the_release_never_latest():
    ecr = _details("v1.26.0")["DeliveryOptions"][0]["Details"]["EcrDeliveryOptionDetails"]
    assert ecr["ContainerImages"] == [f"{REPO}:1.26.0"]
    assert "latest" not in json.dumps(ecr)


def test_the_usage_instructions_run_the_image_being_listed():
    ecr = _details("v1.26.0")["DeliveryOptions"][0]["Details"]["EcrDeliveryOptionDetails"]
    usage = ecr["UsageInstructions"]
    assert usage.count(f"{REPO}:1.26.0") == 2  # the web app and the MCP server
    assert "{" not in usage and "}" not in usage  # every placeholder filled
    assert len(usage) <= 4000  # Marketplace's limit


def test_field_limits_marketplace_enforces():
    opt = _details()["DeliveryOptions"][0]
    ecr = opt["Details"]["EcrDeliveryOptionDetails"]
    assert len(opt["DeliveryOptionTitle"]) <= 72
    assert len(ecr["Description"]) <= 1000
    assert set(ecr["CompatibleServices"]) <= {"ECS", "EKS", "ECS-Anywhere", "EKS-Anywhere"}


@pytest.mark.parametrize("tag", ["1.26.0", "latest", "v1", "vx.y.z", ""])
def test_a_tag_that_is_not_a_release_is_refused(tag):
    with pytest.raises(ValueError):
        _load().change_set(PRODUCT, tag, REPO)


def test_a_repository_that_already_carries_a_tag_is_refused():
    with pytest.raises(ValueError):
        _load().change_set(PRODUCT, "v1.26.0", REPO + ":latest")


def test_a_product_id_that_is_not_one_is_refused():
    with pytest.raises(ValueError):
        _load().change_set("schemagate", "v1.26.0", REPO)


def test_the_command_line_prints_json_the_cli_accepts():
    out = subprocess.run([sys.executable, str(SCRIPT), PRODUCT, "v1.26.0", REPO],
                         capture_output=True, text=True, check=True).stdout
    (change,) = json.loads(out)
    assert change["DetailsDocument"]["Version"]["VersionTitle"] == "1.26.0"


def test_the_template_matches_what_was_listed_by_hand_at_1_25_0():
    """1.25.0 went in through the console; the template is that same text, so
    the first automated release reads like the first hand-made one."""
    ecr = _details("v1.25.0")["DeliveryOptions"][0]["Details"]["EcrDeliveryOptionDetails"]
    assert ecr["Description"].startswith("One container image with the schemagate web app (port 8770)")
    assert ecr["UsageInstructions"].startswith("1. Sign in to the AWS Marketplace registry:\n")
    assert ecr["UsageInstructions"].endswith("Documentation: https://github.com/ashishsinha1602/schemagate")
