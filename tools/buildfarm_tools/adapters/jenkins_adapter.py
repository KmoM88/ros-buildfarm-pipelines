"""Triple-guarded jenkinsapi requester and Jenkins port definitions."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Final, Protocol
from urllib.parse import unquote, urlparse

from jenkinsapi.utils.crumb_requester import CrumbRequester

from buildfarm_tools.core.errors import JenkinsEndpointBlockedError, SafetyViolationError
from buildfarm_tools.core.models import BuildRecord
from buildfarm_tools.core.safety_policy import SafetyPolicy

_READONLY_HTTP_METHODS: Final[frozenset[str]] = frozenset({"GET", "HEAD"})
MUTATING_JENKINS_PATH_SEGMENTS: Final[frozenset[str]] = frozenset(
    {
        *("build", "buildwithparameters", "polling", "quietdown", "cancelquietdown", "dodelete"),
        *("dowipeoutworkspace", "disable", "enable", "restart", "saferestart", "exit", "safeexit"),
        *("reload", "createitem", "script", "scripttext", "stop", "term", "kill", "configsubmit"),
        "cancelitem",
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


class JenkinsPort(Protocol):
    def list_job_names(self) -> list[str]: ...
    def get_job_state(self, job_name: str) -> JobState: ...
    def get_build_record(self, job_name: str, build_number: int) -> BuildRecord: ...
    def get_recent_build_numbers(self, job_name: str, limit: int | None = 10) -> list[int]: ...
    def get_queue_items(self) -> list[QueueItemInfo]: ...
    def is_quieting_down(self) -> bool: ...
    def quiet_down(self) -> None: ...
    def cancel_quiet_down(self) -> None: ...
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
