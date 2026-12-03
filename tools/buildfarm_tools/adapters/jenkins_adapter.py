"""Triple-guarded jenkinsapi requester, Jenkins port, and JenkinsApiAdapter."""

import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Final, Protocol, runtime_checkable
from urllib.parse import unquote, urlparse

from jenkinsapi.build import Build
from jenkinsapi.custom_exceptions import JenkinsAPIException
from jenkinsapi.jenkins import Jenkins
from jenkinsapi.job import Job
from jenkinsapi.utils.crumb_requester import CrumbRequester

from buildfarm_tools.adapters.logging_redactor import GLOBAL_REDACTOR, RedactingFilter
from buildfarm_tools.core.errors import (
    DeadlineExceededError,
    JenkinsEndpointBlockedError,
    JenkinsOperationError,
    SafetyViolationError,
)
from buildfarm_tools.core.log_parser import (
    extract_package_version,
    has_resumed_after_restart,
    parse_console_sections,
)
from buildfarm_tools.core.models import BuildRecord, SectionTiming
from buildfarm_tools.core.safety_policy import SafetyPolicy

_READONLY_HTTP_METHODS: Final[frozenset[str]] = frozenset({"GET", "HEAD"})
MUTATING_JENKINS_PATH_SEGMENTS: Final[frozenset[str]] = frozenset(
    {
        *("build", "buildwithparameters", "polling", "quietdown", "cancelquietdown", "dodelete"),
        *("dowipeoutworkspace", "disable", "enable", "restart", "saferestart", "exit", "safeexit"),
        *("reload", "createitem", "createview", "script", "scripttext", "stop", "term", "kill"),
        *("configsubmit", "cancelitem"),
    }
)


@dataclass(frozen=True)
class JobState:
    job_name: str
    enabled: bool
    queued: bool
    running: bool
    last_build_number: int | None = None


@dataclass(frozen=True)
class QueueItemInfo:
    queue_id: int
    job_name: str
    why: str | None = None
    blocked: bool = False
    buildable: bool = False
    stuck: bool = False


@dataclass(frozen=True)
class ControllerInventory:
    version: str | None
    quieting_down: bool
    views: tuple[str, ...]
    installed_plugins: Mapping[str, str]
    label_executors: Mapping[str, int]
    total_executors: int
    online_nodes: int
    total_nodes: int


@runtime_checkable
class JenkinsPort(Protocol):
    def list_job_names(self) -> list[str]: ...
    def get_controller_inventory(self) -> ControllerInventory: ...
    def get_job_state(self, job_name: str) -> JobState: ...
    def get_job_config(self, job_name: str) -> str: ...
    def get_build_record(self, job_name: str, build_number: int) -> BuildRecord: ...
    def get_build_console(self, job_name: str, build_number: int) -> str: ...
    def get_recent_build_numbers(self, job_name: str, limit: int | None = 10) -> list[int]: ...
    def get_queue_items(self) -> list[QueueItemInfo]: ...
    def is_quieting_down(self) -> bool: ...
    def quiet_down(self) -> None: ...
    def cancel_quiet_down(self) -> None: ...
    def restart_controller(self) -> None: ...
    def invoke_job(self, job_name: str, params: Mapping[str, Any] | None = None) -> int | None: ...
    def delete_build(self, job_name: str, build_number: int) -> None: ...
    def delete_job(self, job_name: str) -> None: ...
    def create_or_update_job(self, job_name: str, config_xml: str) -> None: ...


def _validate_readonly_url(url: str) -> None:
    for raw_segment in urlparse(str(url)).path.split("/"):
        if not raw_segment:
            continue
        segment = unquote(raw_segment).strip().lower()
        if segment in MUTATING_JENKINS_PATH_SEGMENTS:
            raise SafetyViolationError(
                f"Read-only guard blocked mutating Jenkins path segment {segment!r} in {url!r}"
            )


