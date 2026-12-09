"""The Pey simulator (TEST DOUBLE) hosted on Lambda for a non-prod stage (ADR 010; `tools/pey_sim/…/aws.py`).

Its own HTTP API, so its throttle and URL stay apart from the platform's. `/platform/…` stands in for the
platform Pey key (signs with the platform's webhook secret, read from this stack); `/store/…` for one store's
key (signs with a sim-only copy of that store's secret that the operator seeds once: the stage CMK lets only
the checkout app decrypt the original). No VPC, no NAT: Lambda, HTTP API, SQS and on-demand DynamoDB.
"""

from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlparse

import aws_cdk as cdk
from aws_cdk import aws_apigatewayv2 as apigw
from aws_cdk import aws_apigatewayv2_integrations as integrations
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_lambda_event_sources as sources
from aws_cdk import aws_logs as logs
from aws_cdk import aws_secretsmanager as secretsmanager
from aws_cdk import aws_sqs as sqs
from constructs import Construct

SIM_DIR = Path(__file__).resolve().parents[2] / "tools" / "pey_sim"
PAY_AFTER_SECONDS = "8"  # what the laptop demo used (scripts/sim_demo.py --pay-after)


class HostedPeySim(Construct):
    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        stage: str,
        code: lambda_.Code,
        platform_hook_url: str,
        platform_secret: secretsmanager.ISecret,
        store_hook_url: str,
    ) -> None:
        super().__init__(scope, construct_id)
        stack = cdk.Stack.of(self)
        destroy = cdk.RemovalPolicy.DESTROY  # demo state only, and never on prod
        table = dynamodb.Table(
            self,
            "Transactions",
            partition_key=dynamodb.Attribute(name="id", type=dynamodb.AttributeType.STRING),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            time_to_live_attribute="ttl",
            removal_policy=destroy,
        )
        dlq = sqs.Queue(self, "PaymentsDlq", retention_period=cdk.Duration.days(4), enforce_ssl=True)
        payments = sqs.Queue(
            self,
            "Payments",  # "pays after N s": a DelaySeconds message back to the function
            visibility_timeout=cdk.Duration.seconds(60),
            dead_letter_queue=sqs.DeadLetterQueue(max_receive_count=5, queue=dlq),
            enforce_ssl=True,
        )
        # Generated name (no fixed path), so turning the double off and on never collides with a secret that
        # Secrets Manager still holds for deletion. Its random initial value is refused until seeded.
        store_secret = secretsmanager.Secret(
            self,
            "StoreWebhookSecret",
            description="Pey simulator only: copy of the dev store's whsec_ (seed by hand; runbook)",
            removal_policy=destroy,
        )
        # The bearer every caller must send (ADR 010): the public fake key would let anyone get webhooks
        # signed with the store's real secret. The mandate web and the checkout app read it from here.
        self.token = secretsmanager.Secret(
            self,
            "AccessToken",
            description="Pey simulator only: bearer token its callers send instead of a Pey key",
            generate_secret_string=secretsmanager.SecretStringGenerator(
                exclude_punctuation=True, password_length=40
            ),
            removal_policy=destroy,
        )
        fn = lambda_.Function(
            self,
            "Function",
            runtime=lambda_.Runtime.PYTHON_3_12,
            architecture=lambda_.Architecture.ARM_64,
            handler="pey_sim.aws.handler",
            code=code,
            memory_size=256,
            timeout=cdk.Duration.seconds(25),  # knob 0006 stalls 15 s; under the 30 s HTTP API cap
            environment={
                "STAGE": stage,
                "PEY_SIM_TABLE": table.table_name,
                "PEY_SIM_QUEUE_URL": payments.queue_url,
                "PEY_SIM_PAY_AFTER_SECONDS": PAY_AFTER_SECONDS,
                "PEY_SIM_PLATFORM_HOOK_URL": platform_hook_url,
                "PEY_SIM_PLATFORM_SECRET_ARN": platform_secret.secret_arn,
                "PEY_SIM_STORE_SECRET_ARN": store_secret.secret_arn,
                "PEY_SIM_TOKEN_SECRET_ARN": self.token.secret_arn,
                **({"PEY_SIM_STORE_HOOK_URL": store_hook_url} if store_hook_url else {}),
            },
            log_group=logs.LogGroup(
                self, "Logs", retention=logs.RetentionDays.TWO_WEEKS, removal_policy=destroy
            ),
        )
        table.grant_read_write_data(fn)
        payments.grant_send_messages(fn)
        platform_secret.grant_read(fn)
        store_secret.grant_read(fn)
        self.token.grant_read(fn)
        fn.add_event_source(sources.SqsEventSource(payments, batch_size=1))

        api = apigw.HttpApi(self, "Api", create_default_stage=False)
        apigw.HttpStage(
            self,
            "Stage",
            http_api=api,
            stage_name="$default",
            auto_deploy=True,
            throttle=apigw.ThrottleSettings(rate_limit=5, burst_limit=10),
        )
        api.add_routes(
            path="/{tenant}/{proxy+}",
            methods=[apigw.HttpMethod.GET, apigw.HttpMethod.POST],
            integration=integrations.HttpLambdaIntegration("Integration", fn),
        )
        self.base_url = f"https://{api.api_id}.execute-api.{stack.region}.{stack.url_suffix}"
        self.function, self.dlq = fn, dlq
        cdk.CfnOutput(stack, "PeySimPlatformUrl", value=f"{self.base_url}/platform")
        cdk.CfnOutput(stack, "PeySimStoreUrl", value=f"{self.base_url}/store")
        cdk.CfnOutput(stack, "PeySimStoreSecretArn", value=store_secret.secret_arn)
        cdk.CfnOutput(stack, "PeySimTokenSecretArn", value=self.token.secret_arn)


def hosted_sim_from_context(
    stack: cdk.Stack,
    stage: str,
    code: Callable[[], lambda_.Code],
    platform_hook_url: str,
    platform_secret: secretsmanager.ISecret,
) -> HostedPeySim | None:
    """`-c peySim=true` (non-prod only): host the double in this stack. `-c peySimStoreHookUrl=https://<app>/pey/
    webhooks/<shopKey>` gives its `/store` tenant somewhere to post. Synth refuses it on prod, with `peyLive`
    and with `pey_base_url`."""
    ctx = stack.node.try_get_context
    if str(ctx("peySim")).lower() != "true":
        return None
    if stage == "prod":
        raise ValueError("peySim is a Pey test double: never on prod")
    if str(ctx("peyLive")).lower() == "true":
        raise ValueError("peyLive=true and peySim are exclusive: pick live Pey or a double")
    if ctx("pey_base_url"):
        raise ValueError("peySim and pey_base_url are exclusive: one Pey double at a time")
    store_hook = str(ctx("peySimStoreHookUrl") or "")
    if store_hook and urlparse(store_hook).scheme != "https":
        raise ValueError("peySimStoreHookUrl must be the checkout app's https Pey webhook URL")
    return HostedPeySim(
        stack,
        "PeySim",
        stage=stage,
        code=code(),
        platform_hook_url=platform_hook_url,
        platform_secret=platform_secret,
        store_hook_url=store_hook,
    )
