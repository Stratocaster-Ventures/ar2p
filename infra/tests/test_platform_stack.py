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
    template.resource_count_is("AWS::ApiGatewayV2::Route", 2)


def test_mcp_lambda_runtime_and_limits(template: Template) -> None:
    fns = template.find_resources("AWS::Lambda::Function")
    assert len(fns) == 1
    props = next(iter(fns.values()))["Properties"]
    assert props["Runtime"] == "python3.12"
    assert props["Architectures"] == ["arm64"]
    assert props["MemorySize"] == 512
    assert props["Timeout"] <= 29  # API Gateway HTTP API cuts integrations at 30 s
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
