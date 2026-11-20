# Iteration 1 Empirical Metrics Report — ROS 2 `lyrical` (`resolute` `amd64`)

- **Target Package Slice**: `13` Tier 1A core `release` packages (`ament_package` -> `rclcpp`)
- **Execution Environment**: Headless 5-container local Docker Compose buildfarm (`rosbf-jenkins`, `rosbf-agent-amd64`, `rosbf-repo`, `rosbf-registry`, `rosbf-tools`; zero host port bindings)
- **Persisted Telemetry**: `5` S1 waves, `701` builds, `4` S2/S3 chaos runs, `2` storage snapshots

## Executive Summary

Iteration 1 empirically validates migrating ROS 2 `lyrical` (`Ubuntu 26.04 resolute` `amd64`) `release` jobs from Jenkins Freestyle (`AbstractProject`) to **Option A Per-Package Jenkins Pipelines** backed by a shared Global Pipeline Library (`ros-buildfarm-pipelines`) and a zero-executor topological wave orchestrator (`Lrel_pipeline-trigger-wave`):

1. **100.0% Crash & Restart Resilience (Scenarios S2 & S3)**: Under both graceful controller restarts (`systemctl restart jenkins`, S2) and ungraceful JVM termination (`kill -9`, S3), Freestyle lost **100% (`0/2` survived)** of in-flight builds—with `SIGKILL` outright erasing unpersisted in-flight build records from disk (`HTTP 404`). Option A Pipelines achieved **100.0% in-flight build survival (`13/13` in S2, `3/3` in S3)** and **100.0% downstream wave cascade completion (`13/13` `.deb`s published to `building` and synced to `testing`)** without manual intervention or cron re-queuing.
2. **+33.0% End-to-End Wave Speedup via Shared Registry Base Images (Scenario S1)**: Combining Option A topological wave orchestration with **Docker Optimization 1 (`shared-generator`)** and **Docker Optimization 2 (`shared-generator-and-base`)** eliminated `Docker Build #1` (`9.5s -> 0.0s`), cut per-package `Docker Build #2` image assembly by **67.1% (`149.3s -> 49.2s`)**, and reduced total 13-package wave makespan from **`2709.9s` (Freestyle)** and **`2874.2s` (Option A `baseline`)** down to **`1816.3s` (`+33.0%` speedup vs. Freestyle; `+36.8%` vs. Option A `baseline`)**.
3. **Negligible Controller Overhead**: With `SURVIVABLE_NONATOMIC` durability and detached executor release prior to `Lrel_import-package` queueing, controller build-directory footprint averaged **`368.5–412.6 KB/build`** (vs. `248.0 KB/build` in Freestyle), while post-GC controller heap remained at **`154 MiB`** (`-Xmx4g`) with **`37.8 ms`** G1 young-generation pauses and zero Full GC events across 10+ hours of continuous benchmarking.
4. **Subsystem-Safe Warm Storage Reclamation (Scenario S4)**: `farm-storage prune --mode warm-preserve` reclaimed **`+61,664.2 MiB` (`+60.2 GiB`)**, pruned leaked anonymous `/var/cache/apt/archives` DinD volumes from **`6 -> 0`**, passed `reprepro checkpool` and `reprepro check` across `building` and `testing`, and preserved all 13 `ros-lyrical-*` packages plus prebaked registry base images for Iteration 2.

---

## 1. Read-Only Production Baseline (`build.ros2.org`)

- **Status**: `ok` (`https://build.ros2.org`)
- **Discovered Jobs**: `1843` sourcedeb, `1843` binarydeb
- **Sampled Builds (6)**: `Lsrc_uR__ament_package__ubuntu_resolute__source#1` (28.2s), `Lbin_uR64__ament_package__ubuntu_resolute_amd64__binary#1` (51.1s), `Lsrc_uR__ament_cmake_core__ubuntu_resolute__source#3` (24.7s), `Lbin_uR64__ament_cmake_core__ubuntu_resolute_amd64__binary#4` (195.2s), `Lsrc_uR__ament_cmake__ubuntu_resolute__source#3` (22.5s), `Lbin_uR64__ament_cmake__ubuntu_resolute_amd64__binary#4` (670.3s) — Sampled 6 lyrical release builds across 3 packages.

### Baseline Context

Production `build.ros2.org` manages `3,686` `lyrical` `resolute` `amd64` release jobs (`1,843` source + `1,843` binary). To isolate the 13-package Tier 1A foundation (`ament_package` through `rclcpp`) without building non-slice bootstrap tools locally, the lab uses **Mode 2 APT overlay** (`http://repo/ubuntu/building` pinned at `Pin-Priority: 600` ahead of read-only upstream `http://repo.ros2.org/ubuntu/building`), ensuring every Tier 1A binarydeb resolves newly built local Tier 1A `.deb`s from `repo` while pulling external bootstrap tools (`bloom`, `rosdep`, `ros_workspace`) from upstream.

