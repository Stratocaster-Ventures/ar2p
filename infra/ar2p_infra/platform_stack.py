import hashlib
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import aws_cdk as cdk
import jsii
from aws_cdk import aws_apigatewayv2 as apigw
from aws_cdk import aws_apigatewayv2_integrations as integrations
from aws_cdk import aws_certificatemanager as acm
from aws_cdk import aws_cloudwatch as cloudwatch
from aws_cdk import aws_cloudwatch_actions as cw_actions
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_kms as kms
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_secretsmanager as secretsmanager
from aws_cdk import aws_sns as sns
from constructs import Construct

from ar2p_infra.hosted_sim import SIM_DIR, HostedPeySim, hosted_sim_from_context

REPO = Path(__file__).resolve().parents[2]
MCP_SERVICE = REPO / "services" / "mcp"
WEB_SERVICE = REPO / "services" / "mandate_web"
AR2P_LIB = REPO / "packages" / "py" / "ar2p"
SIM_PHONE = "0000000001"  # the Pey simulator's "pays after N s" placeholder, the only phone a double charges

# AWS Lambda Web Adapter v1.1.0 (runs uvicorn inside the function). See docs/spikes/S05-mcp-on-lambda.md.
LWA_LAYER = "arn:aws:lambda:{region}:753240598075:layer:LambdaAdapterLayerArm64:30"


@jsii.implements(cdk.ILocalBundling)
class UvBundling:
    """Bundle a uv workspace member for Lambda arm64 with uv on the host: no Docker, ~1 s with a warm cache.

    Installs the member and its locked dependencies as manylinux aarch64 wheels into the asset directory.
    """

    def __init__(self, package: str, service: Path, module: str = "ar2p") -> None:
        self.package = package
        self.service = service
        self.module = module  # what the bundle must be able to import

    def try_bundle(self, output_dir: str, *, image: cdk.DockerImage, **_: Any) -> bool:
        requirements = Path(output_dir) / "requirements.txt"
        uv = shutil.which("uv") or "uv"
        export = [uv, "export", "--package", self.package, "--no-dev", "--frozen", "--no-editable"]
        export += ["--no-hashes"]
        subprocess.run([*export, "-q", "-o", str(requirements)], cwd=REPO, check=True)  # noqa: S603
        install = [uv, "pip", "install", "-q", "--no-editable", "--target", output_dir]
        install += ["-r", str(requirements)]
        # Linux arm64 wheels only; workspace members (no wheel on PyPI) are built from source.
        # manylinux_2_28: the python3.12 runtime is Amazon Linux 2023 (glibc 2.34), and
        # argon2-cffi-bindings ships no manylinux2014 aarch64 wheel.
        platform = ["--python-platform", "aarch64-manylinux_2_28", "--python-version", "3.12"]
        wheels = ["--only-binary", ":all:", "--no-binary", self.package, "--no-binary", "ar2p"]
        wheels += ["--no-binary", "ar2p-mcp"]  # the mandate web shares the MCP server's record stores
        # uv keys its cached build of a local package on pyproject.toml, not on .py files, so without a
        # refresh it ships the last build's code (dev, Dec 4: the ADR 008 opt-in never reached the Lambda).
        for member in {self.package, "ar2p", "ar2p-mcp"}:
            wheels += ["--refresh-package", member]
        subprocess.run([*install, *platform, *wheels], cwd=REPO, check=True)  # noqa: S603
        requirements.unlink()
        # Workspace members otherwise land as an editable .pth pointing at this machine's source tree,
        # which Lambda can't import (dev deploy, Dec 1: ModuleNotFoundError: ar2p). Fail synth, not deploy.
        out = Path(output_dir)
        editable = sorted(p.name for p in out.glob("*.pth") if "editable" in p.name)
        if editable or not (out / self.module / "__init__.py").is_file():
            raise RuntimeError(f"Lambda bundle would not import {self.module} (editable: {editable})")
        stale = stale_sources(out, [self.service / "src", MCP_SERVICE / "src", AR2P_LIB / "src"])
        if stale:
            raise RuntimeError(f"Lambda bundle differs from the source tree: {stale[:5]}")
        # /var/task is read-only, so without shipped .pyc every cold start recompiles (~2 s measured locally).
        # unchecked-hash: the asset zip resets mtimes, which would invalidate timestamp-based .pyc.
        assert sys.version_info[:2] == (3, 12), "bytecode must match the Lambda runtime"
        compileall = [sys.executable, "-m", "compileall", "-q", "--invalidation-mode", "unchecked-hash"]
        subprocess.run([*compileall, output_dir], check=True, stdout=subprocess.DEVNULL)  # noqa: S603
        if (self.service / "run.sh").is_file():  # Web Adapter services; the simulator is a plain handler
            shutil.copy2(self.service / "run.sh", Path(output_dir) / "run.sh")
        return True


