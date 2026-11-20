# Iteration 2 Container & Docker Optimization Metrics Report — ROS 2 `lyrical` (`resolute` `amd64`)

- **Target Package Slice**: `13` Tier 1A core `release` packages (`ament_package` -> `rclcpp`)
- **Controlled Baseline (`B10`)**: `option-a-wave-orchestrator-shared-generator-and-base` (`1816.3s`)
- **Execution Environment**: Headless 5-container local Docker Compose buildfarm (`rosbf-jenkins`, `rosbf-agent-amd64`, `rosbf-repo`, `rosbf-registry`, `rosbf-tools`; zero host port bindings)
- **Persisted Telemetry**: `3` S1 waves, `2058` builds, `3` S3 chaos runs, `2` storage snapshots

## Executive Summary

Iteration 2 benchmarks three progressive container execution architectures (**`D1` `buildkit-apt-cache`**, **`D2` `ephemeral-run`**, and **`D3` `ament-base`**) over the fixed 13-package ROS 2 `lyrical` (`Ubuntu 26.04 resolute` `amd64`) Tier 1A `release` slice against Iteration 1's winning **`B10`** (`shared-generator-and-base`, `1816.3s`) and Freestyle **`B1`** (`2709.9s`) baselines:

1. **`D3` (`ament-base`) Empirical Winner (`1346.5s` / `22m 27s`)**: Combining zero-`docker build` ephemeral `docker run --rm` execution with a single post-Wave-2 (`ament_cmake`) `ament-base-lyrical-amd64:resolute` image refresh reduced end-to-end 13-package wave makespan to **`1346.5s`**—**`+25.9%` faster than `B10` (`1816.3s`)**, **`+17.0%` faster than `D2` (`1622.9s`)**, and **`+50.3%` (>2x) faster than Freestyle `B1` (`2709.9s`)** with `13/13` (`100%`) build success.
2. **Three-Layer APT Cache & DinD Hygiene Fix (`0` Leaked Anonymous Volumes)**: Stripping `VOLUME ["/var/cache/apt/archives"]` from base and release Dockerfiles, replacing `/etc/apt/apt.conf.d/docker-clean` with `keep-cache`, and adding `apt.py update-install` (`clean=False`) in `ros_buildfarm/wrapper/apt.py` eliminated anonymous DinD volume leaks (`0` post-wave volumes across `D1`, `D2`, and `D3`, vs. `6` in `B1`).
3. **Rapid `ament-base` Break-Even (`3` Packages) & Closure Scaling**: `D3`'s one-time `55.1s` `ament-base` refresh slashed Wave 3–8 (`rcutils`..`rclcpp`) per-package dependency installation by **`-70.0%` (`37.2s -> 11.2s`, saving `26.1s/pkg`)**, breaking even after just **`3` downstream packages** and projecting **`~2,800s` (`~47 min`)** and **`~4,200s` (`~70 min`)** setup savings across the `116`-package Tier 1A and `170`-package `ros_core` closures.
4. **Real-World `Queue.xml` `SIGKILL` Race Discovery & Two-Layer Fix (`100.0%` S3 Survival)**: Live `kill -9` testing on `D3` exposed two un-flushed Jenkins `Queue.xml` race windows when wave concurrency (`3`) exceeded agent executors (`2`). Hardening `ros-buildfarm-pipelines` with a two-layer queue-loss guard (`!enteredNode` `node()` retry plus `quietPeriod: 0` and bounded `20m` trigger retry) shrank trigger-to-start latency from `~5,200ms` to `23–34ms` and achieved **`3/3 (100.0%)` in-flight survival**, **`13/13 (100.0%)` cascade completion (`31.2s` recovery)**, and **`13/13` APT `testing` verification**.
5. **Near-Zero Ephemeral Disk Churn (`+128.0 MiB` vs. `+60.2 GiB` in Iteration 1)**: Because `D2` and `D3` build zero per-package `binarydeb_*` leaf images (`0` ephemeral tags) and leak `0` anonymous volumes, `farm-storage prune --mode warm-preserve` across 6 full waves reclaimed only **`+128.0 MiB`** of residual container metadata (vs. **`+61,664.2 MiB`** in Iteration 1) with `reprepro` integrity **`PASS`**.

---

