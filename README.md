# ros-buildfarm-pipelines

Metrics-driven feasibility study and iterative Proof of Concept (PoC) for migrating ROS 2 Jenkins buildfarm jobs from **Freestyle ("freeform") jobs** to **Jenkins Pipelines**.

## Objectives

- **Controller Reboot & Crash Resilience**: Eliminate the loss of **running and queued builds** (and broken downstream release cascades) when the Jenkins controller stalls, crashes (`SIGKILL`), or restarts.
- **Pipeline Migration Benefits**: Quantify operational and maintainability improvements unlocked by Jenkins Pipelines (durable agent step execution, Pipeline-as-Code / Shared Libraries, stage-level observability, structured retries, and reduced job-count/XML overhead) while respecting controller JVM heap constraints.
- **Buildfarm Optimizations**: Benchmark execution efficiency improvements—specifically eliminating redundant per-job `docker build` cycles and reusing base images/layers across builds.
- **Iterative Exploration**: Start with a foundational **ROS 2 `lyrical` core `release` slice** (`Ubuntu 26.04 resolute amd64`) and expand across iterations to larger package sets, multi-arch (`arm64`), **`rolling`**, additional Pipeline designs, and `devel`/`ci` job families.

## 3-Tier Execution Strategy

1. **Production (`build.ros2.org`) — Strictly Read-Only Baseline**: Extract real-world build timings, job counts, and queue patterns via Python `jenkinsapi` scripts.
2. **Local Headless Docker Compose Buildfarm — Primary PoC & Chaos Lab**: 100% programmatic, zero-GUI replica (`jenkins` controller + DinD Swarm `agent` + `reprepro` APT `repo`) provisioned with forked buildfarm cookbooks (`cinc-solo` + JCasC) to test Pipeline plugins, run end-to-end `release` cascades, and execute automated controller crash/reboot experiments.
3. **Test Buildfarm (`build.test.ros2.org`) — Coordinated Staging Validation**: Used in later iterations with advance coordination from the buildfarm maintainers group once changes are proven locally.

## Repository Layout (Source of Truth)

- [`docs/tdd.md`](docs/tdd.md) — Living Technical Design Document (published to the [Google Drive project folder](https://drive.google.com/drive/folders/1OIJLAvCTdJkqgtGF5NM9CFCwcld7Ctrf)).
- `docker/` *(planned)* — Headless Docker Compose topology and `cinc-solo` bootstrap configs for the local buildfarm replica.
- `tools/` *(planned)* — Python (`jenkinsapi`) CLI utilities for job orchestration, chaos/reboot benchmarks, metrics collection, and safe storage cleanup (`reprepro`, DinD volumes/images, Jenkins build retention).
- `submodules/` *(planned)* — Git submodules tracking `KmoM88/*` forks of upstream repositories (`cookbook-ros-buildfarm`, `ros_buildfarm`, `ros_buildfarm_config`).
- [`AGENTS.md`](AGENTS.md) — Mandatory safety guardrails, API constraints, storage hygiene rules, and fork/submodule policies.
