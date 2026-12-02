"""Pure safety guardrails for Jenkins endpoints, buildfarm configs, and reprepro paths."""

from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import urlparse

from buildfarm_tools.core.errors import SafetyViolationError

LOCAL_LAB_HOSTS: frozenset[str] = frozenset({"jenkins", "localhost", "127.0.0.1"})
TEST_BUILDFARM_HOSTS: frozenset[str] = frozenset({"build.test.ros2.org"})
MUTABLE_JENKINS_HOSTS: frozenset[str] = LOCAL_LAB_HOSTS | TEST_BUILDFARM_HOSTS


def is_local_lab_jenkins_url(url: str) -> bool:
    p = urlparse(url) if isinstance(url, str) and url.strip() else None
    return bool(p and p.scheme in {"http", "https"} and p.hostname in LOCAL_LAB_HOSTS)


def is_test_buildfarm_jenkins_url(url: str) -> bool:
    p = urlparse(url) if isinstance(url, str) and url.strip() else None
    return bool(p and p.scheme in {"http", "https"} and p.hostname in TEST_BUILDFARM_HOSTS)


def validate_jenkins_url(url: str, *, allow_mutation: bool) -> None:
    p = urlparse(url) if isinstance(url, str) and url.strip() else None
    if not p or p.scheme not in {"http", "https"} or not p.hostname:
        raise SafetyViolationError(f"Invalid Jenkins URL: {url!r}")
    if allow_mutation and p.hostname not in MUTABLE_JENKINS_HOSTS:
        raise SafetyViolationError(
            f"Mutations are forbidden on Jenkins URL (strictly read-only): {url!r}"
        )


def validate_testfarm_job_mutation(
    url: str, job_name: str, allowed_prefixes: Sequence[str] = ()
) -> None:
    if not is_test_buildfarm_jenkins_url(url):
        return
    clean_job = job_name.strip() if isinstance(job_name, str) else ""
    prefixes = tuple(p.strip() for p in allowed_prefixes if isinstance(p, str) and p.strip())
    if not clean_job or not prefixes:
        raise SafetyViolationError(
            "Test buildfarm mutations require a non-empty job_name and explicit allowed_prefixes"
        )
    if not any(clean_job.startswith(prefix) for prefix in prefixes):
        raise SafetyViolationError(
            f"Job {clean_job!r} on {url!r} is outside allowed PoC prefixes {prefixes!r}"
        )


def validate_testfarm_view_mutation(
    url: str, view_name: str, allowed_prefixes: Sequence[str] = ()
) -> None:
    if not is_test_buildfarm_jenkins_url(url):
        return
    clean_view = view_name.strip() if isinstance(view_name, str) else ""
    prefixes = tuple(p.strip() for p in allowed_prefixes if isinstance(p, str) and p.strip())
    if not clean_view or not prefixes:
        raise SafetyViolationError(
            "Test buildfarm mutations require a non-empty view_name and explicit allowed_prefixes"
        )
    if not any(clean_view.startswith(prefix) for prefix in prefixes):
        raise SafetyViolationError(
            f"View {clean_view!r} on {url!r} is outside allowed PoC prefixes {prefixes!r}"
        )


def validate_buildfarm_configs(
    index_data: Mapping[str, Any], release_build_data: Mapping[str, Any]
) -> None:
    if not isinstance(index_data, Mapping) or not isinstance(release_build_data, Mapping):
        raise SafetyViolationError("Buildfarm configuration payloads must be mappings")
    if not is_local_lab_jenkins_url(index_data.get("jenkins_url", "")):
        raise SafetyViolationError("index.yaml jenkins_url must target local lab")
    dists = index_data.get("distributions")
    lyrical = dists.get("lyrical") if isinstance(dists, Mapping) else None
    if index_data.get("notification_emails") != [] or not isinstance(lyrical, Mapping):
        raise SafetyViolationError("index.yaml requires empty notification_emails and lyrical")
    if lyrical.get("notification_emails") != [] or any(
        not isinstance(c, Mapping) or c.get("notification_emails", []) != [] for c in dists.values()
    ):
        raise SafetyViolationError("All index.yaml notification_emails must be empty []")
    n = release_build_data.get("notifications")
    if not isinstance(n, Mapping) or n.get("emails") != [] or n.get("maintainers") is not False:
        raise SafetyViolationError("release-build.yaml requires emails=[] and maintainers=False")
    repo = release_build_data.get("target_repository")
    p = urlparse(repo) if isinstance(repo, str) else None
    if not p or p.scheme not in {"http", "https"} or p.hostname != "repo":
        raise SafetyViolationError(f"target_repository must target 'repo', got {repo!r}")


def validate_reprepro_operation(path_or_arg: str) -> None:
    if not isinstance(path_or_arg, str) or not path_or_arg.strip():
        raise SafetyViolationError(f"Invalid reprepro path or argument: {path_or_arg!r}")
    if any(s in {"pool", "dists", ".."} for s in path_or_arg.replace("\\", "/").split("/") if s):
        raise SafetyViolationError(f"Direct pool/dists path mutation is forbidden: {path_or_arg!r}")


class SafetyPolicy:
    LOCAL_LAB_HOSTS: frozenset[str] = LOCAL_LAB_HOSTS
    TEST_BUILDFARM_HOSTS: frozenset[str] = TEST_BUILDFARM_HOSTS
    MUTABLE_JENKINS_HOSTS: frozenset[str] = MUTABLE_JENKINS_HOSTS
    is_local_lab_jenkins_url = staticmethod(is_local_lab_jenkins_url)
    is_test_buildfarm_jenkins_url = staticmethod(is_test_buildfarm_jenkins_url)
    validate_jenkins_url = staticmethod(validate_jenkins_url)
    validate_testfarm_job_mutation = staticmethod(validate_testfarm_job_mutation)
    validate_testfarm_view_mutation = staticmethod(validate_testfarm_view_mutation)
    validate_buildfarm_configs = staticmethod(validate_buildfarm_configs)
    validate_reprepro_operation = staticmethod(validate_reprepro_operation)
