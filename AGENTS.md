# AGENTS.md — Project Rules & Operational Guardrails

This document defines mandatory rules, safety boundaries, and engineering conventions for all agents and contributors working in `ros-buildfarm-pipelines`.

## 1. Project Mission & Iterative Scope

- **Objective**: Explore the feasibility of migrating ROS 2 Jenkins buildfarm jobs from Freestyle ("freeform") jobs to Jenkins Pipelines via a metrics-driven, multi-iteration MVP/PoC.
- **Primary Problem**: Prevent **running and queued job loss** (and broken downstream release cascades) when the Jenkins controller stalls, crashes (`SIGKILL`), or reboots, while capturing broader Pipeline advantages and buildfarm optimizations (such as Docker image/layer reuse across jobs).
- **Iterative Scope**:
  - **Iteration 1** *(Completed)*: Target **ROS 2 `lyrical`** on **Ubuntu 26.04 (`resolute`) `amd64`**, focusing on the 13-package Tier 1A core `release` slice (`ament_package` → `rclcpp`) against the local headless Docker Compose buildfarm replica (`Option A` `wave-orchestrator` + `Opts 1 & 2` validated).
  - **Iteration 2** *(Completed)*: Kept the exact same **13-package ROS 2 `lyrical` (`ubuntu:resolute:amd64`) slice** in the local lab and benchmarked **Docker Build & Container Optimizations** (`D1` BuildKit persistent APT cache mount + `VOLUME` removal, `D2` zero-`docker build` ephemeral `docker run --rm binarydeb-base`, and `D3` tiered `ament-base` image).
  - **Test Buildfarm Stage 1** *(Completed — `docs/tdd_test_buildfarm.md`, `docs/reports/testfarm_stage1_metrics_report.md`)*: Validate **Option 1A** side-by-side namespaced `lyrical` release builds (`poc_fs` stock Freestyle vs. `poc_pipe` Option A Per-Package Pipeline + Wave Orchestrator, **stock `baseline` Docker ONLY**, **no `reverse-trigger`**) on **`https://build.test.ros2.org`**, implemented in standalone `tools/testfarm_stage/` decoupled from the local Docker Compose lab, with all modified upstream tools and job/buildfarm configuration repos kept in `KmoM88/<repo>` submodule forks on descriptive test-named branches (`testfarm/lyrical-option1a-pipeline-orchestrator`).
  - **Subsequent Iterations (`docs/backlog.md`)**: Focused single-axis iterations—staging Docker/registry optimizations (`D3`, `GHCR`/`ECR`), Option B consolidated per-package Pipelines, dynamic APT-diff wave scaling to full `ros_core`, `devel`/`ci` job families, and **`rolling`**.

## 2. Execution Environments & Jenkins Safety Rules (CRITICAL)

Access to the production (`build.ros2.org`), test (`build.test.ros2.org`), and local Docker Compose Jenkins instances must obey strict boundaries:

1. **Production Buildfarm (`build.ros2.org`) — STRICTLY READ-ONLY**:
   - Only read metadata, configurations, plugin lists, build history, console timings, and queue metrics via API tokens.
   - **NEVER** create, trigger, reconfigure, disable, delete, or modify anything on the production buildfarm.
2. **Local Docker Compose Buildfarm — PRIMARY HEADLESS LAB**:
   - Deployed 100% programmatically (zero GUI, zero public/host IP dependency) using forked buildfarm cookbooks (`cinc-solo` + JCasC) across local containers (`jenkins`, DinD Swarm `agent`, and `reprepro` `repo`).
   - Destructive controller reboot/crash tests (`systemctl restart jenkins`, `kill -9`), plugin pinning experiments, and end-to-end local APT publishing are executed here first.
