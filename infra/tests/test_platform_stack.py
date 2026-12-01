import json
from typing import Any

import aws_cdk as cdk
import pytest
from aws_cdk.assertions import Match, Template

from ar2p_infra.platform_stack import PlatformStack


@pytest.fixture(scope="module")
def template() -> Template:
    # Skip bundling here (make synth does it for real); the template is the same either way.
    app = cdk.App(context={"aws:cdk:bundling-stacks": []})
    return Template.from_stack(PlatformStack(app, "AR2PPlatform-test", stage="dev"))


def test_mcp_routes_exist(template: Template) -> None:
    template.has_resource_properties("AWS::ApiGatewayV2::Route", {"RouteKey": "POST /mcp"})
    template.has_resource_properties("AWS::ApiGatewayV2::Route", {"RouteKey": "GET /mcp"})
    template.has_resource_properties("AWS::ApiGatewayV2::Route", {"RouteKey": "GET /.well-known/ucp"})
    template.resource_count_is("AWS::ApiGatewayV2::Route", 3)


def test_mcp_lambda_runtime_and_limits(template: Template) -> None:
    fns = template.find_resources("AWS::Lambda::Function")
    assert len(fns) == 1
    props = next(iter(fns.values()))["Properties"]
    assert props["Runtime"] == "python3.12"
    assert props["Architectures"] == ["arm64"]
    assert props["MemorySize"] == 512
    assert props["Timeout"] <= 29  # API Gateway HTTP API cuts integrations at 30 s
    from ar2p_mcp.payments import LEASE

    # A PAYING claim older than LEASE is treated as "complete never landed": it must outlive any invocation.
    assert props["Timeout"] < LEASE.total_seconds()
    assert props["Handler"] == "run.sh"
    env = props["Environment"]["Variables"]
    assert env["AWS_LAMBDA_EXEC_WRAPPER"] == "/opt/bootstrap"
    assert "PLATFORM_HOST" in env
    assert "LambdaAdapterLayerArm64" in json.dumps(props["Layers"])


def test_stage_is_throttled(template: Template) -> None:
    template.has_resource_properties(
        "AWS::ApiGatewayV2::Stage",
        {"StageName": "$default", "DefaultRouteSettings": {"ThrottlingRateLimit": Match.any_value()}},
    )


def _statements(template: Template) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for res in template.find_resources("AWS::IAM::Policy").values():
        out += res["Properties"]["PolicyDocument"]["Statement"]
    for res in template.find_resources("AWS::IAM::Role").values():
        for policy in res["Properties"].get("Policies", []):
            out += policy["PolicyDocument"]["Statement"]
    return out


def test_no_iam_wildcards(template: Template) -> None:
    for stmt in _statements(template):
        for key in ("Action", "Resource"):
            values = stmt.get(key, [])
            values = values if isinstance(values, list) else [values]
            assert "*" not in values, stmt
            assert not any(isinstance(v, str) and v.endswith(":*") and key == "Action" for v in values), stmt


def _stack(stage: str) -> Template:
    app = cdk.App(context={"aws:cdk:bundling-stacks": []})
    return Template.from_stack(PlatformStack(app, f"AR2PPlatform-{stage}x", stage=stage))


def test_signing_key_is_p256_sign_verify(template: Template) -> None:
    template.has_resource_properties("AWS::KMS::Key", {"KeySpec": "ECC_NIST_P256", "KeyUsage": "SIGN_VERIFY"})
    template.has_resource_properties("AWS::KMS::Key", {"EnableKeyRotation": True})
    actions = {a for st in _statements(template) for a in _list(st.get("Action"))}
    assert {"kms:Sign", "kms:GetPublicKey", "kms:Decrypt"} <= actions
    assert "kms:Encrypt" not in actions  # the mandate web encrypts phones, not the MCP server


def _list(v: Any) -> list[Any]:
    return v if isinstance(v, list) else [v]


def test_tables_match_local_tables_and_mcp_env(template: Template) -> None:
    from local_tables import ENV, TABLES

    tables = template.find_resources("AWS::DynamoDB::Table")
    by_pk: dict[str, dict[str, Any]] = {}
    for res in tables.values():
        p = res["Properties"]
        keys = tuple(k["AttributeName"] for k in p["KeySchema"])
        gsis = {
            g["IndexName"]: tuple(k["AttributeName"] for k in g["KeySchema"])
            for g in p.get("GlobalSecondaryIndexes", [])
        }
        by_pk[str(keys)] = {"gsis": gsis, "billing": p["BillingMode"]}
    for _, (pk, sk, gsis) in TABLES.items():
        want = (pk, sk) if sk else (pk,)
        got = by_pk[str(want)]
        assert got["billing"] == "PAY_PER_REQUEST"
        assert got["gsis"] == {g: (a, b) if b else (a,) for g, (a, b) in gsis.items()}
    env = next(iter(template.find_resources("AWS::Lambda::Function").values()))["Properties"]["Environment"]
    assert set(ENV.values()) <= set(env["Variables"])
    assert {"SIGNING_KEY_ID", "DATA_KEY_ID", "STAGE"} <= set(env["Variables"])


def test_prod_tables_retain_with_pitr() -> None:
    prod = _stack("prod")
    for res in prod.find_resources("AWS::DynamoDB::Table").values():
        assert res["DeletionPolicy"] == "Retain"
        assert res["Properties"]["PointInTimeRecoverySpecification"]["PointInTimeRecoveryEnabled"] is True
    for res in prod.find_resources("AWS::KMS::Key").values():
        assert res["DeletionPolicy"] == "Retain"


def test_mandates_table_is_read_only_for_mcp(template: Template) -> None:
    tables = template.find_resources("AWS::DynamoDB::Table")
    mandates = next(
        k
        for k, v in tables.items()
        if v["Properties"]["KeySchema"][0]["AttributeName"] == "mandateId"
        and len(v["Properties"]["KeySchema"]) == 1
    )
    for st in _statements(template):
        if any(mandates in str(r) for r in _list(st.get("Resource"))):
            assert not any(
                a in {"dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:DeleteItem"}
                for a in _list(st["Action"])
            ), st
