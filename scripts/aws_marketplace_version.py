"""Print the AWS Marketplace change set that adds one release to the schemagate container listing.

    python scripts/aws_marketplace_version.py PRODUCT_ID TAG REPOSITORY_URI > changeset.json

publish.yml (job ``aws``) runs this after the release image is copied into the
Marketplace registry, then hands the output to ``aws marketplace-catalog
start-change-set``. The listing text lives in .github/aws-marketplace-version.json.

Marketplace refuses a ``latest`` tag in a delivery option and wants every
version title unique, so the image is pinned to the release's own version and
the version title is that version: a rerun of the same release is refused by
Marketplace rather than silently listed twice (the workflow checks first).
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

TEMPLATE = Path(__file__).resolve().parent.parent / ".github" / "aws-marketplace-version.json"
_TAG = re.compile(r"^v(\d+\.\d+\.\d+(?:[.-]?[0-9A-Za-z.]+)?)$")


def change_set(product_id: str, tag: str, repository: str, template: Path = TEMPLATE) -> list[dict]:
    m = _TAG.match(tag)
    if not m:
        raise ValueError(f"not a release tag: {tag!r} (expected v1.2.3)")
    if not re.fullmatch(r"prod-[a-z0-9]+", product_id):
        raise ValueError(f"not a Marketplace product id: {product_id!r}")
    if ":" in repository.rsplit("/", 1)[-1]:
        raise ValueError(f"repository must not carry a tag: {repository!r}")
    version = m.group(1)
    image = f"{repository}:{version}"
    t = json.loads(template.read_text("utf-8"))

    def fill(s: str) -> str:
        return s.replace("{version}", version).replace("{tag}", tag).replace("{image}", image)

    return [{
        "ChangeType": "AddDeliveryOptions",
        "Entity": {"Type": "ContainerProduct@1.0", "Identifier": product_id},
        "DetailsDocument": {
            "Version": {"VersionTitle": version, "ReleaseNotes": fill(t["ReleaseNotes"])},
            "DeliveryOptions": [{
                "DeliveryOptionTitle": fill(t["DeliveryOptionTitle"]),
                "Details": {"EcrDeliveryOptionDetails": {
                    "ContainerImages": [image],
                    "Description": fill(t["Description"]),
                    "CompatibleServices": list(t["CompatibleServices"]),
                    "UsageInstructions": fill("\n".join(t["UsageInstructions"])),
                }},
            }],
        },
    }]


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__.strip().splitlines()[2].strip(), file=sys.stderr)
        return 2
    print(json.dumps(change_set(*argv), indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
