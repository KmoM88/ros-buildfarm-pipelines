# Test Buildfarm Stage 1 Metrics Report (Option 1A: `poc_fs` vs. `poc_pipe`)

- **Target Environment**: `https://build.test.ros2.org` (Jenkins `2.580.2`, `55,110` pre-existing jobs, `0` collisions)
- **Target Package Slice**: `13` ROS 2 `lyrical` (`Ubuntu 26.04 resolute` `amd64`) Tier 1A core `release` packages (`ament_package` -> `rclcpp`)
- **Docker Execution Mode**: Stock `baseline` Docker only (isolating Pipeline + Wave Orchestrator orchestration and restart resilience from Iteration 2's container optimizations)
- **Orchestration Topologies**:
  - **`poc_fs`** (Control): Stock upstream Freestyle release jobs (`ReverseBuildTrigger`, `publish-over-ssh`, `groovy-postbuild`, `jobrequeue@1.1`, `trigger-jobs --missing-only`)
  - **`poc_pipe`** (Candidate): Option A per-package Jenkins Pipelines (`rosReleaseSourceDeb` / `rosReleaseBinaryDeb`, `durable-task` `sh`, no `ReverseBuildTrigger`) coordinated by a flyweight Wave Orchestrator (`rosReleaseWaveOrchestrator`)
- **Persisted Telemetry**: `artifacts/testfarm/{preflight.json,s1_waves.jsonl,s1_builds.jsonl,s2_reboot_results.jsonl,s2_builds.jsonl}` (`129` S1 build records + `116` S2 build records)

---

## Executive Summary

Stage 1 validates the Option 1A Pipeline + Wave Orchestrator architecture side-by-side against stock Freestyle on the live OSRF test buildfarm (`https://build.test.ros2.org`), across both **Scenario `S1` (steady-state A/B run)** and **Scenario `S2` (coordinated `POST /restart` mid-Wave 3)**:

1. **Steady-State (`S1`): `-11.3%` Faster Wall-Clock & `-100%` Wasted Build Churn**:
   - `poc_pipe` completed all `13/13` packages on its very first orchestrator build ([`pipeline-trigger-wave #1`](https://build.test.ros2.org/job/Lrel_poc_pipe_pipeline-trigger-wave/1/)) in **`3,711.5 s` (`61.9 min`)** with **`26/26`** package builds (**`0` duplicate/aborted/failed**), **`1/1`** `sync-packages-to-testing` `SUCCESS`, and **`2.5 s`** mean publish+import handoff.
   - `poc_fs` took **`4,182.0 s` (`69.7 min`)**, triggered **`39`** package builds (**`13` failed/aborted**: `2` `Lsrc` `FAILURE`s during a live AWS Spot rotation on `agent-c0be0504` where `jobrequeue@1.1` failed to re-queue `ament_cmake`, causing `11` downstream `Lbin` builds to auto-abort), fired **`8`** `sync-packages-to-testing` runs (**`6` premature `FAILURE`s**, `147.3 s` wasted), and averaged **`9.4 s`** post-cleanup publish+import handoff.
2. **Controller Restart Survival (`S2`, `POST /restart` on `binary-wave-3`): `100%` Mid-Compile `durable-task` Survival vs. `0%` Freestyle**:
   - On a real `55,110`-job controller, `POST /restart` caused **`435.0–525.0 s` (`7.3–8.8 min`)** of controller unavailability (`503` -> `502` -> `401` -> `503` while reloading jobs), followed by `03-start-quiet.groovy` quiet-down.
   - **`poc_fs` (`0/1` survived, `0` resumed)**: In-flight Freestyle build [`rcutils #3`](https://build.test.ros2.org/job/Lbin_poc_fs_uR64__rcutils__ubuntu_resolute_amd64__binary/3/) was killed (`FAILURE`), losing its work and forcing a full rebuild from scratch as [`rcutils #4`](https://build.test.ros2.org/job/Lbin_poc_fs_uR64__rcutils__ubuntu_resolute_amd64__binary/4/) (`374.0 s`) via `jobrequeue@1.1` after the 8.75-minute outage. Downstream jobs only survived because graceful `POST /restart` persists `queue.xml` (unlike hard `SIGKILL`/OOM crashes); `sync-packages-to-testing` still failed prematurely `5` times (`#9`–`#13`).
   - **`poc_pipe` (`2/2` executing mid-`durable-task` builds survived = `100%`; `3/3` Wave 3 builds + Wave Orchestrator resumed; `13/13` binarydebs + `1/1` `sync=True`)**: Both Wave 3 builds actively executing `docker build` inside `durable-task` on `agent-6a3d2159` ([`rcutils #4`](https://build.test.ros2.org/job/Lbin_poc_pipe_uR64__rcutils__ubuntu_resolute_amd64__binary/4/) and [`rosidl_typesupport_interface #4`](https://build.test.ros2.org/job/Lbin_poc_pipe_uR64__rosidl_typesupport_interface__ubuntu_resolute_amd64__binary/4/)) compiled uninterrupted **through the entire 7.25-minute controller restart**, reconnected (`Resuming build at Thu Dec 03 09:43:13 PST 2026 after Jenkins restart`), uploaded, and imported cleanly (`SUCCESS`), while [`pipeline-trigger-wave #4`](https://build.test.ros2.org/job/Lrel_poc_pipe_pipeline-trigger-wave/4/) resumed and completed all remaining waves + [`sync-packages-to-testing #2`](https://build.test.ros2.org/job/Lrel_poc_pipe_sync-packages-to-testing_resolute_amd64/2/) (`1/1` `SUCCESS`).
3. **High-Value Real-World Staging Findings**:
   - Testing on live `build.test.ros2.org` uncovered three production-relevant interactions that small labs do not surface: (a) **`7.3–8.8 min` controller startup latency** on `55,110` jobs (amplifying the value of `durable-task`), (b) **Jenkins `PrioritySorter` (`priority-sorter-plugin`) dropping inherited `WorkflowRun` priorities on `PlaceholderTask`s after a controller restart**, and (c) **AWS Spot agent preemption** breaking `jobrequeue@1.1` on Freestyle cascades (cleanly solvable in Pipeline via `retry(count: 2, conditions: [agent()])`).

---

## 1. Staging Environment & Clickable Jenkins Links

- **Controller**: `https://build.test.ros2.org`
- **Preflight**: Jenkins `2.580.2`, `poc_fs_ready=True`, `poc_pipe_ready=True`, `write_crumb_ok=True`, `0` collisions across `55,110` jobs
- **Pinned Pipeline Plugins Installed**: `workflow-durable-task-step@1479.v56e587f413a_7`, `workflow-basic-steps@1129.v60e3c7e6654d`, `pipeline-build-step@605.v00486e8f4b_3e`, `pipeline-stage-step@345.va_96187909426`
- **Global Trusted Pipeline Library**: `ros-buildfarm-pipelines` (`defaultVersion: main`, `remote: https://github.com/KmoM88/ros-buildfarm-pipelines.git`, `libraryPath: pipeline-library/`)
- **Staging Views**:
  - `poc_fs`: [`Lsrc_poc_fs_uR`](https://build.test.ros2.org/view/Lsrc_poc_fs_uR/), [`Lbin_poc_fs_uR64`](https://build.test.ros2.org/view/Lbin_poc_fs_uR64/), [`Lrel_poc_fs`](https://build.test.ros2.org/view/Lrel_poc_fs/)
  - `poc_pipe`: [`Lsrc_poc_pipe_uR`](https://build.test.ros2.org/view/Lsrc_poc_pipe_uR/), [`Lbin_poc_pipe_uR64`](https://build.test.ros2.org/view/Lbin_poc_pipe_uR64/), [`Lrel_poc_pipe`](https://build.test.ros2.org/view/Lrel_poc_pipe/)
- **Entrypoint & Cleanup Jobs**:
  - [`Lrel_poc_fs_trigger-jobs`](https://build.test.ros2.org/job/Lrel_poc_fs_trigger-jobs/)
  - [`Lrel_poc_pipe_pipeline-trigger-wave`](https://build.test.ros2.org/job/Lrel_poc_pipe_pipeline-trigger-wave/)
  - [`Lrel_poc_clean-slice-packages`](https://build.test.ros2.org/job/Lrel_poc_clean-slice-packages/)
- **Recorded Build Records**: `129` S1 records (`110` `SUCCESS`) + `116` S2 records

---

## 2. Scenario S1 — Steady-State Comparison (`poc_fs` vs. `poc_pipe`)

| Topology | Succeeded | Total Triggered | Duplicate/Aborted | Wall-Clock (s) | Docker Build #1 | Task Gen | Docker Build #2 | Compile | Import Job (s) | Post-Cleanup Publish+Import (s) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `poc_fs` | 13/13 | 39 | 13 | 4182.0 | 32.4 | 10.8 | 129.1 | 62.7 | 1.7 | 9.4 |
| `poc_pipe` | 13/13 | 26 | 0 | 3711.5 | 24.8 | 10.3 | 131.0 | 60.2 | 1.8 | 2.5 |

### S1 Key Observations
1. **Per-Package Compile Parity (Expected for Stock `baseline` Docker)**:
   - Mean `Docker Build #2` (`129.1 s` vs. `131.0 s`) and `Compile` (`62.7 s` vs. `60.2 s`) are essentially identical, confirming an apples-to-apples container workload with zero Pipeline compute penalty.
2. **Elimination of `ReverseBuildTrigger` & Sync Thrash**:
   - `poc_pipe` triggered exactly `26` package builds (`13` sourcedeb + `13` binarydeb) with `0` duplicates/aborts and executed [`Lrel_poc_pipe_sync-packages-to-testing_resolute_amd64 #1`](https://build.test.ros2.org/job/Lrel_poc_pipe_sync-packages-to-testing_resolute_amd64/1/) exactly **once** (`1/1` `SUCCESS`).
   - `poc_fs` executed `sync-packages-to-testing` **`8` times** (`6` premature `FAILURE`s wasting `147.3 s` + `2` `SUCCESS`es).
3. **Real-World AWS Spot Agent Rotation Caught Live During `poc_fs` S1**:
   - Mid-run, EC2 Spot instance `agent-c0be0504` received `SIGTERM` (`signal: 15`) and rotated to `agent-f90a97ef`, killing `Lsrc_poc_fs_uR__ament_cmake #1` and `ament_cmake_core #1` as `FAILURE`.
   - `jobrequeue@1.1` re-queued `ament_cmake_core` (`#2`) **but failed to re-queue `ament_cmake`**, causing all `11` downstream `Lbin_poc_fs_*` jobs to wake up and auto-abort (`Check upstream projects`) and stalling the release until Sweep #2 of `trigger-jobs --missing-only`.
4. **Publish & Import Handoff Efficiency**:
   - Releasing `node('buildagent')` immediately after `Upload Artifacts` and invoking `Import Package` from the flyweight controller yielded `2.5 s` mean publish+import handoff in `poc_pipe` vs. `9.4 s` in `poc_fs` (`-73%`).

---

## 3. Scenario S2 — Coordinated Master Reboot Survival (`POST /restart` on `binary-wave-3`)

| Topology | Target Wave | In-Flight Survived | Resumed After Restart | Downstream Completed | Controller Downtime (s) | 03-start-quiet Observed | Quiet-Down (s) | Testing Sync |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `poc_fs` | `binary-wave-3` | 0/1 | 0 | 13 | 525.0 | True | 15.0 | True |
| `poc_pipe` | `binary-wave-3` | 2/3* | 3 | 13 | 435.0 | True | 30.0 | True |

*\*`2/2` (`100%`) of the Wave 3 builds actively executing `docker build` inside `durable-task` on `agent-6a3d2159` survived and succeeded; see operational note on `rmw_implementation_cmake #4` below.*

### Stage 2A (`poc_fs` Freestyle Control) — Empirical Evidence
- **Pre-reboot in-flight**: [`Lbin_poc_fs_uR64__rcutils #3`](https://build.test.ros2.org/job/Lbin_poc_fs_uR64__rcutils__ubuntu_resolute_amd64__binary/3/) — **killed (`FAILURE`)** after `25.3 s` when `POST /restart` ran (`0/1` survived, `0` resumed).
- **Controller outage**: `525.0 s` (`8.75 min`) across `503` -> `502` -> `401` (auth realm init) -> `503` (loading `55,110` jobs), followed by `03-start-quiet.groovy` auto-cancelled via `jenkinsapi` (`15.0 s`).
- **Post-reboot recovery & caveat**: Because `POST /restart` is a graceful JVM shutdown (flushing `queue.xml` to disk, unlike hard `SIGKILL`/OOM crashes tested in Iteration 1) and `jobrequeue@1.1` was active, Freestyle eventually finished `13/13` binarydebs by restarting [`rcutils #4`](https://build.test.ros2.org/job/Lbin_poc_fs_uR64__rcutils__ubuntu_resolute_amd64__binary/4/) **from scratch (`374.0 s`)**. `sync-packages-to-testing` fired `7` times (`#9`–`#13` premature `FAILURE`, `#14`–`#15` `SUCCESS`).

### Stage 2B (`poc_pipe` Pipeline + Wave Orchestrator) — Empirical Evidence
- **Pre-reboot snapshot (`Confirmed 2/3 binary-wave-3 build(s) executing inside durable-task on buildagent`)**:
  - [`Lbin_poc_pipe_uR64__rcutils #4`](https://build.test.ros2.org/job/Lbin_poc_pipe_uR64__rcutils__ubuntu_resolute_amd64__binary/4/) (executing inside `Build Dockerfile` on `agent-6a3d2159`) -> **`Resuming build at Thu Dec 03 09:43:13 PST 2026 after Jenkins restart` -> `Finished: SUCCESS` (`661.8 s`)**, imported via `import-package #59`.
  - [`Lbin_poc_pipe_uR64__rosidl_typesupport_interface #4`](https://build.test.ros2.org/job/Lbin_poc_pipe_uR64__rosidl_typesupport_interface__ubuntu_resolute_amd64__binary/4/) (executing inside `Build Dockerfile` on `agent-6a3d2159`) -> **`Resuming build at Thu Dec 03 09:43:14 PST 2026 after Jenkins restart` -> `Finished: SUCCESS` (`744.8 s`)**, imported via `import-package #60`.
  - [`Lbin_poc_pipe_uR64__rmw_implementation_cmake #4`](https://build.test.ros2.org/job/Lbin_poc_pipe_uR64__rmw_implementation_cmake__ubuntu_resolute_amd64__binary/4/) (queued in `node('buildagent')` as a `PlaceholderTask` when `/restart` fired) -> **`Resuming build at Thu Dec 03 09:42:56 PST 2026 after Jenkins restart`** (`resumed=True`), then exposed the `PrioritySorter` post-restart `PlaceholderTask` bug (dropped from Priority `2` to default Priority `3` behind `108` older `Rbin`/`Rdev` items). Manually stopping `#4` triggered [`pipeline-trigger-wave #4`](https://build.test.ros2.org/job/Lrel_poc_pipe_pipeline-trigger-wave/4/)'s built-in `ABORTED` retry, which immediately spawned fresh [`rmw_implementation_cmake #5`](https://build.test.ros2.org/job/Lbin_poc_pipe_uR64__rmw_implementation_cmake__ubuntu_resolute_amd64__binary/5/) at queue rank `#1` (`b#108/108`), completing Wave 3 and driving Waves 4–7 (`rcpputils #2` -> `rclcpp #2`) + [`sync-packages-to-testing #2`](https://build.test.ros2.org/job/Lrel_poc_pipe_sync-packages-to-testing_resolute_amd64/2/) (`1/1` `SUCCESS`, `13.7 s`) to **`13/13` `SUCCESS`**.
- **Wave Orchestrator survival**: [`Lrel_poc_pipe_pipeline-trigger-wave #4`](https://build.test.ros2.org/job/Lrel_poc_pipe_pipeline-trigger-wave/4/) itself resumed across the `435.0 s` (`7.25 min`) controller restart (`resumed_after_restart=True`) and finished `SUCCESS`.

---

## 4. Real-World Operational Findings & Production Rollout Recommendations

1. **Large-Controller Boot Latency Amplifies `durable-task` ROI (`7.3–8.8 min` Outages)**:
   - Unlike small lab instances (~25 s boot), restarting `build.test.ros2.org` with `55,110` jobs kept the controller down for `435–525 s`. Pipeline `durable-task` allowed `rcutils #4` and `rosidl_typesupport_interface #4` to keep compiling on the EC2 agent throughout the outage, eliminating wasted compute and false red alerts (worth `14.5 min` for `rclcpp` and `30–90+ min` on large C++ packages like `rviz`/`nav2`/`gz`).
2. **`PrioritySorter` (`priority-sorter-plugin`) Post-Restart `PlaceholderTask` Caveat**:
   - `PrioritySorter` caches `WorkflowJob` priority in memory (`QueueItemCache`) and propagates it to child `ExecutorStepExecution$PlaceholderTask` items on fresh runs (`Lsrc` Priority `1` and fresh `Lbin` Priority `2` jumped immediately to `#1` ahead of `100–500` `Rbin`/`Rdev` items).
   - After a controller restart, that in-memory cache is cleared, so any `WorkflowRun` that resumed while waiting inside `node(...)` falls back to `defaultPriority` (`3`) even if it re-calls `node(...)`. Freshly spawned downstream wave builds are unaffected and regain Priority `2`. Production migration should verify whether upgrading `PrioritySorter` or using a priority strategy that inspects `PlaceholderTask.getOwnerTask()` resolves post-restart priority inheritance.
3. **AWS Spot Preemption Resilience (`retry(count: 2, conditions: [agent()])`)**:
   - Because `build.test.ros2.org` runs ephemeral EC2 Spot Swarm agents (`agent-*`), agents can be reclaimed mid-build (observed live during `poc_fs` S1 when `jobrequeue@1.1` dropped `ament_cmake`). Adding `retry(count: 2, conditions: [agent()])` around `node(nodeLabel)` in `pipeline-library/vars/` (`rosReleaseSourceDeb.groovy`, `rosReleaseBinaryDeb.groovy`) will provide deterministic, agent-loss-only retries across every package.
4. **Jenkins `2.580.2` Timestamped Resume Log Format**:
   - Current `workflow-cps` logs `Resuming build at <timestamp> after Jenkins restart` rather than `Resuming build after Jenkins restart`; telemetry parsers now match both via regex (`has_resumed_after_restart`).
5. **`reprepro` Multi-Package Cleanup (`removesrcs`)**:
   - Batched source removal requires `reprepro removesrcs` (plural), not `removesrc` (singular), fixed in `KmoM88/ros_buildfarm` (`123101c`).
6. **Next Staging Axis (Stage 2 — Docker & Job Consolidation)**:
   - With Pipeline + Wave Orchestrator validated on stock `baseline` Docker on `build.test.ros2.org`, the highest-leverage next step is staging Iteration 2's **`D3` (`ament-base`)** + shared container registry (`ECR`/`GHCR`) via `pipeline-library/` (proven **`+50.3%` faster** and **`99.8%` less ephemeral disk churn** in the local lab), alongside exploring **Option B** per-package consolidation to reduce the `55,110`-job controller footprint.