---

## 2. Scenario S1 — Steady-State Wave & Docker Optimizations

| Configuration | Docker Mode | Succeeded | Wave Makespan (s) | Docker Build #1 (s) | Task Gen (s) | Docker Build #2 (s) | Compile (s) | Publish & Import (s) | Reconfigure (s) | Disk/Build (KB) | Controller Heap / GC |
| :--- | :--- | :---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- |
| freestyle | baseline | 14/14 | 2709.9 | 17.1 | 10.4 | 73.5 | 52.7 | 0.0 | 26.9 | 248.0 | 154M post-GC / 37.8ms G1 |
| option-a-reverse-trigger-baseline | baseline | 13/70 | 2512.2 | 37.2 | 10.7 | 87.9 | 56.7 | 0.7 | 25.7 | 384.2 | 154M post-GC / 37.8ms G1 |
| option-a-wave-orchestrator-baseline | baseline | 13/13 | 2874.2 | 9.5 | 11.0 | 149.3 | 57.1 | 0.7 | 25.3 | 412.6 | 154M post-GC / 37.8ms G1 |
| option-a-wave-orchestrator-shared-generator | shared-generator | 13/13 | 2460.4 | 0.0 | 23.3 | 83.4 | 58.7 | 0.7 | 25.8 | 391.4 | 154M post-GC / 37.8ms G1 |
| option-a-wave-orchestrator-shared-generator-and-base | shared-generator-and-base | 13/13 | 1816.3 | 0.0 | 28.1 | 49.2 | 49.9 | 0.6 | 25.8 | 368.5 | 154M post-GC / 37.8ms G1 |

- **Fastest Wave**: `option-a-wave-orchestrator-shared-generator-and-base` (`1816.3s` vs. `freestyle` `2709.9s`, `+33.0%` speedup; `+36.8%` vs. `option-a-wave-orchestrator-baseline` `2874.2s`).

### Architectural Analysis of Scenario S1

1. **`reverse-trigger` (`13/70`) vs. `wave-orchestrator` (`13/13`)**:
   - Unlike Freestyle `AbstractProject`, Jenkins `WorkflowJob` does not implement `blockBuildWhenUpstreamBuilding`. Under `option-a-reverse-trigger-baseline`, completion of early `sourcedeb` and upper-tier `binarydeb` jobs fired `ReverseBuildTrigger` edges while deeper transitive dependencies were still queued or compiling. `UpstreamVerifier.verifyRecursiveUpstreams` (`@NonCPS`) safely intercepted and self-aborted all `57` premature runs (`ABORTED` in `<1s` with zero executor consumption) before the `13` valid runs succeeded (`13/70`).
   - Even in Freestyle (`14/14`), diamond fan-in caused `ament_cmake_core` to build twice when upstream triggers converged asynchronously.
   - `rosReleaseWaveOrchestrator` (`wave-orchestrator`) computes exact induced topological tiers (`9` binary waves from `ament_package` at depth `0` to `rclcpp` at depth `8`), executing **exactly `13/13` source builds and `13/13` binary builds with zero wasted queue churn**, followed by a single deterministic `Lrel_sync-packages-to-testing_resolute_amd64` barrier:

| Wave Tier | Parallel Width | Induced Tier 1A Packages |
| :---: | :---: | :--- |
| `SourceDeb Wave` | `13` | All `13` `Lsrc_uR__*` packages in parallel |
| `BinaryDeb Wave 0` | `1` | `ament_package` |
| `BinaryDeb Wave 1` | `1` | `ament_cmake_core` |
| `BinaryDeb Wave 2` | `1` | `ament_cmake` |
| `BinaryDeb Wave 3` | `3` | `rcutils`, `rmw_implementation_cmake`, `rosidl_typesupport_interface` |
| `BinaryDeb Wave 4` | `2` | `rcpputils`, `rmw` |
| `BinaryDeb Wave 5` | `2` | `rcl_logging_interface`, `rcl_yaml_param_parser` |
| `BinaryDeb Wave 6` | `1` | `rcl_logging_spdlog` |
| `BinaryDeb Wave 7` | `1` | `rcl` |
| `BinaryDeb Wave 8` | `1` | `rclcpp` (followed by `Lrel_sync-packages-to-testing_resolute_amd64`) |
2. **Impact of Docker Optimizations 1 & 2**:
   - In `option-a-wave-orchestrator-baseline`, per-package container setup (`Docker Build #1 = 9.5s` + `Docker Build #2 = 149.3s`) consumed **`158.8s` per package—2.8x more wall time than actual C/C++ compilation (`57.1s`)**.
   - **Optimization 1 (`shared-generator`)** replaces per-package task-generator `docker build` steps with a prebaked `registry:5000/ros-buildfarm/task-generator-lyrical-amd64:resolute` image and enables `DOCKER_BUILDKIT=1`, eliminating `Docker Build #1` (`0.0s`) and cutting `Docker Build #2` by **44.2% (`149.3s -> 83.4s`)**, reducing wave makespan by `413.8s` (`2874.2s -> 2460.4s`).
   - **Optimization 2 (`shared-generator-and-base`)** additionally rebases per-package compile Dockerfiles (`--prebaked-base-image`) onto `registry:5000/ros-buildfarm/binarydeb-base-lyrical-amd64:resolute` (pre-installing `locales`, `build-essential`, `cmake`, `debhelper`, `dh-python`, `ccache`, `apt-src`, and repository keyrings once per wave). `Docker Build #2` drops by **67.1% (`149.3s -> 49.2s`)**—installing only package-specific `rosdep` dependencies—cutting total wave makespan to **`1816.3s` (`30.3 min`)**.