## 1. Controlled Baseline (`B10`) & Scenario S1 Comparison

| Configuration | Docker Mode | Succeeded | Wave Makespan (s) | vs B10 (%) | vs B1 (%) | Task Gen (s) | Docker Build #2 (s) | Install Deps (s) | Compile (s) | Ament Refresh (s) | Anon Vols | Ephemeral Tags |
| :--- | :--- | :---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| freestyle (B1) | baseline | 14/14 | 2709.9 | -49.2% | +0.0% | 10.4 | 73.5 | 0.0 | 52.7 | 0.0 | 6 | 0 |
| option-a-wave-orchestrator-baseline (B5) | baseline | 13/13 | 2874.2 | -58.2% | -6.1% | 11.0 | 149.3 | 0.0 | 57.1 | 0.0 | 0 | 0 |
| option-a-wave-orchestrator-shared-generator (B9) | shared-generator | 13/13 | 2460.4 | -35.5% | +9.2% | 23.3 | 83.4 | 0.0 | 58.7 | 0.0 | 0 | 0 |
| option-a-wave-orchestrator-shared-generator-and-base (B10) | shared-generator-and-base | 13/13 | 1816.3 | +0.0% | +33.0% | 28.1 | 49.2 | 0.0 | 49.9 | 0.0 | 0 | 0 |
| option-a-wave-orchestrator-buildkit-apt-cache | buildkit-apt-cache | 13/13 | 1925.4 | -6.0% | +29.0% | 11.8 | 38.7 | 0.0 | 50.9 | 0.0 | 0 | 0 |
| option-a-wave-orchestrator-ephemeral-run | ephemeral-run | 13/13 | 1622.9 | +10.6% | +40.1% | 28.9 | 0.0 | 32.7 | 50.1 | 0.0 | 0 | 0 |
| option-a-wave-orchestrator-ament-base | ament-base | 13/13 | 1346.5 | +25.9% | +50.3% | 11.7 | 0.0 | 13.4 | 49.4 | 55.1 | 0 | 0 |

- **Empirical Winner**: `option-a-wave-orchestrator-ament-base` (`ament-base`, `13/13` succeeded, `1346.5s`; `+25.9%` vs `B10`, `+50.3%` vs `B1`).
- **Frozen Baselines**: `B1`, `B5`, `B9`, `B10` carried over from Iteration 1.

### Architectural Analysis of Scenario S1

1. **Three-Layer APT Cache & DinD Hygiene Fix**:
   - Upstream `ubuntu:resolute` and `ros_buildfarm` templates prevented `.deb` archive reuse across three layers: (a) `VOLUME ["/var/cache/apt/archives"]` in base/task Dockerfiles forced Docker to allocate throwaway anonymous volumes and shadowed BuildKit mounts, (b) `/etc/apt/apt.conf.d/docker-clean` deleted downloaded `.deb`s via `DPkg::Post-Invoke`, and (c) `ros_buildfarm/wrapper/apt.py` unconditionally invoked `apt-get clean` via `update-install-clean` (while harboring a silent `assert "Command '%s' not implemented"` bug at `apt.py:44` that evaluated truthy instead of raising).
   - Iteration 2 strips `VOLUME ["/var/cache/apt/archives"]` across base, `sourcedeb`, and `binarydeb` templates, replaces `docker-clean` with `Binary::apt::APT::Keep-Downloaded-Packages "true";` (`keep-cache`), fixes `apt.py` to raise `ValueError` on unknown commands, and adds `apt.py update-install` (`clean=False`) for persistent BuildKit and host-mounted APT caches.