3. **Test Buildfarm (`build.test.ros2.org`) — ISOLATED NAMESPACED STAGING (`L*_poc_*` ONLY)**:
   - **NEVER** modify, reconfigure, disable, or delete any pre-existing jobs (`H*`, `J*`, `K*`, `R*`, `I*`, `doc_*`, or other users' custom distros), views, or nodes on `build.test.ros2.org`.
   - Write operations via `.env` (`TEST_BUILDFARM_USER` / `TEST_BUILDFARM_TOKEN`) using `jenkinsapi` are strictly restricted by code-level prefix guards to Option 1A PoC prefixes (`Lsrc_poc_fs_*`, `Lbin_poc_fs_*`, `Lrel_poc_fs_*`, `Lsrc_poc_pipe_*`, `Lbin_poc_pipe_*`, `Lrel_poc_pipe_*`, `Lrel_poc_clean*`).
   - Controller plugin additions, JCasC Shared Library registration, and Scenario `S2` controller restarts (`systemctl restart jenkins`) on `build.test.ros2.org` require coordination with the OSRF buildfarm maintainers.
4. **Jenkins API Client Library Only — NO Direct HTTP Requests**:
   - All Jenkins interactions from scripts must go through an established Python Jenkins API library (`jenkinsapi`, matching `ros_buildfarm`, or `python-jenkins`).
   - **NEVER** communicate with Jenkins using raw/direct HTTP requests (`requests`, `urllib`, `httpx`, `curl`, etc.).
5. **Credential & Confidential Infrastructure Hygiene**:
   - Even though `KmoM88/ros-buildfarm-pipelines` is private, **NEVER** hardcode, log, or commit Jenkins tokens, GitHub tokens, SSH private keys, internal/private IP addresses, or confidential operational/incident details from private organization repositories (`osrf/*-private`, `osrf/chef-osrf`, `osrf/osrf-terraform`, `osrf/buildfarmer`) into Git. Load credentials from environment variables or untracked local files.

## 3. Local Storage & Artifact Cleanup Rules

When reclaiming disk space in the local buildfarm lab, always use subsystem-native tools so metadata databases remain consistent:

- **APT Repository (`reprepro` on `repo` container)**:
  - **NEVER** delete `.deb`, `.dsc`, or `.tar.*` files directly from `/var/repos/ubuntu/*/pool/` or `dists/` with `rm`—doing so corrupts `reprepro`'s BerkeleyDB (`db/`).
  - Always remove packages via `reprepro` (`removesrc`, `remove`, `removematched`, followed by `deleteunreferenced` / `clearvanished`), preserving `ros_bootstrap` build tools unless resetting the entire volume.
  - Prune stale `publish-over-ssh` incoming staging directories only when no `import-package` job is active.
- **Jenkins Build History**:
  - Export build metrics first, then prune old builds via `jenkinsapi` or Jenkins `logRotator`/`buildDiscarder`—**never** `rm -rf` build directories under `/var/lib/jenkins/jobs/` while the Jenkins JVM is running.
- **Agent Nested Docker (`DinD`) & Local Registry**:
  - Prune per-package task images (`sourcedeb.*`, `binarydeb_*`), leaked containers, BuildKit cache, and anonymous `/var/cache/apt/archives` volumes (`docker volume prune`) inside the `agent` container while preserving shared base images when running warm-cache benchmarks. Run `registry garbage-collect --delete-untagged` for local registry storage.

## 4. GitHub & Upstream Repository Policy

The `gh` CLI is authenticated (`KmoM88`) with read access across public and authorized private repositories.

1. **Do Not Work Directly on Upstream Repositories**:
   - **NEVER** push branches, commit directly, or modify upstream repositories in `ros-infrastructure/*`, `osrf/*`, `ros/*`, `ros2/*`, `gazebo-tooling/*`, `gazebosim/*`, or any external organization directly.
2. **Read-Only Multi-Org Research**:
   - Read-only inspection via `gh` across `ros-infrastructure`, `osrf`, `ros`, `ros2`, `gazebo-tooling`, `gazebosim`, and related organizations is permitted to inform architecture analysis and design.
3. **Fork + Git Submodule Workflow**:
   - Every official upstream tool or job/buildfarm configuration repository (`ros_buildfarm`, `ros_buildfarm_config`, `cookbook-ros-buildfarm`, `reprepro-updater`, etc.) that needs modifications, plugin pins, or staging build definitions must live in its fork rather than being copied into ad-hoc directories in the base repo:
     1. Reuse or create a fork of the official repository under the `KmoM88` GitHub account (`KmoM88/<repo>`).
     2. Mount the `KmoM88/<repo>` fork as a **Git submodule** under `submodules/<repo>` in `ros-buildfarm-pipelines`.
     3. Cut clean branches from upstream named explicitly after what is being tested (e.g., `testfarm/lyrical-option1a-pipeline-orchestrator`), keeping all PoC/staging commits exclusively on the `KmoM88` fork.

## 5. Code, Repository & Google Drive Conventions

- **Programming Language**: Use **Python** for all tooling, Jenkins API clients, local lab orchestration helpers, storage cleanup scripts, and metric analyzers created in this repository.
- **Repository as Source of Truth**:
  - This Git repository (`KmoM88/ros-buildfarm-pipelines`) is the **primary workspace and single Source of Truth** for documentation, iterative TDD updates (`docs/tdd.md`), Docker Compose lab definitions, Python tooling, and forked submodules.
- **Google Drive Deliverables** (published as native Google Docs from Markdown sources in Git):
  - **Folder**: [`ros-buildfarm-pipelines`](https://drive.google.com/drive/folders/1OIJLAvCTdJkqgtGF5NM9CFCwcld7Ctrf) (Folder ID: `1OIJLAvCTdJkqgtGF5NM9CFCwcld7Ctrf`).
  - **Local Lab TDD (`gdoc`)**: Doc ID `1KTkLcTU85-Glg9MiT0SO_rLgWjeq-hFCLC9RUOC6Gac` (synced from `docs/tdd.md`; legacy initial `text/markdown` copy: `1XMR206cjB7K_RnKRJ7b2D2FOkq31huJy`).
  - **Test Buildfarm Staging TDD (`gdoc`)**: Doc ID `17b9a4_rfKNYDShugTjkHFlsv26xPlURofX2wJt3sluQ` (from `docs/tdd_test_buildfarm.md`).
  - **Test Buildfarm Stage 1 Metrics Report (`gdoc`)**: Doc ID `1KROdPtX6RCD6BpGA-nAHlb4pJnB9FABI5ayeS7oayOU` (from `docs/reports/testfarm_stage1_metrics_report.md`).
  - **Iteration 1 Metrics Report (`gdoc`)**: Doc ID `1I_zmlfykTLUaO66bv04qO2P7kmkgPAlWIXtrSJHlNcw` (from `docs/reports/iteration1_metrics_report.md`).
  - **Iteration 2 Container Metrics Report (`gdoc`)**: Doc ID `1ApDADqCvwCYokD8dDNQWqqOZNXbydW20keMQHRWwanw` (from `docs/reports/iteration2_container_metrics_report.md`).
  - **Iterations 1 & 2 Stakeholder Readout (`gslides`)**: Presentation ID `1Rz97lPLiIxICn-Y7VqlGAwyJtD0vu7wZqgNfBzNzb4E`.
  - **Future Iterations Backlog (`gdoc`)**: Doc ID `1nmtyt1LHyJwKuinu9sh5CI9ae5logcC8Rq08yQLqySw` (from `docs/backlog.md`).
  - **Role**: Hosts published milestone outputs generated from this repository—starting with the iterative Technical Design Document (TDD), and expanding over time to metrics reports, PoC results, and upstream migration proposals.
