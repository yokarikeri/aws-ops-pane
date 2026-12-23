"""Builders and a fake AWS Control Tower for the organization tests."""

from typing import Any

import botocore.session
from botocore.validate import validate_parameters

from aws_ops_pane.aws.clients import ClientFactory
from aws_ops_pane.org.definition import OrgDefinition, parse_definition, render_template
from aws_ops_pane.org.inventory import Api

MANAGEMENT_ID = "123456789012"
REGION = "ap-northeast-1"
OU_BASELINE_ARN = f"arn:aws:controltower:{REGION}::baseline/17BSJV3IGJ2QSGA2"
IDC_BASELINE_ARN = f"arn:aws:controltower:{REGION}::baseline/LN25R72TTG6IGPTQ"
ZONE_ARN = f"arn:aws:controltower:{REGION}:{MANAGEMENT_ID}:landingzone/1A2B3C4D5E6F7G8H"


def template(management_id: str = MANAGEMENT_ID) -> str:
    return render_template(management_id, "ops@example.com")


def definition(management_id: str = MANAGEMENT_ID) -> OrgDefinition:
    return parse_definition(template(management_id))


class FakeControlTower:
    """Just enough of the API. Inputs are checked against the botocore service model."""

    def __init__(self) -> None:
        self.model = botocore.session.get_session().get_service_model("controltower")
        self.zone: dict[str, Any] | None = None
        self.enabled: list[dict[str, Any]] = []
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.operation_statuses: list[str] = []
        """Statuses to return before SUCCEEDED."""

    def _record(self, operation: str, params: dict[str, Any]) -> None:
        shape = self.model.operation_model(operation).input_shape
        assert shape is not None
        validate_parameters(params, shape)
        self.calls.append((operation, params))

    def _status(self) -> dict[str, str]:
        status = self.operation_statuses.pop(0) if self.operation_statuses else "SUCCEEDED"
        return {"status": status, "statusMessage": f"message for {status}"}

    def called(self, operation: str) -> list[dict[str, Any]]:
        return [params for name, params in self.calls if name == operation]

    def get_paginator(self, method: str) -> Any:
        pages = {
            "list_landing_zones": {"landingZones": [{"arn": ZONE_ARN}] if self.zone else []},
            "list_baselines": {
                "baselines": [
                    {"name": "AWSControlTowerBaseline", "arn": OU_BASELINE_ARN},
                    {"name": "IdentityCenterBaseline", "arn": IDC_BASELINE_ARN},
                ]
            },
            "list_enabled_baselines": {"enabledBaselines": self.enabled},
        }

        class Paginator:
            def paginate(self) -> list[dict[str, Any]]:
                return [pages[method]]

        return Paginator()

    def _store(self, params: dict[str, Any]) -> None:
        self.zone = {
            "arn": ZONE_ARN,
            "version": params["version"],
            "manifest": params["manifest"],
            "remediationTypes": params["remediationTypes"],
            "status": "ACTIVE",
            "driftStatus": {"status": "IN_SYNC"},
            "latestAvailableVersion": "4.0",
        }

    def create_landing_zone(self, **params: Any) -> dict[str, Any]:
        self._record("CreateLandingZone", params)
        self._store(params)
        return {"arn": ZONE_ARN, "operationIdentifier": "op-zone"}

    def update_landing_zone(self, **params: Any) -> dict[str, Any]:
        self._record("UpdateLandingZone", params)
        self._store(params)
        return {"operationIdentifier": "op-zone"}

    def get_landing_zone(self, **_params: Any) -> dict[str, Any]:
        return {"landingZone": self.zone}

    def get_landing_zone_operation(self, **_params: Any) -> dict[str, Any]:
        return {"operationDetails": self._status()}

    def enable_baseline(self, **params: Any) -> dict[str, Any]:
        self._record("EnableBaseline", params)
        self.enabled.append(
            {
                "arn": f"arn:aws:controltower:::enabledbaseline/{len(self.enabled)}",
                "baselineIdentifier": params["baselineIdentifier"],
                "targetIdentifier": params["targetIdentifier"],
                "statusSummary": {"status": "SUCCEEDED"},
            }
        )
        return {"arn": self.enabled[-1]["arn"], "operationIdentifier": "op-baseline"}

    def get_baseline_operation(self, **_params: Any) -> dict[str, Any]:
        return {"baselineOperation": self._status()}


class FakeClients(ClientFactory):
    """moto for everything except AWS Control Tower."""

    def __init__(self, control_tower: FakeControlTower) -> None:
        super().__init__(None, REGION)
        self.control_tower = control_tower

    def client(self, service: str) -> Any:
        return self.control_tower if service == "controltower" else super().client(service)


def api(control_tower: FakeControlTower | None = None) -> Api:
    return Api(FakeClients(control_tower or FakeControlTower()))