2. **Progression Across `D1`, `D2`, and `D3`**:
   - **`D1` (`buildkit-apt-cache`, `1925.4s`, `-6.0%` vs. `B10`, `+29.0%` vs. `B1`)**: Mounting `RUN --mount=type=cache,target=/var/cache/apt/archives,sharing=locked` cut per-package `Docker Build #2` by **`-21.4%` (`49.2s -> 38.7s`)** and `Task Gen` from `28.1s -> 11.8s`. Total wave makespan (`1925.4s`) included a one-time cold rebuild of `task-generator` and `binarydeb-base` inside `Lrel_prepare-base-images` to strip inherited `VOLUME` metadata from Iteration 1's cached base images; BuildKit still paid `overlay2` layer-commit and image-export overhead on every leaf package.
   - **`D2` (`ephemeral-run`, `1622.9s`, `+10.6%` vs. `B10`, `+40.1%` vs. `B1`)**: Bypassing `docker build` entirely via `docker run --rm` against `binarydeb-base-lyrical-amd64:resolute` (with `flock`-serialized `~/.cache/ros-buildfarm-apt/resolute-amd64/archives:/var/cache/apt/archives` bind mounts) eliminated `Docker Build #2` (`0.0s`) and ephemeral `binarydeb_*` tags (`0`), replacing image layer export with a `32.7s` mean runtime `Install Deps` phase and saving `193.4s` over `B10`.
   - **`D3` (`ament-base`, `1346.5s`, `+25.9%` vs. `B10`, `+50.3%` vs. `B1`)**: Triggering `Lrel_prepare-base-images` (`ament_only=true`, `55.1s`) once after BinaryDeb Wave 2 (`ament_cmake`) pre-layers `ros-lyrical-ament-*` and core CMake/Python toolchain dependencies into `ament-base-lyrical-amd64:resolute`. Wave 3–8 containers boot directly into `ament-base`, cutting overall mean `Install Deps` by **`-59.0%` (`32.7s -> 13.4s`)** and `Task Gen` from `28.9s -> 11.7s`.

---

## 2. Wave 0–2 (`ament_*`) vs. Wave 3–8 (`rcutils` -> `rclcpp`) Phase Breakdown

| Configuration | Docker Mode | Tier Slice | Pkgs | Task Gen (s) | Docker Build #2 (s) | Install Deps (s) | Compile (s) | Mean Build (s) |
| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| option-a-wave-orchestrator-buildkit-apt-cache | buildkit-apt-cache | Wave 0-2 (ament_*) | 3 | 11.7 | 19.0 | 0.0 | 7.2 | 52.6 |
| option-a-wave-orchestrator-buildkit-apt-cache | buildkit-apt-cache | Wave 3-8 (rcutils..rclcpp) | 10 | 11.9 | 44.6 | 0.0 | 64.0 | 139.6 |
| option-a-wave-orchestrator-ephemeral-run | ephemeral-run | Wave 0-2 (ament_*) | 3 | 11.3 | 0.0 | 17.4 | 7.0 | 52.5 |
| option-a-wave-orchestrator-ephemeral-run | ephemeral-run | Wave 3-8 (rcutils..rclcpp) | 10 | 34.2 | 0.0 | 37.2 | 63.0 | 155.1 |
| option-a-wave-orchestrator-ament-base | ament-base | Wave 0-2 (ament_*) | 3 | 11.3 | 0.0 | 20.9 | 8.6 | 54.4 |
| option-a-wave-orchestrator-ament-base | ament-base | Wave 3-8 (rcutils..rclcpp) | 10 | 11.8 | 0.0 | 11.2 | 61.7 | 102.6 |

- **`ament-base` (`D3`) Break-Even**: Refresh `55.1s`; Wave 3-8 setup `37.2s -> 11.2s` vs. `ephemeral-run` (`+26.1s/pkg` saved; break-even at `3` packages vs. `10` in Tier 1A).

### Break-Even, Parallel `flock` Contention & Closure Scaling