class GuardedJenkinsRequester(CrumbRequester):
    def __init__(
        self,
        baseurl: str,
        *,
        username: str | None = None,
        password: str | None = None,
        allow_mutation: bool = False,
        ssl_verify: bool = True,
        cert: Any = None,
        timeout: float = 30,
        max_retries: int | None = 3,
        transport: Callable[..., Any] | None = None,
    ) -> None:
        SafetyPolicy.validate_jenkins_url(baseurl, allow_mutation=allow_mutation)
        user, pw = username or "", password or ""
        if bool(user) != bool(pw):
            raise ValueError("Both username and password must be provided or both omitted")
        clean_url = baseurl.rstrip("/")
        super().__init__(
            username=user,
            password=pw,
            baseurl=clean_url,
            ssl_verify=ssl_verify,
            cert=cert,
            timeout=timeout,
            max_retries=max_retries,
        )
        self._allow_mutation = self.allow_mutation = allow_mutation
        if not allow_mutation:
            self._last_crumb_data = False
        raw_request = transport if transport is not None else self.session.request

        def _guarded_request(method: str, url: str, *args: Any, **kwargs: Any) -> Any:
            if not self._allow_mutation:
                upper_method = str(method).upper()
                if upper_method not in _READONLY_HTTP_METHODS:
                    raise SafetyViolationError(
                        f"Read-only session guard blocked HTTP {upper_method} request to {url!r}"
                    )
                _validate_readonly_url(url)
            return raw_request(method, url, *args, **kwargs)

        self.session.request = _guarded_request

    def _require_mutation(self, op: str, url: str) -> None:
        if not self._allow_mutation:
            raise SafetyViolationError(f"Read-only requester guard blocked {op} to {url!r}")

    def _get_crumb_data(self) -> Any:
        return super()._get_crumb_data() if self._allow_mutation else False

    def post_url(self, url: str, *args: Any, **kwargs: Any) -> Any:
        self._require_mutation("post_url", url)
        return super().post_url(url, *args, **kwargs)

    def post_and_confirm_status(self, url: str, *args: Any, **kwargs: Any) -> Any:
        self._require_mutation("post_and_confirm_status", url)
        return super().post_and_confirm_status(url, *args, **kwargs)

    def post_xml_and_confirm_status(self, url: str, *args: Any, **kwargs: Any) -> Any:
        self._require_mutation("post_xml_and_confirm_status", url)
        return super().post_xml_and_confirm_status(url, *args, **kwargs)

    def get_url(self, url: str, *args: Any, **kwargs: Any) -> Any:
        if not self._allow_mutation:
            _validate_readonly_url(url)
        response = super().get_url(url, *args, **kwargs)
        if getattr(response, "status_code", None) == 503:
            raise JenkinsEndpointBlockedError(f"Jenkins endpoint blocked (HTTP 503): {url}")
        return response

    def get_and_confirm_status(self, url: str, *args: Any, **kwargs: Any) -> Any:
        if not self._allow_mutation:
            _validate_readonly_url(url)
        return super().get_and_confirm_status(url, *args, **kwargs)


