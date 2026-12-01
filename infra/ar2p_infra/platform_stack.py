import hashlib
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import aws_cdk as cdk
import jsii
from aws_cdk import aws_apigatewayv2 as apigw
from aws_cdk import aws_apigatewayv2_integrations as integrations
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from constructs import Construct

REPO = Path(__file__).resolve().parents[2]
MCP_SERVICE = REPO / "services" / "mcp"

# AWS Lambda Web Adapter v1.1.0 (runs uvicorn inside the function). See docs/spikes/S05-mcp-on-lambda.md.
LWA_LAYER = "arn:aws:lambda:{region}:753240598075:layer:LambdaAdapterLayerArm64:30"


@jsii.implements(cdk.ILocalBundling)
class UvBundling:
    """Bundle a uv workspace member for Lambda arm64 with uv on the host: no Docker, ~1 s with a warm cache.

    Installs the member and its locked dependencies as manylinux aarch64 wheels into the asset directory.
    """

    def __init__(self, package: str) -> None:
        self.package = package

    def try_bundle(self, output_dir: str, *, image: cdk.DockerImage, **_: Any) -> bool:
        requirements = Path(output_dir) / "requirements.txt"
        uv = shutil.which("uv") or "uv"
        export = [uv, "export", "--package", self.package, "--no-dev", "--frozen", "--no-editable"]
        export += ["--no-hashes"]
        subprocess.run([*export, "-q", "-o", str(requirements)], cwd=REPO, check=True)  # noqa: S603
        install = [uv, "pip", "install", "-q", "--target", output_dir, "-r", str(requirements)]
        # Linux arm64 wheels only; workspace members (no wheel on PyPI) are built from source.
        platform = ["--python-platform", "aarch64-manylinux2014", "--python-version", "3.12"]
        wheels = ["--only-binary", ":all:", "--no-binary", self.package]
        subprocess.run([*install, *platform, *wheels], cwd=REPO, check=True)  # noqa: S603
        requirements.unlink()
        # /var/task is read-only, so without shipped .pyc every cold start recompiles (~2 s measured locally).
        # unchecked-hash: the asset zip resets mtimes, which would invalidate timestamp-based .pyc.
        assert sys.version_info[:2] == (3, 12), "bytecode must match the Lambda runtime"
        compileall = [sys.executable, "-m", "compileall", "-q", "--invalidation-mode", "unchecked-hash"]
        subprocess.run([*compileall, output_dir], check=True, stdout=subprocess.DEVNULL)  # noqa: S603
        shutil.copy2(MCP_SERVICE / "run.sh", Path(output_dir) / "run.sh")
        return True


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

        api = apigw.HttpApi(self, "Api", create_default_stage=False)
        # shortcut: stage-wide throttle; MCP_SERVER.md §9 wants 60/min per IP (WAF or the in-app bucket).
        apigw.HttpStage(
            self,
            "DefaultStage",
            http_api=api,
            stage_name="$default",
            auto_deploy=True,
            throttle=apigw.ThrottleSettings(rate_limit=10, burst_limit=20),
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
                asset_hash=_source_hash(MCP_SERVICE),
                bundling=cdk.BundlingOptions(
                    # Never pulled: local bundling always succeeds or raises.
                    image=lambda_.Runtime.PYTHON_3_12.bundling_image,
                    local=UvBundling("ar2p-mcp"),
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
            },
            log_group=logs.LogGroup(
                self,
                "McpServerLogs",
                retention=logs.RetentionDays.TWO_WEEKS,
                removal_policy=cdk.RemovalPolicy.DESTROY,
            ),
        )

        integration = integrations.HttpLambdaIntegration("McpIntegration", mcp_fn)
        # GET is routed only so the app can answer 405 ("no SSE stream"); API Gateway would say 404.
        api.add_routes(
            path="/mcp", methods=[apigw.HttpMethod.POST, apigw.HttpMethod.GET], integration=integration
        )

        cdk.CfnOutput(self, "McpUrl", value=f"https://{platform_host}/mcp")