| Package | `D3` Package Version | `D1` Binarydeb (s) | `D2` Binarydeb (s) | `D3` Binarydeb (s) | `D3` vs `D2` (%) |
| :--- | :--- | ---: | ---: | ---: | ---: |
| `ament_package` | 0.18.3-3resolute.20261120.164036 | 45.9 | 45.9 | 40.9 | +10.8% |
| `ament_cmake_core` | 2.8.9-1resolute.20261120.164124 | 55.9 | 55.9 | 50.8 | +9.0% |
| `ament_cmake` | 2.8.9-1resolute.20261120.164225 | 55.9 | 55.9 | 71.4 | -27.7% |
| `rcutils` | 7.1.4-1resolute.20261120.164451 | 115.9 | 110.8 | 50.9 | +54.0% |
| `rmw_implementation_cmake` | 7.10.3-1resolute.20261120.164452 | 57.0 | 56.1 | 41.0 | +26.9% |
| `rosidl_typesupport_interface` | 5.2.2-1resolute.20261120.164522 | 56.1 | 80.9 | 65.8 | +18.6% |
| `rcpputils` | 2.14.5-1resolute.20261120.164606 | 125.9 | 90.9 | 55.9 | +38.6% |
| `rmw` | 7.10.3-1resolute.20261120.164606 | 101.4 | 66.0 | 46.2 | +30.0% |
| `rcl_logging_interface` | 3.4.1-3resolute.20261120.164711 | 65.9 | 155.9 | 41.7 | +73.2% |
| `rcl_yaml_param_parser` | 10.4.5-1resolute.20261120.164711 | 95.8 | 186.7 | 40.9 | +78.1% |
| `rcl_logging_spdlog` | 3.4.1-3resolute.20261120.164800 | 75.9 | 96.1 | 45.8 | +52.3% |
| `rcl` | 10.4.5-1resolute.20261120.164855 | 115.9 | 115.9 | 86.0 | +25.9% |
| `rclcpp` | 32.0.4-1resolute.20261120.165031 | 586.3 | 591.2 | 551.9 | +6.6% |

- **Tier 1A Net Gain & Parallel `flock` Relief**: Wave 0–2 (`ament_package`, `ament_cmake_core`, `ament_cmake`) runs on `binarydeb-base` (`54.4s` vs. `52.5s` mean build). After the `55.1s` `ament-base` refresh barrier, Wave 3–8 (`10` C/C++ packages) drops from `37.2s` (`D2`) to `11.2s` (`D3`) in `Install Deps` (`-70.0%`, saving `26.1s/pkg`) and from `155.1s` to `102.6s` (`-33.8%`) in mean binarydeb duration—breaking even after **`3` downstream packages** (`55.1s / 26.1s = 2.11`) and netting **`276.4s`** end-to-end wall-clock savings over `D2`. Pre-layering `ament_*` also eliminates `flock` serialization stalls on `/var/cache/apt/archives` (`~/.cache/ros-buildfarm-apt/resolute-amd64/archives`) during parallel waves (`rcl_logging_interface` `155.9s -> 41.7s`, `rcl_yaml_param_parser` `186.7s -> 40.9s`).
- **Full Closure Projection**: Across the `116`-package Tier 1A transitive closure (`~110` post-`ament_cmake` packages) and the `170`-package `lyrical` `ros_core` closure (`~164` post-`ament_cmake` packages), `26.1s/pkg` setup savings project **`~2,800s` (`~47 min`)** and **`~4,200s` (`~70 min`)** of cumulative agent executor time saved per rebuild wave for the same fixed `55.1s` refresh cost.

---

## 3. Winning-Mode Scenario S3 (`kill -9` Mid-Wave 3) Sign-Off

| Scenario | Configuration | In-Flight Survived | Cascade Completed | Recovery Time (s) | APT Packages Verified |
| :--- | :--- | :---: | :---: | ---: | ---: |
| S3 | freestyle (Iter 1) | 0/2 (0.0%) | 13/13 (100.0%) | 41.9 | 13 |
| S3 | option-a-wave-orchestrator-baseline (Iter 1) | 3/3 (100.0%) | 13/13 (100.0%) | 49.3 | 13 |
| S3 | option-a-wave-orchestrator-ament-base (pre-queue-retry) | 2/3 (66.7%) | 6/13 (46.2%) | 30.1 | 0 |
| S3 | option-a-wave-orchestrator-ament-base (layer-1-node-retry-only) | 2/3 (66.7%) | 5/13 (38.5%) | 33.0 | 0 |
| S3 | option-a-wave-orchestrator-ament-base (post-option-a-guard) | 3/3 (100.0%) | 13/13 (100.0%) | 31.2 | 13 |

- **Iteration 2 S3 Sign-Off**: `3` live chaos run(s).

### Un-Flushed `Queue.xml` Race Discovery & Two-Layer Pipeline Fix (`Option A`)

Faster `D3` step transitions exposed two narrow Jenkins controller persistence races under ungraceful `kill -9` during `BinaryDeb Wave 3` (`3` parallel packages across `2` Swarm agent executors), where Jenkins holds `Queue` items in RAM between periodic `Queue.xml` flushes:

