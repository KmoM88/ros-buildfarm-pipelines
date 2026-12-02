"""Zero-Jobs.poll() Jenkins view port, JenkinsApiViewManager, and FakeViewManager."""

import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable
from urllib.parse import quote

from buildfarm_tools.adapters.jenkins_adapter import JenkinsApiAdapter
from buildfarm_tools.core.errors import JenkinsOperationError, SafetyViolationError
from buildfarm_tools.core.safety_policy import SafetyPolicy
from testfarm_stage.core import naming_policy as np

type _Seq = Sequence[str]
_PFXS = np.ALLOWED_TESTFARM_VIEW_PREFIXES


@runtime_checkable
class ViewManagerPort(Protocol):
    def list_view_names(self) -> list[str]: ...
    def create_or_update_view(self, view_name: str, config_xml: str) -> None: ...
    def delete_view(self, view_name: str) -> None: ...


def _check_view(mgr: Any, op: str, name: str, xml: str | None = None) -> tuple[str, str, str]:
    if not mgr.allow_mutation:
        raise SafetyViolationError(f"Mutations disabled on {mgr.base_url!r}: {op}")
    SafetyPolicy.validate_jenkins_url(mgr.base_url, allow_mutation=True)
    SafetyPolicy.validate_testfarm_view_mutation(mgr.base_url, name, mgr.allowed_view_prefixes)
    if not isinstance(name, str) or not (clean := name.strip()):
        raise ValueError("view_name must be non-empty")
    if xml is not None:
        ET.fromstring(xml)
    vurl = f"{mgr.base_url}/view/{quote(clean, safe='')}"
    return clean, vurl, f"{vurl}/config.xml"


class JenkinsApiViewManager:
    def __init__(self, adapter: JenkinsApiAdapter, *, allowed_view_prefixes: _Seq = _PFXS) -> None:
        SafetyPolicy.validate_jenkins_url(adapter.base_url, allow_mutation=adapter.allow_mutation)
        self._adapter, self.base_url = adapter, adapter.base_url
        self.allow_mutation = adapter.allow_mutation
        self.allowed_view_prefixes = tuple(p.strip() for p in allowed_view_prefixes if p.strip())

    def list_view_names(self) -> list[str]:
        with self._adapter._guard():
            url = f"{self.base_url}/api/python"
            vs = self._adapter._jenkins.get_data(url, tree="views[name]").get("views", [])
            return [str(v["name"]) for v in vs if isinstance(v, Mapping) and v.get("name")]

    def create_or_update_view(self, view_name: str, config_xml: str) -> None:
        req = self._adapter.requester
        with self._adapter._guard("create_or_update_view"):
            clean, _, cfg = _check_view(self, "create_or_update_view", view_name, config_xml)
            if req.get_and_confirm_status(cfg, valid=[200, 404]).status_code == 200:
                req.post_xml_and_confirm_status(cfg, data=config_xml)
                return
            u = f"{self.base_url}/createView"
            req.post_xml_and_confirm_status(u, data=config_xml, params={"name": clean})

    def delete_view(self, view_name: str) -> None:
        req = self._adapter.requester
        with self._adapter._guard("delete_view"):
            clean, vurl, cfg = _check_view(self, "delete_view", view_name)
            if req.get_and_confirm_status(cfg, valid=[200, 404]).status_code == 404:
                raise JenkinsOperationError(f"Unknown Jenkins view: {clean}")
            req.post_and_confirm_status(f"{vurl}/doDelete", data="")


@dataclass
class FakeViewManager:
    views: dict[str, str] = field(default_factory=dict)
    events: list[str] = field(default_factory=list)
    allow_mutation: bool = True
    base_url: str = np.CANONICAL_TESTFARM_JENKINS_URL
    allowed_view_prefixes: _Seq = _PFXS

    def __post_init__(self) -> None:
        SafetyPolicy.validate_jenkins_url(self.base_url, allow_mutation=self.allow_mutation)
        self.base_url = self.base_url.rstrip("/")

    def list_view_names(self) -> list[str]:
        self.events.append("views.list_view_names")
        return list(self.views)

    def create_or_update_view(self, view_name: str, config_xml: str) -> None:
        clean, _, _ = _check_view(self, "create_or_update_view", view_name, config_xml)
        self.events.append(f"views.create_or_update_view:{clean}")
        self.views[clean] = config_xml

    def delete_view(self, view_name: str) -> None:
        clean, _, _ = _check_view(self, "delete_view", view_name)
        if clean not in self.views:
            raise JenkinsOperationError(f"Unknown Jenkins view: {clean}")
        self.events.append(f"views.delete_view:{clean}")
        del self.views[clean]
