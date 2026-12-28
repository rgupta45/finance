"""The hand-made finance-bootstrap-deployer role (D-138) stays as narrow as the template it serves.

Only CloudFormation can assume that role, and only a principal allowed iam:PassRole on it can
point CloudFormation at it: today, just the owner. These tests keep two promises:
  1. the deployer can manage exactly the roles bootstrap.yaml creates, never itself or any
     other finance-* name, so it can't be used to mint a new admin role;
  2. no role in bootstrap.yaml may pass a wildcard of roles, so none of them can ever hand the
     deployer (or any role but the one it names) to another service.
"""

import json
from pathlib import Path
from typing import Any

import yaml

REPO = Path(__file__).resolve().parents[2]
TEMPLATE = REPO / "deploy" / "aws" / "bootstrap.yaml"
DEPLOYER = REPO / "deploy" / "aws" / "bootstrap-deployer"


class _CfnLoader(yaml.SafeLoader):
    """Reads CloudFormation short-form tags (!Sub, !GetAtt, ...) as {"Fn": value}."""


def _tag(loader: yaml.SafeLoader, suffix: str, node: yaml.Node) -> dict[str, Any]:
    if isinstance(node, yaml.ScalarNode):
        value: Any = loader.construct_scalar(node)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node)
    else:
        value = loader.construct_mapping(node)
    return {suffix: value}


_CfnLoader.add_multi_constructor("!", _tag)


def _template() -> dict[str, Any]:
    return yaml.load(TEMPLATE.read_text(), Loader=_CfnLoader)  # noqa: S506 - SafeLoader subclass


def _statements(policy: dict[str, Any]) -> list[dict[str, Any]]:
    return policy["Statement"]


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [value]


def test_deployer_manages_exactly_the_template_roles() -> None:
    template_roles = {
        r["Properties"]["RoleName"]
        for r in _template()["Resources"].values()
        if r["Type"] == "AWS::IAM::Role"
    }
    policy = json.loads((DEPLOYER / "permissions-policy.json").read_text())
    for sid in ("ManageFinanceRoles", "AttachOnlySessionManagerPolicy"):
        statement = next(s for s in _statements(policy) if s["Sid"] == sid)
        names = {arn.rsplit("role/", 1)[1] for arn in _as_list(statement["Resource"])}
        assert names == template_roles, sid
    assert "finance-bootstrap-deployer" not in template_roles


def test_deployer_policy_has_no_wildcard_role_or_profile_names() -> None:
    policy = json.loads((DEPLOYER / "permissions-policy.json").read_text())
    for statement in _statements(policy):
        for arn in _as_list(statement["Resource"]):
            for kind in ("role/", "instance-profile/"):
                if kind in arn:
                    assert "*" not in arn.split(kind, 1)[1], f"{statement['Sid']}: {arn}"


def test_deployer_trust_is_cloudformation_only() -> None:
    trust = json.loads((DEPLOYER / "trust-policy.json").read_text())
    principals = [s["Principal"] for s in _statements(trust)]
    assert principals == [{"Service": "cloudformation.amazonaws.com"}]


def test_no_template_role_can_pass_a_wildcard_of_roles() -> None:
    for name, resource in _template()["Resources"].items():
        if resource["Type"] != "AWS::IAM::Role":
            continue
        for policy in resource["Properties"].get("Policies", []):
            for statement in _statements(policy["PolicyDocument"]):
                actions = _as_list(statement["Action"])
                if any(a in ("iam:PassRole", "iam:*", "*") for a in actions):
                    for target in _as_list(statement["Resource"]):
                        # Only a reference to one role defined in this template is allowed.
                        assert isinstance(target, dict) and "GetAtt" in target, f"{name}: {target}"
                        assert (
                            statement.get("Condition", {})
                            .get("StringEquals", {})
                            .get("iam:PassedToService")
                        ), name
