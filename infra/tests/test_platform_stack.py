import aws_cdk as cdk
from aws_cdk.assertions import Template

from ar2p_infra.platform_stack import PlatformStack


def test_stack_synthesizes() -> None:
    app = cdk.App()
    stack = PlatformStack(app, "AR2PPlatform-test", stage="dev")
    Template.from_stack(stack)  # raises if synthesis fails
