from typing import Any

import aws_cdk as cdk
from constructs import Construct


class PlatformStack(cdk.Stack):
    """AR2P platform: MCP server, mandate web, mandate tables. Resources land with their feature PRs."""

    def __init__(self, scope: Construct, construct_id: str, *, stage: str, **kwargs: Any) -> None:
        super().__init__(scope, construct_id, **kwargs)
        cdk.Tags.of(self).add("project", "ar2p")
        cdk.Tags.of(self).add("stage", stage)
