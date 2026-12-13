import json
from typing import Any

import aws_cdk as cdk
import pytest
from aws_cdk.assertions import Match, Template

from ar2p_infra.platform_stack import PlatformStack, stale_sources


@pytest.fixture(scope="module")
def template() -> Template:
    # Skip bundling here (make synth does it for real); the template is the same either way.
    app = cdk.App(context={"aws:cdk:bundling-stacks": []})
    return Template.from_stack(PlatformStack(app, "AR2PPlatform-test", stage="dev"))


def test_mcp_routes_exist(template: Template) -> None:
    template.has_resource_properties("AWS::ApiGatewayV2::Route", {"RouteKey": "POST /mcp"})
    template.has_resource_properties("AWS::ApiGatewayV2::Route", {"RouteKey": "GET /mcp"})
    template.has_resource_properties("AWS::ApiGatewayV2::Route", {"RouteKey": "GET /.well-known/ucp"})
    template.has_resource_properties("AWS::ApiGatewayV2::Route", {"RouteKey": "GET /m/{proxy+}"})
    template.has_resource_properties("AWS::ApiGatewayV2::Route", {"RouteKey": "GET /"})
    template.has_resource_properties("AWS::ApiGatewayV2::Route", {"RouteKey": "POST /m/{proxy+}"})
    template.has_resource_properties("AWS::ApiGatewayV2::Route", {"RouteKey": "GET /static/{proxy+}"})
    template.has_resource_properties("AWS::ApiGatewayV2::Route", {"RouteKey": "POST /webhooks/pey/platform"})
    template.resource_count_is("AWS::ApiGatewayV2::Route", 8 + 14)  # + the OAuth sign-in routes below


def test_oauth_routes_table_and_issuer(template: Template) -> None:
    for key in (
        "POST /mcp/auth",
        "GET /mcp/auth",
        "GET /.well-known/oauth-protected-resource/mcp/auth",
        "GET /.well-known/oauth-authorization-server",
        "GET /authorize",
        "POST /token",
        "POST /register",
        "POST /revoke",
        "GET /oauth/login",
        "POST /oauth/login",
    ):
        template.has_resource_properties("AWS::ApiGatewayV2::Route", {"RouteKey": key})
    template.has_resource_properties(
        "AWS::DynamoDB::Table",
        {
            "KeySchema": [{"AttributeName": "pk", "KeyType": "HASH"}],
            "TimeToLiveSpecification": {"Enabled": True},
        },
    )
    env = _fn(template, "McpServer")["Environment"]["Variables"]
    assert "OAUTH_TABLE" in env and "OAUTH_ISSUER" in env
    # Without a custom domain the issuer is the execute-api host; never with a trailing slash (RFC 8414).
    assert "execute-api" in json.dumps(env["OAUTH_ISSUER"]) and not json.dumps(env["OAUTH_ISSUER"]).endswith(
        '/"'
    )


def test_mcp_lambda_runtime_and_limits(template: Template) -> None:
    fns = template.find_resources("AWS::Lambda::Function")
    assert len(fns) == 2
    for fn in fns.values():
        assert fn["Properties"]["Runtime"] == "python3.12" and fn["Properties"]["Architectures"] == ["arm64"]
        assert fn["Properties"]["Timeout"] <= 29
    props = _fn(template, "McpServer")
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


def _fn(template: Template, prefix: str) -> dict[str, Any]:
    fns = template.find_resources("AWS::Lambda::Function")
    return next(v["Properties"] for k, v in fns.items() if k.startswith(prefix))


def _statements(template: Template, role: str = "") -> list[dict[str, Any]]:
    """IAM statements; with `role`, only those on that function's role (logical id prefix)."""
    out: list[dict[str, Any]] = []
    for res in template.find_resources("AWS::IAM::Policy").values():
        if role and not any(r.get("Ref", "").startswith(role) for r in res["Properties"].get("Roles", [])):
            continue
        out += res["Properties"]["PolicyDocument"]["Statement"]
    if role:
        return out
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


PRIVACY = {  # required in prod
    "privacyResponsible": "Operador",
    "privacyAddress": "Calle 1, CDMX",
    "privacyContact": "privacidad@example.test",
}


def _stack(stage: str) -> Template:
    app = cdk.App(context={"aws:cdk:bundling-stacks": [], **PRIVACY})
    return Template.from_stack(PlatformStack(app, f"AR2PPlatform-{stage}x", stage=stage))


