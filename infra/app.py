"""The CDK app. Run through cdk.json: `npx aws-cdk synth` from the repo root."""

import os
import sys
from pathlib import Path

import aws_cdk as cdk

sys.path.insert(0, str(Path(__file__).resolve().parent))

from stack import Settings, TravelScoutStack  # noqa: E402

app = cdk.App()
TravelScoutStack(
    app,
    "TravelScout",
    settings=Settings.from_context(app.node),
    description="Travel Scout - scheduled award search, search picks, Proposals and the chat",
    env=cdk.Environment(
        account=os.environ.get("CDK_DEFAULT_ACCOUNT"),
        region=os.environ.get("CDK_DEFAULT_REGION"),
    ),
)
app.synth()