1. **Run 1 (`pre-queue-retry` — `2/3` `66.7%` survival, `6/13` `46.2%` cascade)**: Both active `durable-task` builds on `agent-amd64` survived `SIGKILL`, but the 3rd Wave 3 build—queued in `ExecutorStepExecution` waiting for a free `buildagent` slot (`Wave 3 width 3 > executors 2`)—lost its un-flushed `Queue.xml` entry on restart and aborted the wave after Wave 3.
2. **Run 2 (`layer-1-node-retry-only` — `2/3` initial survival + `rcutils #18` auto-recovered)**: Wrapping `node(nodeLabel)` with a pre-entry (`!enteredNode`) retry in `rosReleaseBinaryDeb` and `rosReleaseSourceDeb` successfully re-requested the lost executor slot and recovered `rcutils #18`, but exposed **Window 2**: Jenkins's default `quietPeriod=5s` held newly triggered `BuildTriggerStepExecution` (`build(job: ...)`) items in the un-flushed `Queue` across `SIGKILL` (run manually stopped at `5/13` `38.5%` to apply Layer 2).
3. **Run 3 (`post-option-a-guard` — `3/3` `100.0%` survival, `13/13` `100.0%` cascade, `31.2s` recovery)**: Combining Layer 1 (`!enteredNode` `node()` retry) with Layer 2 (`quietPeriod: 0` across all `build(...)` calls plus a bounded `20m` timeout and single `ABORTED` retry in `rosReleaseWaveOrchestrator`) collapsed trigger-to-start queue residency from **`~5,200ms` to `23–34ms`**, delivering **`3/3 (100.0%)` Wave 3 survival**, **`13/13 (100.0%)` cascade completion**, and **`13/13` APT packages verified in `testing`**.

---

## 4. Scenario S4 — Storage Reclamation & Subsystem Integrity

| Snapshot | Jenkins Free (GiB) | Agent Free (GiB) | Repo Free (GiB) | Anon Volumes | `reprepro` Integrity |
| :--- | ---: | ---: | ---: | ---: | :---: |
| s4-pre-prune | 771.21 | 771.21 | 771.21 | 0 | PASS |
| s4-post-prune | 771.34 | 771.34 | 771.34 | 0 | PASS |

- **S4 Reclamation Delta (`s4-pre-prune` -> `s4-post-prune`)**: Jenkins `+128.0` MiB, Agent `+128.0` MiB, Repo `+128.0` MiB; anonymous DinD volumes `0 -> 0`; `reprepro` integrity `PASS`.
- **Pre-Prune Wave DinD Hygiene**: `buildkit-apt-cache` (vols=`0`, tags=`0`), `ephemeral-run` (vols=`0`, tags=`0`), `ament-base` (vols=`0`, tags=`0`).

### Ephemeral Container Hygiene vs. Iteration 1

Across 6 multi-package Iteration 2 runs (`D1` S1, `D2` S1, `D3` S1, and 3 `D3` S3 chaos runs), DinD storage accumulated only **`+128.0 MiB`** of reclaimable metadata—down **99.8%** from **`+61,664.2 MiB` (`+60.2 GiB`)** in Iteration 1—while anonymous DinD volumes remained **`0 -> 0`** throughout. Eliminating per-package `docker build` image commits in `D2`/`D3` and stripping `VOLUME ["/var/cache/apt/archives"]` prevents steady-state disk exhaustion on long-lived build agents while preserving shared registry images (`task-generator`, `binarydeb-base`, `ament-base`), host APT `.deb` caches, and `reprepro` `building`/`testing` pools (`PASS`).

---

## 5. Carry-Forward Recommendations for Iteration 3 (`docs/backlog.md`)

1. **Standardize on `D3` (`ament-base`) + Two-Layer `Option A` Guard**: Carry forward `option-a-wave-orchestrator-ament-base` (`1346.5s`, `+25.9%` vs. `B10`, `+50.3%` vs. `B1`, `100%` `SIGKILL` survival) as the default release Pipeline container mode for `BL-01` (Option B comparison) and `BL-02` (dynamic `ros_core` scaling).
2. **Include `ament-base` in External Registry Benchmarking (`BL-03`)**: Evaluate publishing and pulling `ament-base-lyrical-amd64:resolute` alongside `task-generator` and `binarydeb-base` on `GHCR` vs. `AWS ECR`.