def test_signing_key_is_p256_sign_verify(template: Template) -> None:
    template.has_resource_properties("AWS::KMS::Key", {"KeySpec": "ECC_NIST_P256", "KeyUsage": "SIGN_VERIFY"})
    template.has_resource_properties("AWS::KMS::Key", {"EnableKeyRotation": True})
    actions = {a for st in _statements(template, "McpServer") for a in _list(st.get("Action"))}
    assert {"kms:Sign", "kms:GetPublicKey", "kms:Decrypt"} <= actions
    assert "kms:Encrypt" not in actions  # the mandate web encrypts phones, not the MCP server
    web = {a for st in _statements(template, "MandateWeb") for a in _list(st.get("Action"))}
    want = {"kms:Sign", "kms:GetPublicKey", "kms:Encrypt", "kms:Decrypt", "secretsmanager:GetSecretValue"}
    assert want <= web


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
    from ar2p_infra.platform_stack import MCP_TABLES, WEB_TABLES

    mcp = set(_fn(template, "McpServer")["Environment"]["Variables"])
    web = set(_fn(template, "MandateWeb")["Environment"]["Variables"])
    assert set(ENV.values()) == MCP_TABLES | set(WEB_TABLES)
    assert mcp >= MCP_TABLES and not ({"APPROVALS_TABLE", "EVENTS_TABLE"} & mcp)
    assert set(WEB_TABLES) <= web and "SPENDS_TABLE" not in web and "CHECKOUTS_TABLE" not in web
    assert {"SIGNING_KEY_ID", "DATA_KEY_ID", "STAGE"} <= mcp & web
    assert {"PEY_KEY_SECRET_ARN", "PEY_WEBHOOK_SECRET_ARN"} <= web
    web_env = _fn(template, "MandateWeb")["Environment"]["Variables"]
    assert not any("PEY_API_KEY" in k or "whsec" in str(v) for k, v in web_env.items())


def test_prod_tables_retain_with_pitr() -> None:
    prod = _stack("prod")
    for res in prod.find_resources("AWS::DynamoDB::Table").values():
        assert res["DeletionPolicy"] == "Retain"
        assert res["Properties"]["PointInTimeRecoverySpecification"]["PointInTimeRecoveryEnabled"] is True
    for res in prod.find_resources("AWS::KMS::Key").values():
        assert res["DeletionPolicy"] == "Retain"
    # Forensic logs outlive a stack delete on prod; dev cleans up after itself.
    for template, policy in ((prod, "Retain"), (_stack("dev"), "Delete")):
        groups = template.find_resources("AWS::Logs::LogGroup")
        assert groups
        for res in groups.values():
            assert res["DeletionPolicy"] == policy


def test_mandates_and_merchants_are_read_only_for_mcp(template: Template) -> None:
    tables = template.find_resources("AWS::DynamoDB::Table")
    read_only = {k for k in tables if k.startswith(("Mandates", "Merchants"))}
    writes = {"dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:DeleteItem", "dynamodb:BatchWriteItem"}
    assert len(read_only) == 2
    seen = set()
    for st in _statements(template, "McpServer"):
        hit = {t for t in read_only for r in _list(st.get("Resource")) if t in str(r)}
        if hit:
            seen |= hit
            assert not writes & set(_list(st["Action"])), st
    assert seen == read_only  # the MCP role still reads both


def test_mandate_web_least_privilege(template: Template) -> None:
    """The web writes Mandates/StoreRequests/Approvals; it never touches Spends or AgentCheckouts."""
    tables = template.find_resources("AWS::DynamoDB::Table")
    forbidden = {k for k, v in tables.items() if k.startswith(("Spends", "AgentCheckouts"))}
    for st in _statements(template, "MandateWeb"):
        assert not any(t in str(st.get("Resource")) for t in forbidden), st


def _web_env(context: dict[str, Any]) -> dict[str, Any]:
    app = cdk.App(context={"aws:cdk:bundling-stacks": [], **context})
    t = Template.from_stack(PlatformStack(app, "AR2PPlatform-live-test", stage="dev"))
    env: dict[str, Any] = _fn(t, "MandateWeb")["Environment"]["Variables"]
    return env


def test_live_pey_is_off_by_default(template: Template) -> None:
    env = _fn(template, "MandateWeb")["Environment"]["Variables"]
    assert "PEY_LIVE" not in env and "CODI_TEST_PHONE" not in env


def test_live_pey_opt_in_sets_the_guard_phone() -> None:
    env = _web_env({"peyLive": "true", "codiTestPhone": "0000000000"})
    assert env["PEY_LIVE"] == "1" and env["CODI_TEST_PHONE"] == "0000000000"