class JenkinsApiAdapter:
    def __init__(
        self,
        base_url: str,
        *,
        username: str | None = None,
        password: str | None = None,
        allow_mutation: bool = False,
        allowed_mutation_prefixes: Sequence[str] = (),
        allow_controller_admin: bool = False,
        timeout: float = 30,
        ssl_verify: bool = True,
        requester: GuardedJenkinsRequester | None = None,
        redactor: RedactingFilter | None = GLOBAL_REDACTOR,
    ) -> None:
        SafetyPolicy.validate_jenkins_url(base_url, allow_mutation=allow_mutation)
        user, pw = username or "", password or ""
        if bool(user) != bool(pw):
            raise ValueError("Both username and password must be provided or both omitted")
        if pw and redactor is not None:
            redactor.register_secret(pw)
        if requester is not None and requester.allow_mutation != allow_mutation:
            raise SafetyViolationError("Requester allow_mutation mismatch with JenkinsApiAdapter")
        clean_url = base_url.rstrip("/")
        self.base_url, self.allow_mutation = clean_url, allow_mutation
        self.allowed_mutation_prefixes = tuple(
            p.strip() for p in allowed_mutation_prefixes if isinstance(p, str) and p.strip()
        )
        self.allow_controller_admin = allow_controller_admin
        self.requester = requester or GuardedJenkinsRequester(
            clean_url,
            username=user,
            password=pw,
            allow_mutation=allow_mutation,
            ssl_verify=ssl_verify,
            timeout=timeout,
        )
        self._jenkins = Jenkins(
            clean_url,
            username=user,
            password=pw,
            requester=self.requester,
            lazy=True,
            ssl_verify=ssl_verify,
            timeout=int(timeout),
            use_crumb=allow_mutation,
        )

    def _require_mutation(self, op: str = "mutation") -> None:
        if not self.allow_mutation:
            raise SafetyViolationError(f"Mutations disabled on {self.base_url!r}: {op}")

    @contextmanager
    def _guard(self, mutating_op: str | None = None) -> Iterator[None]:
        if mutating_op is not None:
            self._require_mutation(mutating_op)
            self._jenkins.jobs._data = []
        try:
            yield
        except (SafetyViolationError, DeadlineExceededError, JenkinsOperationError):
            raise
        except (JenkinsAPIException, OSError, RuntimeError, ET.ParseError) as exc:
            code = getattr(getattr(exc, "response", None), "status_code", None)
            if code == 503 or "status=503" in str(exc):
                raise JenkinsEndpointBlockedError(f"Jenkins endpoint blocked (503): {exc}") from exc
            raise JenkinsOperationError(f"Jenkins operation failed: {exc}") from exc

    def _job_url(self, job_name: str) -> str:
        if not job_name or not job_name.strip():
            raise ValueError("job_name must be non-empty")
        return str(self._jenkins.jobs._build_job_url(job_name))

    def list_job_names(self) -> list[str]:
        with self._guard():
            data = self._jenkins.get_data(f"{self.base_url}/api/python", tree="jobs[name]")
            return [str(j["name"]) for j in data.get("jobs", []) if isinstance(j, Mapping)]

    def get_controller_inventory(self) -> ControllerInventory:
        with self._guard():
            root_resp = self.requester.get_and_confirm_status(
                f"{self.base_url}/api/python?tree=quietingDown"
            )
            version = root_resp.headers.get("X-Jenkins") or root_resp.headers.get("x-jenkins")
            root = self._jenkins.get_data(
                f"{self.base_url}/api/python", tree="quietingDown,views[name]"
            )
            views = tuple(
                sorted(
                    str(v["name"])
                    for v in root.get("views", [])
                    if isinstance(v, Mapping) and v.get("name")
                )
            )
            pm = self._jenkins.get_data(
                f"{self.base_url}/pluginManager/api/python",
                tree="plugins[shortName,version,active,enabled]",
            )
            plugins = {
                str(p["shortName"]): str(p.get("version") or "unknown")
                for p in pm.get("plugins", [])
                if isinstance(p, Mapping)
                and p.get("shortName")
                and (p.get("active", True) or p.get("enabled", True))
            }
            comp = self._jenkins.get_data(
                f"{self.base_url}/computer/api/python",
                tree="computer[offline,numExecutors,assignedLabels[name]]",
            )
            computers = [c for c in comp.get("computer", []) if isinstance(c, Mapping)]
        online_nodes = total_exec = 0
        label_execs: dict[str, int] = {}
        for node in computers:
            n_exec = int(node.get("numExecutors") or 0)
            offline = bool(node.get("offline", False))
            if not offline:
                online_nodes += 1
                total_exec += n_exec
                for lbl in node.get("assignedLabels") or []:
                    if isinstance(lbl, Mapping) and (lname := str(lbl.get("name") or "").strip()):
                        label_execs[lname] = label_execs.get(lname, 0) + n_exec
        return ControllerInventory(
            version=str(version).strip() if version else None,
            quieting_down=bool(root.get("quietingDown", False)),
            views=views,
            installed_plugins=plugins,
            label_executors=label_execs,
            total_executors=total_exec,
            online_nodes=online_nodes,
            total_nodes=len(computers),
        )

    def get_job_state(self, job_name: str) -> JobState:
        tree = "name,color,buildable,disabled,inQueue,lastBuild[number,building]"
        with self._guard():
            data = self._jenkins.get_data(f"{self._job_url(job_name)}/api/python", tree=tree)
        color, raw_dis = str(data.get("color") or ""), data.get("disabled")
        enabled = not raw_dis if isinstance(raw_dis, bool) else bool(data.get("buildable", True))
        lb = data.get("lastBuild") if isinstance(data.get("lastBuild"), Mapping) else None
        last_num = int(lb["number"]) if lb and "number" in lb else None
        running = bool((lb and lb.get("building")) or color.endswith("_anime"))
        return JobState(
            job_name=job_name,
            enabled=enabled and not color.startswith("disabled"),
            queued=bool(data.get("inQueue", False)),
            running=running,
            last_build_number=last_num,
        )

    def get_job_config(self, job_name: str) -> str:
        url = f"{self._job_url(job_name)}/config.xml"
        with self._guard():
            resp = self.requester.get_and_confirm_status(url, valid=[200, 404])
        if resp.status_code == 404:
            raise JenkinsOperationError(f"Unknown Jenkins job: {job_name}")
        return str(resp.text)

    def get_build_console(self, job_name: str, build_number: int) -> str:
        if build_number < 1:
            raise ValueError(f"build_number must be >= 1, got {build_number}")
        url = f"{self._job_url(job_name)}/{build_number}/consoleText"
        with self._guard():
            resp = self.requester.get_and_confirm_status(url, valid=[200, 404])
        if resp.status_code == 404:
            raise JenkinsOperationError(f"Unknown build {job_name}#{build_number}")
        return str(resp.text)

    def get_recent_build_numbers(self, job_name: str, limit: int | None = 10) -> list[int]:
        if limit is not None and limit < 0:
            raise ValueError(f"limit must be >= 0, got {limit}")
        if limit == 0:
            return []
        tree = "builds[number]" if limit and limit <= 100 else "allBuilds[number],builds[number]"
        with self._guard():
            data = self._jenkins.get_data(f"{self._job_url(job_name)}/api/python", tree=tree)
        raw = data.get("allBuilds") or data.get("builds") or []
        nums = sorted((int(b["number"]) for b in raw if isinstance(b, Mapping)), reverse=True)
        return nums[:limit] if limit is not None else nums

    def get_build_record(self, job_name: str, build_number: int) -> BuildRecord:
        if build_number < 1:
            raise ValueError(f"build_number must be >= 1, got {build_number}")
        job_url = self._job_url(job_name)
        stub = Job.__new__(Job)
        stub.name, stub.url, stub.baseurl, stub.jenkins = job_name, job_url, job_url, self._jenkins
        with self._guard():
            build = Build(f"{job_url}/{build_number}", build_number, job=stub, depth=0)
            console = self.requester.get_and_confirm_status(f"{build.baseurl}/consoleText").text
            sections = parse_console_sections(console)
            if not sections or all(s.duration_seconds == 0.0 for s in sections):
                ts_r = self.requester.get_and_confirm_status(
                    f"{build.baseurl}/timestamps/?elapsed=HH:mm:ss.SSS&appendLog", valid=[200, 404]
                )
                if ts_r.status_code == 200 and (ts_secs := parse_console_sections(ts_r.text)):
                    sections = ts_secs
            if "WorkflowRun" in str(build._data.get("_class", "")) and not sections:
                wf = self.requester.get_and_confirm_status(
                    f"{build.baseurl}/wfapi/describe", valid=[200, 404]
                )
                stages = wf.json().get("stages", []) if wf.status_code == 200 else []
                sections = tuple(
                    SectionTiming(
                        str(st["name"]), max(0.0, float(st.get("durationMillis", 0)) / 1000.0)
                    )
                    for st in stages
                    if isinstance(st, Mapping) and st.get("name")
                )
        raw_status, ts_ms = build.get_status(), build._data.get("timestamp")
        status = (
            str(raw_status)
            if raw_status
            else ("RUNNING" if build._data.get("building") else "UNKNOWN")
        )
        started = float(ts_ms) / 1000.0 if isinstance(ts_ms, (int, float)) and ts_ms > 0 else 0.0
        desc = str(d).strip() if isinstance(d := build._data.get("description"), str) else ""
        pkg_ver = extract_package_version(console) or (desc.split()[0] if desc else None)
        return BuildRecord(
            job_name=job_name,
            build_number=build_number,
            status=status,
            duration_seconds=max(0.0, build.get_duration().total_seconds()),
            started_at_epoch=started,
            package_version=pkg_ver,
            sections=sections,
            resumed_after_restart=has_resumed_after_restart(console),
        )

    def get_queue_items(self) -> list[QueueItemInfo]:
        tree = "items[id,why,blocked,buildable,stuck,task[name]]"
        with self._guard():
            raw_items = self._jenkins.get_data(f"{self.base_url}/queue/api/python", tree=tree).get(
                "items", []
            )
        items: list[QueueItemInfo] = []
        for item in raw_items:
            if isinstance(item, Mapping) and "id" in item:
                items.append(
                    QueueItemInfo(
                        queue_id=int(item["id"]),
                        job_name=str(item.get("task", {}).get("name", "")),
                        why=item.get("why"),
                        blocked=bool(item.get("blocked", False)),
                        buildable=bool(item.get("buildable", False)),
                        stuck=bool(item.get("stuck", False)),
                    )
                )
        return items

    def is_quieting_down(self) -> bool:
        with self._guard():
            return bool(self._jenkins.is_quieting_down)

    def quiet_down(self) -> None:
        if (
            SafetyPolicy.is_test_buildfarm_jenkins_url(self.base_url)
            and not self.allow_controller_admin
        ):
            raise SafetyViolationError(
                "quiet_down on test buildfarm requires explicit admin opt-in"
            )
        with self._guard("quiet_down"):
            self._jenkins.quiet_down()

    def cancel_quiet_down(self) -> None:
        if (
            SafetyPolicy.is_test_buildfarm_jenkins_url(self.base_url)
            and not self.allow_controller_admin
        ):
            raise SafetyViolationError(
                "cancel_quiet_down on test buildfarm requires explicit admin opt-in"
            )
        with self._guard("cancel_quiet_down"):
            self._jenkins.cancel_quiet_down()

    def restart_controller(self) -> None:
        SafetyPolicy.validate_jenkins_url(self.base_url, allow_mutation=True)
        if (
            SafetyPolicy.is_test_buildfarm_jenkins_url(self.base_url)
            and not self.allow_controller_admin
        ):
            raise SafetyViolationError(
                "restart_controller on test buildfarm requires explicit admin opt-in"
            )
        with self._guard("restart_controller"):
            try:
                self.requester.post_and_confirm_status(
                    f"{self.base_url}/restart", data="", valid=[200, 302, 502, 503]
                )
            except (JenkinsEndpointBlockedError, OSError):
                return

    def invoke_job(self, job_name: str, params: Mapping[str, Any] | None = None) -> int | None:
        with self._guard("invoke_job"):
            SafetyPolicy.validate_testfarm_job_mutation(
                self.base_url, job_name, self.allowed_mutation_prefixes
            )
            job = self._jenkins.get_job_by_url(self._job_url(job_name), job_name)
            job._data.setdefault("actions", [])
            job._data.setdefault("property", [])
            data = getattr(job.invoke(build_params=dict(params) if params else None), "_data", None)
            return int(data["id"]) if isinstance(data, Mapping) and "id" in data else None

    def delete_build(self, job_name: str, build_number: int) -> None:
        with self._guard("delete_build"):
            SafetyPolicy.validate_testfarm_job_mutation(
                self.base_url, job_name, self.allowed_mutation_prefixes
            )
            if build_number < 1:
                raise ValueError(f"build_number must be >= 1, got {build_number}")
            self.requester.post_and_confirm_status(
                f"{self._job_url(job_name)}/{build_number}/doDelete", data=""
            )

    def delete_job(self, job_name: str) -> None:
        with self._guard("delete_job"):
            SafetyPolicy.validate_testfarm_job_mutation(
                self.base_url, job_name, self.allowed_mutation_prefixes
            )
            job_url = self._job_url(job_name)
            probe = self.requester.get_and_confirm_status(f"{job_url}/config.xml", valid=[200, 404])
            if probe.status_code == 404:
                raise JenkinsOperationError(f"Unknown Jenkins job: {job_name}")
            self.requester.post_and_confirm_status(f"{job_url}/doDelete", data="")

    def create_or_update_job(self, job_name: str, config_xml: str) -> None:
        with self._guard("create_or_update_job"):
            SafetyPolicy.validate_testfarm_job_mutation(
                self.base_url, job_name, self.allowed_mutation_prefixes
            )
            job_url = self._job_url(job_name)
            root_tag = ET.fromstring(config_xml).tag
            probe = self.requester.get_and_confirm_status(f"{job_url}/config.xml", valid=[200, 404])
            if probe.status_code == 200:
                if ET.fromstring(probe.text).tag == root_tag:
                    self.requester.post_xml_and_confirm_status(
                        f"{job_url}/config.xml", data=config_xml
                    )
                    return
                self.requester.post_and_confirm_status(f"{job_url}/doDelete", data="")
            _, folder_parts, short_name = self._jenkins.jobs._split_job_name(job_name)
            create_url = self._jenkins.jobs._get_create_url(folder_parts)
            self.requester.post_xml_and_confirm_status(
                create_url, data=config_xml, params={"name": short_name}
            )