# Tables the MCP server uses; Approvals (platform $0.01 pushes) and Events (webhook dedupe) are the web's.
MCP_TABLES = frozenset(
    {
        "MANDATES_TABLE",
        "SPENDS_TABLE",
        "MERCHANTS_TABLE",
        "CHECKOUTS_TABLE",
        "STORE_REQUESTS_TABLE",
        "RATE_LIMITS_TABLE",
        "OAUTH_TABLE",
    }
)
# What the mandate web reads (r) or writes (rw).
WEB_TABLES = {
    "MANDATES_TABLE": "rw",
    "MERCHANTS_TABLE": "r",
    "STORE_REQUESTS_TABLE": "rw",
    "RATE_LIMITS_TABLE": "rw",
    "APPROVALS_TABLE": "rw",
    "EVENTS_TABLE": "rw",
}


def stale_sources(bundle: Path, src_roots: list[Path]) -> list[str]:
    """Workspace source files (code, templates, static) whose bundled copy is missing or differs, only for
    packages the bundle has. Bytecode, caches and dotfiles (.DS_Store) aren't shipped, so they're skipped."""
    stale = []
    for root in src_roots:
        for f in root.rglob("*"):
            rel = f.relative_to(root)
            skip = any(p == "__pycache__" or p.startswith(".") for p in rel.parts) or f.suffix == ".pyc"
            if (
                f.is_file()
                and not skip
                and (bundle / rel.parts[0]).is_dir()
                and (not (bundle / rel).is_file() or (bundle / rel).read_bytes() != f.read_bytes())
            ):
                stale.append(str(rel))
    return stale


def _source_hash(*paths: Path) -> str:
    """Asset hash over sources, uv.lock and this file: a source, lock or bundling change redeploys."""
    digest = hashlib.sha256((REPO / "uv.lock").read_bytes() + Path(__file__).read_bytes())
    for path in paths:
        digest.update(cdk.FileSystem.fingerprint(str(path), exclude=["tests", "**/__pycache__"]).encode())
    return digest.hexdigest()


