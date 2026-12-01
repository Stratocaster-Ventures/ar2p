import aws_cdk as cdk

from ar2p_infra.platform_stack import PlatformStack

app = cdk.App()
stage = app.node.try_get_context("stage") or "dev"
if stage not in {"dev", "prod"}:
    raise ValueError(f"unknown stage {stage!r}")
PlatformStack(app, f"AR2PPlatform-{stage}", stage=stage)
app.synth()