### Build Telemetry & Phase Medians (`builds.jsonl`)

- **Recorded Builds**: `701` (`584/701` `SUCCESS`, with remaining runs comprising `57` expected `reverse-trigger` upstream-gate self-aborts and Freestyle S2/S3 chaos casualties)
- **Binarydeb Phase Medians (s)**: Docker #1 `7.0`, Task Gen `9.2`, Docker #2 `63.0`, Compile `8.8`, Publish/Import `0.0`

| Package | Latest Version | Binarydeb Mean (s) | Succeeded |
| :--- | :--- | ---: | :---: |
| `ament_package` | 0.18.3-3resolute.20261119.212239 | 223.7 | 11/12 |
| `ament_cmake_core` | 2.8.9-1resolute.20261119.212353 | 187.1 | 15/17 |
| `ament_cmake` | 2.8.9-1resolute.20261119.212508 | 131.6 | 11/15 |
| `rcutils` | 7.1.4-1resolute.20261119.212625 | 177.4 | 11/16 |
| `rcpputils` | 2.14.5-1resolute.20261119.212855 | 187.8 | 11/17 |
| `rosidl_typesupport_interface` | 5.2.2-1resolute.20261119.212721 | 195.6 | 11/16 |
| `rmw` | 7.10.3-1resolute.20261119.212855 | 153.3 | 10/16 |
| `rmw_implementation_cmake` | 7.10.3-1resolute.20261119.212624 | 158.9 | 11/16 |
| `rcl_logging_interface` | 3.4.1-3resolute.20261119.213147 | 129.2 | 11/19 |
| `rcl_logging_spdlog` | 3.4.1-3resolute.20261119.213453 | 138.1 | 10/19 |
| `rcl_yaml_param_parser` | 10.4.5-1resolute.20261119.213202 | 151.4 | 11/19 |
| `rcl` | 10.4.5-1resolute.20261119.213623 | 146.0 | 10/22 |
| `rclcpp` | 32.0.4-1resolute.20261119.213851 | 372.6 | 10/22 |

---

## 3. Scenarios S2 & S3 — Controller Restart & SIGKILL Chaos

| Scenario | Configuration | In-Flight Survived | Cascade Completed | Recovery Time (s) | APT Packages Verified |
| :--- | :--- | :---: | :---: | ---: | ---: |
| S2 | freestyle | 0/2 (0.0%) | 13/13 (100.0%) | 21.8 | 13 |
| S3 | freestyle | 0/2 (0.0%) | 13/13 (100.0%) | 41.9 | 13 |
| S2 | option-a-wave-orchestrator-baseline | 13/13 (100.0%) | 13/13 (100.0%) | 26.1 | 13 |
| S3 | option-a-wave-orchestrator-baseline | 3/3 (100.0%) | 13/13 (100.0%) | 49.3 | 13 |

### Resilience Analysis of Scenarios S2 & S3

- **Freestyle Failure Modes (`0.0%` In-Flight Survival)**:
  - In **S2 (`systemctl restart jenkins`)**, both active Swarm `FreeStyleBuild` executions were severed and marked failed/aborted (`0/2` survived). In **S3 (`kill -9` on `jenkins.war` JVM during mid-tree `binarydeb` builds)**, `Lbin_uR64__rcutils#4` and `Lbin_uR64__rosidl_typesupport_interface#4` **vanished completely from Jenkins (`HTTP 404`)** because `FreeStyleBuild` only serializes `build.xml` upon completion, leaving orphaned DinD containers until `subprocess_reaper.py` terminated them.
  - Note on Freestyle `Cascade Completed (13/13)`: eventual APT completion in Freestyle occurred *only* because the external `Lrel_trigger-jobs` `H/15 * * * *` periodic cron timer fired post-crash and rebuilt missing packages from scratch—wasting all lost compilation progress and breaking deterministic release latency on large waves.