@pytest.mark.parametrize("phone", [None, "", "55XXXXXXXX", "12345"])
def test_live_pey_opt_in_without_a_valid_phone_fails_synth(phone: str | None) -> None:
    ctx: dict[str, Any] = {"peyLive": "true"}
    if phone is not None:
        ctx["codiTestPhone"] = phone
    with pytest.raises(ValueError, match="codiTestPhone"):
        _web_env(ctx)


def test_stale_sources_flags_a_bundle_built_from_old_code(tmp_path: Any) -> None:
    # uv's wheel cache once shipped last week's code under a new asset hash; synth must catch that.
    src, out = tmp_path / "src", tmp_path / "out"
    (src / "pkg").mkdir(parents=True)
    (src / "pkg" / "a.py").write_text("NEW = 1\n")
    (src / "pkg" / "b.py").write_text("x = 1\n")
    (src / "other").mkdir()
    (src / "other" / "c.py").write_text("y = 1\n")  # not in this bundle: ignored
    (out / "pkg").mkdir(parents=True)
    (out / "pkg" / "a.py").write_text("OLD = 1\n")
    (src / "pkg" / "templates").mkdir()
    (src / "pkg" / "templates" / "page.html").write_text("<p>nuevo</p>")  # a copy change ships too
    (src / "pkg" / ".DS_Store").write_text("x")  # never shipped: ignored
    assert sorted(stale_sources(out, [src])) == ["pkg/a.py", "pkg/b.py", "pkg/templates/page.html"]
    (out / "pkg" / "templates").mkdir()
    (out / "pkg" / "templates" / "page.html").write_text("<p>nuevo</p>")
    (out / "pkg" / "a.py").write_text("NEW = 1\n")
    (out / "pkg" / "b.py").write_text("x = 1\n")
    assert stale_sources(out, [src]) == []


def test_pey_double_points_dev_at_it_with_only_the_simulator_phone() -> None:
    env = _web_env({"pey_base_url": "https://sim.example.test"})
    assert env["PEY_BASE_URL"] == "https://sim.example.test"
    assert env["CODI_TEST_PHONE"] == "0000000001" and "PEY_LIVE" not in env


@pytest.mark.parametrize(
    ("ctx", "match"),
    [
        ({"pey_base_url": "https://api.pey.mx"}, "never the live"),
        ({"pey_base_url": "http://sim.example.test"}, "never the live"),
        ({"pey_base_url": "https://s.test", "peyLive": "true", "codiTestPhone": "0000000000"}, "exclusive"),
    ],
)
def test_pey_double_refuses_live_pey_and_the_live_flag(ctx: dict[str, Any], match: str) -> None:
    with pytest.raises(ValueError, match=match):
        _web_env(ctx)


def test_prod_ignores_a_pey_double() -> None:
    ctx = {"aws:cdk:bundling-stacks": [], "pey_base_url": "https://sim.example.test", **PRIVACY}
    app = cdk.App(context=ctx)
    t = Template.from_stack(PlatformStack(app, "AR2PPlatform-prod-test", stage="prod"))
    env = _fn(t, "MandateWeb")["Environment"]["Variables"]
    assert "PEY_BASE_URL" not in env and "CODI_TEST_PHONE" not in env


def test_privacy_contact_is_deploy_config_and_required_in_prod() -> None:
    env = _web_env(PRIVACY)
    assert env["PRIVACY_RESPONSIBLE"] == "Operador" and env["PRIVACY_CONTACT"] == "privacidad@example.test"
    assert "PRIVACY_CONTACT" not in _web_env({})  # dev without it: the page says the operator publishes it
    app = cdk.App(context={"aws:cdk:bundling-stacks": []})
    with pytest.raises(ValueError, match="privacyContact"):
        PlatformStack(app, "AR2PPlatform-prod-privacy", stage="prod")


def test_webhook_route_has_its_own_throttle(template: Template) -> None:
    stage = next(iter(template.find_resources("AWS::ApiGatewayV2::Stage").values()))
    hook = stage["Properties"]["RouteSettings"]["POST /webhooks/pey/platform"]
    assert hook["ThrottlingRateLimit"] > 10  # above the stage default every other route gets
    routes = template.find_resources(
        "AWS::ApiGatewayV2::Route", {"Properties": {"RouteKey": "POST /webhooks/pey/platform"}}
    )
    assert routes and set(routes) <= set(
        stage.get("DependsOn", [])
    )  # the route exists before the stage names it