class PlatformStack(cdk.Stack):
    """AR2P platform: MCP server, mandate web, mandate tables. Resources land with their feature PRs."""

    def __init__(self, scope: Construct, construct_id: str, *, stage: str, **kwargs: Any) -> None:
        super().__init__(scope, construct_id, **kwargs)
        cdk.Tags.of(self).add("project", "ar2p")
        cdk.Tags.of(self).add("stage", stage)
        # Provenance (scripts/deploy_clean.sh passes the deployed origin/main SHA): see what's running in AWS.
        if sha := self.node.try_get_context("gitSha"):
            cdk.Tags.of(self).add("commit", str(sha))

        api = apigw.HttpApi(self, "Api", create_default_stage=False)
        # shortcut: stage-wide throttle; docs/features/mcp-server.md §9 wants 60/min per IP
        # (WAF or the in-app bucket).
        self._http_stage = apigw.HttpStage(
            self,
            "DefaultStage",
            http_api=api,
            stage_name="$default",
            auto_deploy=True,
            throttle=apigw.ThrottleSettings(rate_limit=10, burst_limit=20),
        )
        self._custom_domain(api)
        tables = self._tables(stage)
        # Purchase authorizations (protocol.md §3.5) are signed in KMS; the private key never leaves it.
        signing_key = kms.Key(
            self,
            "SigningKey",
            description="AR2P purchase authorization signing key (ES256)",
            key_spec=kms.KeySpec.ECC_NIST_P256,
            key_usage=kms.KeyUsage.SIGN_VERIFY,
            removal_policy=self._removal(stage),
        )
        # Encrypts PII attributes (the mandate's phone, `phoneEnc`); the mandate id is the encryption context.
        data_key = kms.Key(
            self,
            "DataKey",
            description="AR2P DynamoDB attribute encryption (phones)",
            enable_key_rotation=True,
            removal_policy=self._removal(stage),
        )

        # The SDK answers 421 to any other Host (DNS rebinding protection). Default execute-api host for now.
        platform_host = f"{api.api_id}.execute-api.{self.region}.{self.url_suffix}"

        mcp_fn = lambda_.Function(
            self,
            "McpServer",
            runtime=lambda_.Runtime.PYTHON_3_12,
            architecture=lambda_.Architecture.ARM_64,
            handler="run.sh",
            code=lambda_.Code.from_asset(
                str(MCP_SERVICE),
                asset_hash_type=cdk.AssetHashType.CUSTOM,
                asset_hash=_source_hash(MCP_SERVICE, AR2P_LIB),
                bundling=cdk.BundlingOptions(
                    # Never pulled: local bundling always succeeds or raises.
                    image=lambda_.Runtime.PYTHON_3_12.bundling_image,
                    local=UvBundling("ar2p-mcp", MCP_SERVICE),
                ),
            ),
            layers=[
                lambda_.LayerVersion.from_layer_version_arn(
                    self, "WebAdapter", LWA_LAYER.format(region=self.region)
                )
            ],
            memory_size=512,
            timeout=cdk.Duration.seconds(28),  # under the 30 s HTTP API integration cap
            environment={
                "AWS_LAMBDA_EXEC_WRAPPER": "/opt/bootstrap",
                "AWS_LWA_PORT": "8080",
                "PLATFORM_HOST": platform_host,
                # a custom domain is also accepted as Host, and the rules links tools return use it
                **(
                    {"MCP_EXTRA_HOSTS": custom, "MANDATE_WEB_URL": f"https://{custom}"}
                    if (custom := self._custom_domain_name())
                    else {}
                ),
                # OAuth on /mcp/auth (ADR 011): one exact issuer string, the public host when there is one
                "OAUTH_ISSUER": f"https://{self._custom_domain_name() or platform_host}",
                "STAGE": stage,
                "SIGNING_KEY_ID": signing_key.key_arn,
                "SIGNING_KID": "ar2p-platform-1",
                "DATA_KEY_ID": data_key.key_arn,
                **{env: t.table_name for env, t in tables.items() if env in MCP_TABLES},
            },
            log_group=logs.LogGroup(
                self,
                "McpServerLogs",
                retention=logs.RetentionDays.TWO_WEEKS,
                removal_policy=self._removal(stage),
            ),
        )

        for env, table in tables.items():
            if env not in MCP_TABLES:
                continue
            if env in {"MANDATES_TABLE", "MERCHANTS_TABLE"}:
                # The mandate web owns mandate writes; merchants are registered by an operator script.
                table.grant_read_data(mcp_fn)
            else:
                table.grant_read_write_data(mcp_fn)
        signing_key.grant(mcp_fn, "kms:Sign", "kms:GetPublicKey")
        data_key.grant_decrypt(mcp_fn)

        integration = integrations.HttpLambdaIntegration("McpIntegration", mcp_fn)
        # GET is routed only so the app can answer 405 ("no SSE stream"); API Gateway would say 404.
        api.add_routes(
            path="/mcp", methods=[apigw.HttpMethod.POST, apigw.HttpMethod.GET], integration=integration
        )

        # UCP platform profile with the public JWK that merchants verify purchase authorizations against.
        api.add_routes(path="/.well-known/ucp", methods=[apigw.HttpMethod.GET], integration=integration)
        self._oauth_routes(api, integration)

        web_fn, sim = self._mandate_web(api, stage, platform_host, tables, signing_key, data_key)
        self._alarms(stage, api, mcp_fn, web_fn, sim)

        cdk.CfnOutput(self, "McpUrl", value=f"https://{platform_host}/mcp")
        cdk.CfnOutput(self, "MerchantsTable", value=tables["MERCHANTS_TABLE"].table_name)

    @staticmethod
    def _oauth_routes(api: apigw.HttpApi, integration: integrations.HttpLambdaIntegration) -> None:
        """OAuth sign-in for the connector (ADR 011): /mcp/auth plus its authorization server, same Lambda."""
        get, post, opts = apigw.HttpMethod.GET, apigw.HttpMethod.POST, apigw.HttpMethod.OPTIONS
        for path, methods in (
            ("/mcp/auth", [post, get]),
            ("/.well-known/oauth-protected-resource/mcp/auth", [get]),
            ("/.well-known/oauth-authorization-server", [get]),
            ("/authorize", [get, post]),
            ("/token", [post, opts]),
            ("/register", [post, opts]),
            ("/revoke", [post, opts]),
            ("/oauth/login", [get, post]),
        ):
            api.add_routes(path=path, methods=methods, integration=integration)

    def _mandate_web(
        self,
        api: apigw.HttpApi,
        stage: str,
        platform_host: str,
        tables: dict[str, dynamodb.Table],
        signing_key: kms.Key,
        data_key: kms.Key,
    ) -> tuple[lambda_.Function, HostedPeySim | None]:
        """Mandate web pages + the platform Pey key's webhook (docs/features/mandate.md, sections 3 to 5)."""
        # Values are set by hand after deploy (Secrets Manager console/CLI); never in code or CDK context.
        pey_key = secretsmanager.Secret(
            self,
            "PlatformPeyKey",
            secret_name=f"/{stage}/ar2p/pey-api-key",
            description="Platform Pey API key: only $0.01 pushes to the user's own phone (ADR 004)",
            encryption_key=data_key,
            removal_policy=self._removal(stage),
        )
        hook_secret = secretsmanager.Secret(
            self,
            "PlatformPeyWebhookSecret",
            secret_name=f"/{stage}/ar2p/pey-webhook-secret",
            description="Standard Webhooks secret (whsec_...) of the platform Pey key's webhook",
            encryption_key=data_key,
            removal_policy=self._removal(stage),
        )
        sim = self._hosted_sim(stage, platform_host, hook_secret)
        fn = lambda_.Function(
            self,
            "MandateWeb",
            runtime=lambda_.Runtime.PYTHON_3_12,
            architecture=lambda_.Architecture.ARM_64,
            handler="run.sh",
            code=lambda_.Code.from_asset(
                str(WEB_SERVICE),
                asset_hash_type=cdk.AssetHashType.CUSTOM,
                asset_hash=_source_hash(WEB_SERVICE, MCP_SERVICE, AR2P_LIB),
                bundling=cdk.BundlingOptions(
                    image=lambda_.Runtime.PYTHON_3_12.bundling_image,
                    local=UvBundling("ar2p-mandate-web", WEB_SERVICE),
                ),
            ),
            layers=[
                lambda_.LayerVersion.from_layer_version_arn(
                    self, "WebAdapterWeb", LWA_LAYER.format(region=self.region)
                )
            ],
            memory_size=512,
            timeout=cdk.Duration.seconds(20),  # a Pey create (8 s timeout + lookup) fits under the 30 s cap
            environment={
                "AWS_LAMBDA_EXEC_WRAPPER": "/opt/bootstrap",
                "AWS_LWA_PORT": "8080",
                "PLATFORM_HOST": platform_host,
                # the landing shows the friendlier MCP URL when there is a custom domain
                **({"MCP_URL": f"https://{custom}/mcp"} if (custom := self._custom_domain_name()) else {}),
                "STAGE": stage,
                "SIGNING_KEY_ID": signing_key.key_arn,
                "SIGNING_KID": "ar2p-platform-1",
                "DATA_KEY_ID": data_key.key_arn,
                "PEY_KEY_SECRET_ARN": pey_key.secret_arn,
                "PEY_WEBHOOK_SECRET_ARN": hook_secret.secret_arn,
                **{env: tables[env].table_name for env in WEB_TABLES},
                **self._pey_live_env(stage),
                **self._pey_double_env(stage, sim),
                **self._privacy_env(stage),
            },
            log_group=logs.LogGroup(
                self,
                "MandateWebLogs",
                retention=logs.RetentionDays.TWO_WEEKS,
                removal_policy=self._removal(stage),
            ),
        )
        for env, mode in WEB_TABLES.items():
            (tables[env].grant_read_write_data if mode == "rw" else tables[env].grant_read_data)(fn)
        signing_key.grant(fn, "kms:Sign", "kms:GetPublicKey")
        data_key.grant_encrypt_decrypt(fn)  # phones (encryption context = mandate id) and the two secrets
        pey_key.grant_read(fn)
        hook_secret.grant_read(fn)
        if sim:
            sim.token.grant_read(fn)  # its Pey bearer for the hosted double

        integration = integrations.HttpLambdaIntegration("MandateWebIntegration", fn)
        get_post = [apigw.HttpMethod.GET, apigw.HttpMethod.POST]
        api.add_routes(path="/", methods=[apigw.HttpMethod.GET], integration=integration)  # landing page
        api.add_routes(path="/m/{proxy+}", methods=get_post, integration=integration)
        api.add_routes(path="/static/{proxy+}", methods=[apigw.HttpMethod.GET], integration=integration)
        post = [apigw.HttpMethod.POST]
        hook_routes = api.add_routes(path="/webhooks/pey/platform", methods=post, integration=integration)
        # An explicit, higher limit for Pey's deliveries than the stage default the public routes get.
        cfn_stage = self._http_stage.node.default_child
        assert isinstance(cfn_stage, apigw.CfnStage)
        cfn_stage.add_property_override(
            "RouteSettings",
            {"POST /webhooks/pey/platform": {"ThrottlingRateLimit": 20, "ThrottlingBurstLimit": 40}},
        )
        self._http_stage.node.add_dependency(*hook_routes)  # the stage may only name routes that exist
        cdk.CfnOutput(self, "MandateWebUrl", value=f"https://{platform_host}/m/new")
        cdk.CfnOutput(self, "PlatformWebhookUrl", value=f"https://{platform_host}/webhooks/pey/platform")
        return fn, sim

    def _alarms(
        self,
        stage: str,
        api: apigw.HttpApi,
        mcp_fn: lambda_.Function,
        web_fn: lambda_.Function,
        sim: HostedPeySim | None,
    ) -> None:
        """Lambda errors and the two mandate-web log events an operator must see (architecture.md §8).

        No subscription in code: the operator subscribes an email by hand (no address in the repo).
        """
        topic = sns.Topic(self, "Alerts", topic_name=f"ar2p-{stage}-alerts", enforce_ssl=True)
        action = cw_actions.SnsAction(topic)

        def alarm(name: str, metric: cloudwatch.IMetric, threshold: int = 0) -> None:
            cloudwatch.Alarm(
                self,
                name,
                metric=metric,
                threshold=threshold,
                comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
                evaluation_periods=1,
                treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
            ).add_alarm_action(action)

        five_min = cdk.Duration.minutes(5)
        # Behind the Web Adapter an app exception is an HTTP 500, not a Lambda error: the 5xx alarm sees it;
        # the Lambda alarms catch crashes, timeouts and out-of-memory.
        alarm("Api5xx", api.metric_server_error(period=five_min))
        alarm("McpServerErrors", mcp_fn.metric_errors(period=five_min))
        alarm("MandateWebErrors", web_fn.metric_errors(period=five_min))
        if sim:  # a simulated payment whose webhook never landed after 5 tries
            alarm("PeySimDlq", sim.dlq.metric_approximate_number_of_messages_visible(period=five_min))
        # A paid amount that doesn't match (flows.py, push.needs_attention) and webhook signature failures.
        # One mismatch is worth a look; one bad signature is likely a scanner, so that one alarms on a spike.
        for name, event, threshold in (
            ("PushNeedsAttention", "push.needs_attention", 0),
            ("WebhookRejected", "webhook.rejected", 5),
        ):
            mf = web_fn.log_group.add_metric_filter(
                f"{name}Filter",
                filter_pattern=logs.FilterPattern.string_value("$.event", "=", event),
                metric_namespace=f"AR2P/{stage}",
                metric_name=name,
                metric_value="1",
            )
            alarm(name, mf.metric(statistic="Sum", period=five_min), threshold)
        cdk.CfnOutput(self, "AlertsTopicArn", value=topic.topic_arn)

    def _pey_live_env(self, stage: str) -> dict[str, str]:
        """Live Pey outside prod only by explicit opt-in (ADR 008): `-c peyLive=true -c codiTestPhone=...`.

        The phone is passed at deploy time and never committed; the PeyClient guards still cap every
        charge at $0.01 and allow only that phone."""
        if stage == "prod" or str(self.node.try_get_context("peyLive")).lower() != "true":
            return {}
        phone = str(self.node.try_get_context("codiTestPhone") or "")
        if not phone.isdigit() or len(phone) != 10:
            raise ValueError("peyLive=true needs -c codiTestPhone=<10 digits> (your CODI_TEST_PHONE)")
        return {"PEY_LIVE": "1", "CODI_TEST_PHONE": phone}

    def _privacy_env(self, stage: str) -> dict[str, str]:
        """Who answers ARCO requests (aviso de privacidad, Reglas §16). Deploy config, never in the public
        repo; prod refuses to synth without it."""
        names = {
            "PRIVACY_RESPONSIBLE": "privacyResponsible",
            "PRIVACY_ADDRESS": "privacyAddress",  # LFPDPPP art. 16-I: the responsible party's domicile
            "PRIVACY_CONTACT": "privacyContact",
        }
        env = {k: str(self.node.try_get_context(c) or "").strip() for k, c in names.items()}
        if stage == "prod" and not all(env.values()):
            raise ValueError(
                "prod needs -c privacyResponsible=… -c privacyAddress=… -c privacyContact=… (aviso)"
            )
        return {k: v for k, v in env.items() if v}

    def _hosted_sim(
        self, stage: str, platform_host: str, hook_secret: secretsmanager.Secret
    ) -> HostedPeySim | None:
        def code() -> lambda_.Code:
            return lambda_.Code.from_asset(
                str(SIM_DIR),
                asset_hash_type=cdk.AssetHashType.CUSTOM,
                asset_hash=_source_hash(SIM_DIR),
                bundling=cdk.BundlingOptions(
                    image=lambda_.Runtime.PYTHON_3_12.bundling_image,
                    local=UvBundling("pey-sim", SIM_DIR, module="pey_sim"),
                ),
            )

        hook_url = f"https://{platform_host}/webhooks/pey/platform"
        return hosted_sim_from_context(self, stage, code, hook_url, hook_secret)

    def _pey_double_env(self, stage: str, sim: HostedPeySim | None = None) -> dict[str, str]:
        """`-c pey_base_url=https://…` or `-c peySim=true`: point a non-prod stage at a Pey double (ADR 009,
        010). The client then sends a fake key and allows only the simulator phone."""
        if sim:
            url = f"{sim.base_url}/platform"
            return {
                "PEY_BASE_URL": url,
                "CODI_TEST_PHONE": SIM_PHONE,
                "PEY_SIM_TOKEN_SECRET_ARN": sim.token.secret_arn,
            }
        url = str(self.node.try_get_context("pey_base_url") or "")
        if stage == "prod" or not url:
            return {}
        if str(self.node.try_get_context("peyLive")).lower() == "true":
            raise ValueError("peyLive=true and pey_base_url are exclusive: pick live Pey or a double")
        host = urlparse(url).hostname or ""
        if urlparse(url).scheme != "https" or host.rstrip(".").endswith("pey.mx"):
            raise ValueError("pey_base_url must be an https Pey double, never the live Pey API")
        return {"PEY_BASE_URL": url, "CODI_TEST_PHONE": SIM_PHONE}

    @staticmethod
    def _removal(stage: str) -> cdk.RemovalPolicy:
        return cdk.RemovalPolicy.RETAIN if stage == "prod" else cdk.RemovalPolicy.DESTROY

    def _custom_domain_name(self) -> str:
        """The validated `customDomain` context value, or "" when off."""
        name = str(self.node.try_get_context("customDomain") or "").strip().lower()
        labels = name.split(".")
        if name and (len(labels) < 2 or not all(part and part.replace("-", "").isalnum() for part in labels)):
            raise ValueError(f"customDomain must be a plain hostname, got {name!r}")
        return name

    def _custom_domain(self, api: apigw.HttpApi) -> None:
        """`-c customDomain=app.ar2p.dev`: a second entry point to the same API (landing, `/m`, `/mcp`).

        Off unless passed. `PLATFORM_HOST` (MCP URL, UCP issuer, webhook URLs) stays the execute-api host,
        so the store app's UCP config and pey's webhook URLs don't move. The DNS lives outside AWS: the
        certificate validates by a CNAME added while the deploy waits (docs/reference/custom-domain.md)."""
        name = self._custom_domain_name()
        if not name:
            return
        validation = acm.CertificateValidation.from_dns()
        cert = acm.Certificate(self, "CustomDomainCert", domain_name=name, validation=validation)
        domain = apigw.DomainName(self, "CustomDomain", domain_name=name, certificate=cert)
        apigw.ApiMapping(self, "CustomDomainMapping", api=api, domain_name=domain, stage=self._http_stage)
        cdk.CfnOutput(self, "CustomDomainTarget", value=domain.regional_domain_name)
        cdk.CfnOutput(self, "CustomDomainUrl", value=f"https://{name}/")

    def _tables(self, stage: str) -> dict[str, dynamodb.Table]:
        """architecture.md §6. Key schemas match scripts/local_tables.py (checked by the infra tests)."""
        S = dynamodb.AttributeType.STRING

        def table(
            name: str,
            pk: str,
            sk: str | None = None,
            *,
            ttl: bool = False,
            gsis: dict[str, tuple[str, str | None]],
        ) -> dynamodb.Table:
            t = dynamodb.Table(
                self,
                name,
                partition_key=dynamodb.Attribute(name=pk, type=S),
                sort_key=dynamodb.Attribute(name=sk, type=S) if sk else None,
                billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
                point_in_time_recovery_specification=dynamodb.PointInTimeRecoverySpecification(
                    point_in_time_recovery_enabled=stage == "prod"
                ),
                time_to_live_attribute="ttl" if ttl else None,
                removal_policy=self._removal(stage),
            )
            for g, (gp, gs) in gsis.items():
                t.add_global_secondary_index(
                    index_name=g,
                    partition_key=dynamodb.Attribute(name=gp, type=S),
                    sort_key=dynamodb.Attribute(name=gs, type=S) if gs else None,
                )
            return t

        return {
            "MANDATES_TABLE": table("Mandates", "mandateId", gsis={"byCodePrefix": ("codePrefix", None)}),
            "SPENDS_TABLE": table("Spends", "mandateId", "sk", gsis={}),
            "MERCHANTS_TABLE": table("Merchants", "merchantId", gsis={}),
            "CHECKOUTS_TABLE": table(
                "AgentCheckouts", "checkoutId", ttl=True, gsis={"byMandate": ("mandateId", None)}
            ),
            "STORE_REQUESTS_TABLE": table(
                "StoreRequests", "requestId", ttl=True, gsis={"byMandate": ("mandateId", "createdAt")}
            ),
            "RATE_LIMITS_TABLE": table("RateLimits", "key", ttl=True, gsis={}),
            "APPROVALS_TABLE": table("Approvals", "approvalId", ttl=True, gsis={}),
            "EVENTS_TABLE": table("Events", "eventKey", ttl=True, gsis={}),
            # Codes, tokens (SHA-256 keys only), pending logins and clients of the OAuth sign-in (ADR 011).
            "OAUTH_TABLE": table("OAuthGrants", "pk", ttl=True, gsis={}),
        }