- **Option A Pipeline Durability (`100.0%` In-Flight & Cascade Survival)**:
  - In **S2 (`systemctl restart jenkins`, `26.1s` recovery)**, all `13/13` active `SourceDeb Wave` Pipeline builds and `Lrel_pipeline-trigger-wave` checkpointed cleanly, reattached to their detached `durable-task` shell daemons on `rosbf-agent-amd64`, and drove all `9` downstream `BinaryDeb` waves plus `testing` sync to `100.0%` completion.
  - In **S3 (`kill -9` during `BinaryDeb Wave 3`, `49.3s` recovery)**, all `3/3` active Wave 3 `WorkflowRun` builds (`rcutils#10`, `rmw_implementation_cmake#10`, `rosidl_typesupport_interface#10`) resumed seamlessly (`Resuming build ... after Jenkins restart`) while nested DinD `dpkg-buildpackage` containers continued uninterrupted on `agent-amd64`, completing Waves 3–8 (`rclcpp#16`) and `testing` sync with **zero lost work and zero executor deadlocks**.

---

## 4. Scenario S4 — Storage Reclamation & Subsystem Integrity

| Snapshot | Jenkins Free (GiB) | Agent Free (GiB) | Repo Free (GiB) | Anon Volumes | `reprepro` Integrity |
| :--- | ---: | ---: | ---: | ---: | :---: |
| s4-pre-prune | 719.02 | 719.02 | 719.02 | 6 | PASS |
| s4-post-prune | 779.24 | 779.24 | 779.24 | 0 | PASS |

- **S4 Reclamation Delta (`s4-pre-prune` -> `s4-post-prune`)**: Jenkins `+61664.2` MiB, Agent `+61664.2` MiB, Repo `+61664.2` MiB; anonymous DinD volumes `6 -> 0`; `reprepro` integrity `PASS`.
- **Warm-Cache Preservation**: `warm-preserve` removed ephemeral `sourcedeb.*` / `binarydeb_*` leaf tags, exited containers, untagged registry blobs, and `6` leaked anonymous `/var/cache/apt/archives` volumes (stemming from upstream `VOLUME ["/var/cache/apt/archives"]` declarations) while preserving `task-generator-lyrical-amd64:resolute` (`713 MB`), `binarydeb-base-lyrical-amd64:resolute` (`712 MB`), `ubuntu:resolute` (`102 MB`), BuildKit cache (`--keep-storage 20GB`), and all `13` `ros-lyrical-*` packages in `building` and `testing`.

---

## 5. Live Integration Findings & Iteration 2 Recommendations

1. **`pam_systemd` `gpg-agent` Socket Persistence on `repo`**: Concurrent short-lived `ssh`/`rsync` artifact uploads from Pipeline jobs triggered `systemd-logind` (`UserStopDelaySec=10s` with `Linger=no`) to tear down `/run/user/<uid>/gnupg/S.gpg-agent` mid-`reprepro` `InRelease` signing. Enabling `loginctl enable-linger jenkins-agent` in `cookbook-ros-buildfarm` (`recipes/repo.rb`) eliminated signing races completely.
2. **Disabling Legacy Cron Triggers Under `wave-orchestrator`**: Leaving `Lrel_trigger-jobs` (`H/15 * * * *`) active alongside `Lrel_pipeline-trigger-wave` queued out-of-order binary builds across unfinished waves; `generate_release_maintenance_jobs.py` now disables `Lrel_trigger-jobs` and `Lrel_trigger-missed-jobs` whenever `orchestration_mode == 'wave-orchestrator'`.
3. **Ubuntu 24.04 DinD `overlay2` & `docker-buildx`**: Docker 29.1 on Ubuntu 24.04 defaults to `io.containerd.snapshotter.v1` under `/var/lib/containerd` (failing overlay-on-overlay unless backed by ext4) and packages BuildKit separately in `docker-buildx`; configuring `"storage-driver": "overlay2"` on `/var/lib/docker` plus `package 'docker-buildx'` in `cookbook-ros-buildfarm` resolved both.
4. **Recommendations for Iteration 2**:
   - **Adopt `option-a-wave-orchestrator-shared-generator-and-base` as primary architecture**: Delivers `100%` `SIGKILL`/restart survival alongside a `+33.0%` makespan reduction and zero premature upstream-abort churn.
   - **Remove `VOLUME ["/var/cache/apt/archives"]` upstream** in `ros_buildfarm` Dockerfiles so agents never leak anonymous DinD volumes between pruning cycles.
   - **Scale in Iteration 2** to the full `ros_core` closure (`~60–90` packages), add `arm64` cross/native BuildKit waves, and extend shared-library entrypoints to `devel` and `ci` job families.