def test_alarms_notify_the_alerts_topic(template: Template) -> None:
    alarms = template.find_resources("AWS::CloudWatch::Alarm")
    names = {k.rstrip("0123456789ABCDEF") for k in alarms}
    for expected in (
        "Api5xx",
        "McpServerErrors",
        "MandateWebErrors",
        "PushNeedsAttention",
        "WebhookRejected",
    ):
        assert any(n.startswith(expected) for n in names), expected
    topic = next(iter(template.find_resources("AWS::SNS::Topic")))
    assert all(a["Properties"]["AlarmActions"] == [{"Ref": topic}] for a in alarms.values())
    filters = template.find_resources("AWS::Logs::MetricFilter")
    patterns = {f["Properties"]["FilterPattern"] for f in filters.values()}
    assert patterns == {'{ $.event = "push.needs_attention" }', '{ $.event = "webhook.rejected" }'}


def test_stack_is_tagged_with_the_deployed_commit() -> None:
    app = cdk.App(context={"gitSha": "abc123"})
    t = Template.from_stack(PlatformStack(app, "AR2PPlatform-sha", stage="dev"))
    tables = t.find_resources("AWS::DynamoDB::Table").values()
    assert tables and all({"Key": "commit", "Value": "abc123"} in r["Properties"]["Tags"] for r in tables)


# ---- hosted Pey simulator (ADR 010) ---------------------------------------------------------------------

SIM_HANDLER = "pey_sim.aws.handler"
STORE_HOOK = "https://app.example.test/pey/webhooks/shopKeyNotReal"


def _sim_stack(**ctx: Any) -> Template:
    app = cdk.App(context={"aws:cdk:bundling-stacks": [], "peySim": "true", **ctx})
    return Template.from_stack(PlatformStack(app, "AR2PPlatform-sim-test", stage="dev"))


def _sim_fns(t: Template) -> list[dict[str, Any]]:
    fns = t.find_resources("AWS::Lambda::Function", {"Properties": {"Handler": SIM_HANDLER}})
    return [f["Properties"] for f in fns.values()]


def test_hosted_sim_is_off_by_default(template: Template) -> None:
    assert _sim_fns(template) == []
    template.resource_count_is("AWS::SQS::Queue", 0)


def test_hosted_sim_wires_both_tenants_and_points_the_mandate_web_at_it() -> None:
    t = _sim_stack(peySimStoreHookUrl=STORE_HOOK)
    (fn,) = _sim_fns(t)
    env = fn["Environment"]["Variables"]
    assert env["STAGE"] == "dev" and env["PEY_SIM_PAY_AFTER_SECONDS"] == "8"
    assert env["PEY_SIM_STORE_HOOK_URL"] == STORE_HOOK
    assert "/webhooks/pey/platform" in json.dumps(env["PEY_SIM_PLATFORM_HOOK_URL"])
    assert not any("whsec" in json.dumps(v) for v in env.values())  # secrets by ARN, read at runtime
    assert fn["Timeout"] < 30
    web = _fn(t, "MandateWeb")["Environment"]["Variables"]
    assert web["CODI_TEST_PHONE"] == "0000000001" and "PEY_LIVE" not in web
    base = json.dumps(web["PEY_BASE_URL"])
    assert "PeySimApi" in base and base.endswith('/platform"]]}')
    t.has_resource_properties("AWS::ApiGatewayV2::Route", {"RouteKey": "POST /{tenant}/{proxy+}"})
    t.has_resource_properties("AWS::Lambda::EventSourceMapping", {"BatchSize": 1})
    t.has_resource_properties("AWS::SQS::Queue", {"RedrivePolicy": {"maxReceiveCount": 5}})
    t.has_resource_properties("AWS::DynamoDB::Table", {"TimeToLiveSpecification": {"AttributeName": "ttl"}})
    t.has_resource_properties("AWS::CloudWatch::Alarm", {"MetricName": "ApproximateNumberOfMessagesVisible"})
    assert {"PeySimStoreUrl", "PeySimStoreSecretArn", "PeySimTokenSecretArn"} <= set(t.find_outputs("*"))


def test_hosted_sim_callers_share_a_generated_token_by_arn() -> None:
    t = _sim_stack()
    (fn,) = _sim_fns(t)
    token = fn["Environment"]["Variables"]["PEY_SIM_TOKEN_SECRET_ARN"]
    assert _fn(t, "MandateWeb")["Environment"]["Variables"]["PEY_SIM_TOKEN_SECRET_ARN"] == token
    t.has_resource_properties(
        "AWS::SecretsManager::Secret",
        {"GenerateSecretString": {"ExcludePunctuation": True, "PasswordLength": 40}},
    )
    reads = [
        st
        for st in _statements(t, "MandateWeb")
        if "secretsmanager:GetSecretValue" in _list(st["Action"]) and token in _list(st["Resource"])
    ]
    assert reads  # the mandate web may read the token it must send


