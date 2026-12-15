import json
import os
import subprocess
import sys
from copy import deepcopy

import pytest

from bioflow.core.errors import UsageError
from bioflow.core.ids import json_digest
from bioflow.core.models import ClaimSpec
from bioflow.services import claims, package
from tests.conftest import make_node, make_run
from tests.integration.test_claim_impact import link


@pytest.fixture
def example(session):
    a = make_run(
        session,
        make_node(session, "1.数据质控", "private-name"),
        outputs=["1.数据质控/private-data.tsv"],
        params={"threshold": 0.5, "password": "hidden-secret", "label": "/private/path"},
    )
    b = make_run(
        session,
        make_node(session, "1.数据质控", "step"),
        inputs=[a],
        outputs=["1.数据质控/chart.svg"],
    )
    extra = make_run(session, make_node(session, "1.数据质控", "unrelated"))
    source = link(session, b, panel="B")
    source.update(excerpt="private excerpt")
    row = claims.register(session, ClaimSpec(text="private draft", links=[source]))
    return row["id"], a, b, extra


def test_cropped_offline_copy(session, example, cli_env, tmp_path):
    key, a, b, extra = example
    rev = session.revision
    result = cli_env("claim", "export", key)
    assert result.exit_code == 0
    assert all(
        x not in result.stdout
        for x in (
            "private",
            "hidden-secret",
            "password",
            "数据质控",
            "chart.svg",
            extra,
            str(session.root),
        )
    )
    raw = json.loads(result.stdout)
    assert raw == package.build(session, key)
    manifest = raw["manifest"]
    assert [r["id"] for r in manifest["steps"]] == [a, b]
    assert manifest["steps"][1]["parents"] == [a]
    assert manifest["steps"][0]["parameters"]["count"] == 3
    assert manifest["links"][0]["locator"]["panel_digest"] == json_digest("B")
    assert manifest["external"] and manifest["omissions"]
    assert raw["ro-crate-metadata.json"]["@graph"]
    copy = tmp_path / "copy.json"
    copy.write_text(result.stdout)
    data = json.loads(
        subprocess.check_output(
            [sys.executable, "-m", "bioflow.cli.main", "--json", "claim", "verify", str(copy)],
            cwd=tmp_path,
            env=dict(os.environ),
        )
    )
    assert data["data"]["verified"] and not data["data"]["recomputable"]
    assert session.revision == rev


def test_corruption_and_references(session, example):
    original = package.build(session, example[0])
    for mutate in ("metadata", "value", "reference", "cycle", "link"):
        data = deepcopy(original)
        manifest = data["manifest"]
        if mutate == "metadata":
            data["ro-crate-metadata.json"]["@graph"].pop()
        elif mutate == "value":
            manifest["steps"][0]["version"] += 1
        elif mutate == "reference":
            manifest["steps"][1]["parents"] = ["unknown"]
        elif mutate == "cycle":
            manifest["steps"][0]["parents"] = [example[2]]
        else:
            manifest["links"][0]["artifact_id"] = "missing"
        if mutate in {"reference", "cycle", "link"}:
            data["checksums"]["manifest"] = json_digest(manifest)
            data["ro-crate-metadata.json"] = package.mapping(manifest)
            data["checksums"]["ro-crate-metadata.json"] = json_digest(
                data["ro-crate-metadata.json"]
            )
        with pytest.raises(UsageError):
            package.verify(data)


def test_missing_is_explicit(session, example, cli_env, tmp_path):
    (session.root / "1.数据质控/chart.svg").unlink()
    result = cli_env("--json", "claim", "export", example[0])
    assert result.exit_code == 0
    path = tmp_path / "envelope.json"
    path.write_text(result.stdout)
    verified = package.verify_file(path)
    assert verified["issues"] == [
        {
            "id": json.loads(result.stdout)["data"]["manifest"]["links"][0]["artifact_id"],
            "issue": "missing_on_disk",
        }
    ]


@pytest.mark.parametrize("mutation", ["duplicate", "locator", "unknown"])
def test_incomplete_manifest(session, example, mutation):
    data = package.build(session, example[0])
    manifest = data["manifest"]
    if mutation == "duplicate":
        manifest["links"].append(manifest["links"][0])
    elif mutation == "locator":
        manifest["links"][0].pop("locator")
    else:
        manifest["unknown_inputs"].append("nonexistent")
    data["ro-crate-metadata.json"] = package.mapping(manifest)
    data["checksums"] = {k: json_digest(v) for k, v in data.items() if k != "checksums"}
    with pytest.raises(UsageError):
        package.verify(data)