def test_hosted_sim_cannot_read_platform_tables_or_decrypt_outside_secrets_manager() -> None:
    t = _sim_stack()
    tables = {k for k in t.find_resources("AWS::DynamoDB::Table") if not k.startswith("PeySim")}
    sts = _statements(t, "PeySim")
    assert sts
    for st in sts:
        assert not any(k in json.dumps(st.get("Resource")) for k in tables), st
        assert "kms:Encrypt" not in _list(st["Action"])
        if "kms:Decrypt" in _list(st["Action"]):  # the platform secret's CMK, only via Secrets Manager
            assert "kms:ViaService" in json.dumps(st.get("Condition")), st
    assert not [s for s in _statements(t) if "*" in _list(s.get("Resource", []))]


@pytest.mark.parametrize(
    ("ctx", "match"),
    [
        ({"peyLive": "true", "codiTestPhone": "0000000000"}, "exclusive"),
        ({"pey_base_url": "https://sim.example.test"}, "exclusive"),
        ({"peySimStoreHookUrl": "http://app.example.test/pey/webhooks/x"}, "https"),
    ],
)
def test_hosted_sim_refuses_live_pey_a_second_double_and_plain_http(ctx: dict[str, Any], match: str) -> None:
    with pytest.raises(ValueError, match=match):
        _sim_stack(**ctx)


def test_hosted_sim_is_refused_on_prod() -> None:
    app = cdk.App(context={"aws:cdk:bundling-stacks": [], "peySim": "true", **PRIVACY})
    with pytest.raises(ValueError, match="never on prod"):
        PlatformStack(app, "AR2PPlatform-prod-sim-test", stage="prod")


def test_mcp_accepts_no_extra_host_without_a_custom_domain(template: Template) -> None:
    assert "MCP_EXTRA_HOSTS" not in _fn(template, "McpServer")["Environment"]["Variables"]
    assert "MANDATE_WEB_URL" not in _fn(template, "McpServer")["Environment"]["Variables"]
    assert "MCP_URL" not in _fn(template, "MandateWeb")["Environment"]["Variables"]


def test_custom_domain_is_off_unless_passed(template: Template) -> None:
    template.resource_count_is("AWS::CertificateManager::Certificate", 0)
    template.resource_count_is("AWS::ApiGatewayV2::DomainName", 0)


def test_custom_domain_adds_cert_domain_and_mapping_only() -> None:
    app = cdk.App(context={"aws:cdk:bundling-stacks": [], "customDomain": "App.AR2P.dev"})
    t = Template.from_stack(PlatformStack(app, "AR2PPlatform-domain", stage="dev"))
    t.has_resource_properties(
        "AWS::CertificateManager::Certificate", {"DomainName": "app.ar2p.dev", "ValidationMethod": "DNS"}
    )
    t.has_resource_properties("AWS::ApiGatewayV2::DomainName", {"DomainName": "app.ar2p.dev"})
    t.resource_count_is("AWS::ApiGatewayV2::ApiMapping", 1)
    t.has_output("CustomDomainTarget", {})
    # the MCP URL and UCP issuer stay on the execute-api host, so the store's UCP config doesn't move
    mcp = t.find_outputs("McpUrl")["McpUrl"]["Value"]
    assert "app.ar2p.dev" not in json.dumps(mcp)
    # ...but the MCP server must accept that Host, or https://app.ar2p.dev/mcp answers 421
    assert _fn(t, "McpServer")["Environment"]["Variables"]["MCP_EXTRA_HOSTS"] == "app.ar2p.dev"
    # rules links (edit_url, rules_url) the tools return show the public host, not execute-api
    assert _fn(t, "McpServer")["Environment"]["Variables"]["MANDATE_WEB_URL"] == "https://app.ar2p.dev"
    # and the landing shows that friendlier URL to copy
    assert _fn(t, "MandateWeb")["Environment"]["Variables"]["MCP_URL"] == "https://app.ar2p.dev/mcp"
    # the OAuth issuer (and so the /mcp/auth resource) is the public host, exactly
    assert _fn(t, "McpServer")["Environment"]["Variables"]["OAUTH_ISSUER"] == "https://app.ar2p.dev"


def test_custom_domain_rejects_a_non_hostname() -> None:
    app = cdk.App(context={"aws:cdk:bundling-stacks": [], "customDomain": "https://app.ar2p.dev/"})
    with pytest.raises(ValueError, match="plain hostname"):
        PlatformStack(app, "AR2PPlatform-bad", stage="dev")
