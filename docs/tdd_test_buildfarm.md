# Technical Design Document: Staging Validation of ROS 2 Buildfarm Pipelines on `build.test.ros2.org` (Option 1A)

| Metadata | Value |
| :--- | :--- |
| **Document Status** | Draft v1.0 — Staging Validation Plan (`Option 1A`, Stock Docker) |
| **Repository (Source of Truth)** | `KmoM88/ros-buildfarm-pipelines` (`docs/tdd_test_buildfarm.md`) |
| **Prior Local PoC Reference** | [`docs/tdd.md`](tdd.md), [`docs/reports/iteration1_metrics_report.md`](reports/iteration1_metrics_report.md), [`docs/reports/iteration2_container_metrics_report.md`](reports/iteration2_container_metrics_report.md) |
| **Target Environment** | OSRF Staging Buildfarm (`https://build.test.ros2.org` & `http://repo.test.ros2.org`) |
| **Target Distro & Slice** | ROS 2 `lyrical` (`Ubuntu 26.04 resolute`, `amd64`) — 13-package Tier 1A core spine (`ament_package` → `rclcpp`) |
| **Architectures Compared** | **`poc_fs`** (Current Stock Freestyle) vs. **`poc_pipe`** (Option A Per-Package `<flow-definition>` Pipeline + Wave Orchestrator) |
| **Container Mode** | **Stock `baseline` ONLY** (zero Docker/registry optimizations; pure job-type & orchestrator validation) |

---

## 1. Motivation: Production Buildfarm Downtime & Master Reboots

### 1.1 Public Operational Evidence on `build.ros2.org`
The production ROS 2 buildfarm (`https://build.ros2.org`) orchestrates tens of thousands of Jenkins Freestyle (`FreeStyleProject`) jobs across active ROS 2 distributions. Public infrastructure records highlight recurring planned and unplanned Jenkins controller restarts that disrupt active builds:

1. **Public Availability & Maintenance Tracking ([status.openrobotics.org](https://status.openrobotics.org/) & `/history`)**:
   - Maintained by the OSRF Infrastructure team to report scheduled maintenance windows, service degradations, and outages across **ROS 2 Build Farm (`build.ros2.org`)**, `ci.ros2.org`, and `packages.ros.org`.
2. **Scheduled Maintenance Windows & Unplanned Outages ([Open Robotics Discourse — Infrastructure](https://discourse.openrobotics.org/c/infrastructure/15) & [osrf/infrastructure](https://github.com/osrf/infrastructure/issues))**:
   - **Planned controller reboots**: Routine Jenkins core upgrades, plugin security updates, TLS/GPG key rotations, and host OS kernel updates require **2–4 hour maintenance windows** on `build.ros2.org`.
   - **Unplanned controller & agent restarts**: Real-world incidents—such as the **December 2025 OpenJDK / `jspawnhelper` unattended-upgrade outage** documented in ROS PMC minutes—break process spawning or exhaust JVM resources, forcing immediate restarts of `jenkins.service` across active release waves.
3. **Structural Failure Mode in Upstream `cookbook-ros-buildfarm`**:
   - Every plugin change (`recipes/plugins.rb`), JCasC/security update (`recipes/jenkins.rb`), or EC2 host reboot restarts `service[jenkins]`.
   - Furthermore, `attributes/jenkins.rb` sets `default['ros_buildfarm']['jenkins']['start_in_quiet_mode'] = true`, installing `/var/lib/jenkins/init.groovy.d/03-start-quiet.groovy` (`Jenkins.get().doQuietDown()`):
     - **During planned maintenance**: Buildfarmers must enter quiet-down mode and wait hours for long-running C++ `binarydeb` builds (up to 150 minutes) to drain—or abort them manually.
     - **During unplanned restarts/crashes**: Every in-flight Freestyle build is severed (`0%` survival), un-flushed in-memory queue cascades are dropped, and the controller boots into quiet-down until manual operator intervention and periodic `H/15 * * * *` `trigger-jobs` sweeps rebuild lost packages from scratch.

### 1.2 Why Staging Validation on `build.test.ros2.org` Now
In our local Docker Compose PoC (`docs/reports/iteration1_metrics_report.md`), migrating from Freestyle to **Option A Per-Package Pipelines + Topological Wave Orchestrator** improved controller restart/`SIGKILL` survival from **`0%` to `100%`** with zero controller heap penalty (`154 MiB`).

Before proposing upstream changes or introducing container/registry optimizations, we must validate **pure job-type + wave-orchestrator resilience** directly on **`https://build.test.ros2.org`** under real EC2 Swarm agents, real `publish-over-ssh` transfers to `repo.test.ros2.org`, real `03-start-quiet.groovy` reboot semantics, and a `55,000+`-job Jenkins controller.

---

## 2. Live `build.test.ros2.org` Discovery & Readiness Audit

Using our `jenkinsapi`-only helper (`./scripts/testfarm.sh inspect`), we audited `https://build.test.ros2.org` on `2026-12-02` prior to writing this design:

### 2.1 Controller, Capacity & Job Inventory

| Dimension | Live Value on `https://build.test.ros2.org` | Design Impact |
| :--- | :--- | :--- |
| **Jenkins Version** | `2.580.2` (`quietingDown = False`) | Matches our `cookbook-ros-buildfarm` JCasC target (`2.580.x`). |
| **Total Existing Jobs** | **`55,110` jobs** (`34` views) | Validates controller reconfiguration and API polling at real 55k-job scale (must always use `tree=` filters in `jenkinsapi`). |
| **Online Nodes & Executors** | `6 / 6` online (`15` total executors: **`buildagent = 4`**, `building_repository = 1`, `agent_on_jenkins = 1`) | With `buildagent = 4`: `SourceDeb Wave` (`13` jobs) puts **`4` builds in-flight + `9` builds queued**, testing **both running and queued survival** simultaneously; `BinaryDeb Wave 3` (`3` jobs) runs all 3 C/C++ builds concurrently. |
| **Active Main Distros** | `H*` (`humble`: `12,724`), `J*` (`jazzy`: `12,166`), `K*` (`kilted`: `9,723`), `R*` (`rolling`: `20,325`, incl. `Rsrc_uR` / `Rbin_uR64`) | Must **never** modify or collide with `H*`, `J*`, `K*`, `R*`, or global `I*`/`doc_*` jobs. |
| **Active Custom Test Distros** | `B*` (`8`), `C*` (`33`), `D*` (`13`), `E*` (`70`), `G*` (`11`), `S*` (`1`), `U*` (`18`) | Confirms testfarm precedent for running small isolated `ubuntu:resolute:amd64` slices targeting `http://repo.test.ros2.org/ubuntu/building`. |
| **`L*` (`lyrical`) Collisions** | **`0` jobs (`100% FREE`)** | Zero `L*` jobs exist on `build.test.ros2.org`; `L*_poc_fs_*` and `L*_poc_pipe_*` have **zero overlap** with all `55,110` jobs. |
| **Artifact Upload & APT Repo** | `publish-over-ssh` server `<configName>repo</configName>` → `/var/repos/ubuntu/building/queue/$subfolder`; APT URL `http://repo.test.ros2.org/ubuntu/building` | Pipeline jobs can reuse `publish-over-ssh` (`sshPublisher(configName: 'repo')`) directly with **zero new SSH credentials** on `build.test.ros2.org`. |

### 2.2 Installed vs. Missing Pipeline Plugins (`128` Plugins Audited)

| Plugin Short Name | Status on `build.test.ros2.org` | Role in Option A Pipeline + Wave Orchestrator |
| :--- | :--- | :--- |
| `workflow-job` | **INSTALLED** (`1571.1585.v21fce07cd04d`) | `<flow-definition>` (`WorkflowJob`) job type |
| `workflow-cps` | **INSTALLED** (`4393.v95a_64f3074e0`) | CPS Groovy Pipeline execution engine |
| `pipeline-groovy-lib` | **INSTALLED** (`806.v408277b_33d1d`) | Global Shared Pipeline Library loader (`@Library`) |
| `durable-task` | **INSTALLED** (`686.v80ff80875b_82`) | Detached background process wrapper on Swarm agents |
| `publish-over-ssh` | **INSTALLED** (`409.v73ca_23a_5b_48e`) | `sshPublisher(configName: 'repo')` artifact transfer to `repo.test.ros2.org` |
| `ssh-agent` / `credentials-binding` | **INSTALLED** (`433.v` / `728.v`) | SSH & credential bindings |
| `pipeline-utility-steps` | **INSTALLED** (`3.810.va_7672d206740`) | File/archive helper steps |
| **`workflow-durable-task-step`** | **MISSING (Required)** | Provides `node('buildagent')` executor allocation and durable `sh(...)` steps |
| **`workflow-basic-steps`** | **MISSING (Required)** | Provides `dir(...)`, `timeout(...)`, `sleep(...)`, `deleteDir()`, `error(...)`, `readFile(...)` |
| **`pipeline-build-step`** | **MISSING (Required)** | Provides `build(job: ...)` for `Lrel_poc_pipe_pipeline-trigger-wave` and `import-package` triggers |
| **`pipeline-stage-view`** | **MISSING (Optional UI)** | Renders per-wave / per-stage timing matrix on the Jenkins job page |

> [!IMPORTANT]
> **Minimal Maintainer Ask**: Most of the Pipeline foundation (`workflow-job`, `workflow-cps`, `pipeline-groovy-lib`, `durable-task`, `publish-over-ssh`) is **already installed** on `build.test.ros2.org`. Enabling `poc_pipe` requires adding **only 3 runtime plugins** (`workflow-durable-task-step`, `workflow-basic-steps`, `pipeline-build-step`) + optional `pipeline-stage-view` and 1 JCasC `unclassified.globalLibraries` block on the controller—**zero changes to `buildagent` or `building_repository` hosts**.

---

## 3. Scope, Guardrails & Explicit Non-Goals

### 3.1 In-Scope Deliverables
1. **Strict Upstream Fork + Submodule Policy & Local Lab Separation**:
   - Keep all existing local Docker Compose lab code (`docker/`, `scripts/lab.sh`, `tools/buildfarm_tools/orchestration/{bootstrap_flow,experiment_runner,storage_manager}.py`) **untouched**.
   - **Zero duplicated upstream configs or tools in the base repo**: Do **not** copy `ros_buildfarm_config` YAMLs or upstream generator scripts into base-repo directories (no `configs/testfarm/`). Every official tool or configuration repository that needs modifications (`ros_buildfarm`, `ros_buildfarm_config`, `cookbook-ros-buildfarm`, and any additional upstream tool repo if required) must live in its **`KmoM88/<repo>` fork of the official upstream repository**, mounted as a Git submodule under `submodules/<repo>`, on a **clean branch cut from upstream and named explicitly after what we are testing**: **`testfarm/lyrical-option1a-pipeline-orchestrator`**.
   - Keep only project-native orchestration and shared library code in the base repository: standalone `tools/testfarm_stage/` + `scripts/testfarm_stage.sh` (sharing only low-level `jenkinsapi` / `.env` / safety adapters from `tools/buildfarm_tools/adapters/`) and `pipeline-library/`.
2. **Option 1A Side-by-Side Job Topologies on `lyrical` (`ubuntu:resolute:amd64`, 13 Packages)**:
   - **`poc_fs` (Baseline Current Jobs)**: Stock `ros_buildfarm` Freestyle `<project>` jobs (`sourcedeb`, `binarydeb` with `ReverseBuildTrigger`, `trigger-jobs`, `import-package`, `sync-packages-to-testing`).
   - **`poc_pipe` (Proposed Pipeline + Orchestrator)**: Option A Per-Package `<flow-definition>` Pipeline jobs (`rosReleaseSourceDeb`, `rosReleaseBinaryDeb` with **zero `ReverseBuildTrigger`**) driven by **`Lrel_poc_pipe_pipeline-trigger-wave`** (`rosReleaseWaveOrchestrator`).
3. **Turnkey Maintainer Staging PR/Branch (`KmoM88/cookbook-ros-buildfarm`)**:
   - Minimal, reviewable controller-only recipe/JCasC patch installing the 3+1 missing Pipeline plugins and registering the `ros-buildfarm-pipelines` Global Shared Library.
4. **Automated `jenkinsapi`-Only Campaign Runner & Metrics Report**:
   - Pre-flight readiness/overlap gate, automated `S1` (steady-state A/B) and `S2` (coordinated master reboot) telemetry collection, safe 13-package APT cleanup between runs, optional post-campaign job teardown, and empirical report generation (`docs/reports/testfarm_stage1_metrics_report.md`).

### 3.2 Explicit Non-Goals (Deferred to Later Stages)
- **NO Docker or Registry Optimizations**: `docker_mode` is locked to **`baseline`** (stock per-job `docker build` + `docker run` on `ubuntu:resolute`, zero `Lrel_prepare-base-images`, zero BuildKit cache mounts, zero `ephemeral-run`, zero `ament-base`, zero OCI registry).
- **NO `reverse-trigger` Pipeline Mode**: Already evaluated and rejected in local Iteration 1 (`57` premature upstream self-aborts); only **`wave-orchestrator`** is tested against stock Freestyle.
- **NO Raw HTTP Clients**: `curl`, `wget`, `requests`, `urllib.request`, `httpx`, and `aiohttp` remain strictly banned (enforced by AST gate); all Jenkins interactions use **`jenkinsapi`**.
- **NO Production Mutations (`build.ros2.org`) & NO Pre-Existing Testfarm Edits**: `build.ros2.org` remains 100% read-only; on `build.test.ros2.org`, code-level prefix guards block mutating any job outside `L*_poc_*`.

---

## 4. Option 1A Architecture: Side-by-Side Namespaced `lyrical` Builds

### 4.1 Why Option 1A (`rosdistro: lyrical` + `poc_fs` / `poc_pipe` Build Names)
Using custom synthetic `rosdistro` names (like `rep159` does for 2–3 synthetic packages) would require forking `ros/rosdistro` **and** re-blooming 13 GBP release repositories (`ament_package-release` through `rclcpp-release`) because `debian/control` hardcodes `ros-lyrical-<pkg>`.

Instead, **Option 1A** keeps `rosdistro_name: lyrical` against upstream `https://raw.githubusercontent.com/ros/rosdistro/master/index-v4.yaml` (since `0` `L*` jobs exist on `build.test.ros2.org`) and defines two isolated `release_builds` entries—**`poc_fs`** and **`poc_pipe`**—so both topologies build authentic `ros-lyrical-<pkg>` packages directly from official `ros2-gbp/*-release` tags while coexisting side-by-side in separate Jenkins views.

### 4.2 Complete Job & View Naming Matrix (`0` Collisions)

In stock `ros_buildfarm`, `get_binarydeb_job_name` and `get_release_job_prefix` already embed `release_build_name`, whereas `get_sourcedeb_job_name`, `get_release_source_view_name`, `get_import_package_job_name`, and `get_sync_packages_to_testing_job_name` omit `release_build_name`. On our clean `KmoM88/ros_buildfarm` branch (`testfarm/lyrical-option1a-pipeline-orchestrator`), setting `isolate_by_build_name: true` in the release build YAML qualifies **all** generated views and jobs by `release_build_name`:

| Component | `poc_fs` (Stock Freestyle) | `poc_pipe` (Option A Pipeline + Wave Orchestrator) | Count |
| :--- | :--- | :--- | :---: |
| **Jenkins Views** | `Lsrc_poc_fs_uR`, `Lbin_poc_fs_uR64`, `Lrel_poc_fs` | `Lsrc_poc_pipe_uR`, `Lbin_poc_pipe_uR64`, `Lrel_poc_pipe` | `3` + `3` |
| **SourceDeb Jobs** | `Lsrc_poc_fs_uR__<pkg>__ubuntu_resolute__source` (`<project>`) | `Lsrc_poc_pipe_uR__<pkg>__ubuntu_resolute__source` (`<flow-definition>`) | `13` + `13` |
| **BinaryDeb Jobs** | `Lbin_poc_fs_uR64__<pkg>__ubuntu_resolute_amd64__binary` (`<project>`, `ReverseBuildTrigger`) | `Lbin_poc_pipe_uR64__<pkg>__ubuntu_resolute_amd64__binary` (`<flow-definition>`, no reverse trigger) | `13` + `13` |
| **Trigger / Orchestrator** | `Lrel_poc_fs_trigger-jobs` (`<project>`) | **`Lrel_poc_pipe_pipeline-trigger-wave`** (`<flow-definition>`, `rosReleaseWaveOrchestrator`) | `1` + `1` |
| **APT Import Job** | `Lrel_poc_fs_import-package` (`building_repository`) | `Lrel_poc_pipe_import-package` (`building_repository`) | `1` + `1` |
| **Testing Sync Job** | `Lrel_poc_fs_sync-packages-to-testing_resolute_amd64` | `Lrel_poc_pipe_sync-packages-to-testing_resolute_amd64` | `1` + `1` |
| **Slice Cleanup Utility** | `Lrel_poc_clean-slice-packages` *(shared utility job on `building_repository` removing only the 13 `ros-lyrical-*` packages from `building` & `testing` via `reprepro-updater` between Campaign A and Campaign B)* | *(shared)* | `1` |

**Total Isolated Staging Footprint**: `59` jobs (`29` `poc_fs` + `29` `poc_pipe` + `1` cleanup utility), all strictly prefixed with `Lsrc_poc_`, `Lbin_poc_`, or `Lrel_poc_`.

### 4.3 Fixed 13-Package Tier 1A Topological Wave Schedule (`Lrel_poc_pipe_pipeline-trigger-wave`)

```mermaid
flowchart TD
    SRC["SourceDeb Wave (13 parallel jobs on 4 buildagent executors)"] --> W0["Wave 0: ament_package (1)"]
    W0 --> W1["Wave 1: ament_cmake_core (1)"]
    W1 --> W2["Wave 2: ament_cmake (1)"]
    W2 --> W3["Wave 3: rcutils, rmw_implementation_cmake, rosidl_typesupport_interface (3)"]
    W3 --> W4["Wave 4: rcpputils, rmw (2)"]
    W4 --> W5["Wave 5: rcl_logging_interface, rcl_yaml_param_parser (2)"]
    W5 --> W6["Wave 6: rcl_logging_spdlog (1)"]
    W6 --> W7["Wave 7: rcl (1)"]
    W7 --> W8["Wave 8: rclcpp (1)"]
    W8 --> SYNC["Lrel_poc_pipe_sync-packages-to-testing_resolute_amd64"]
```

### 4.4 Artifact Upload Parity via `publish-over-ssh` (`sshPublisher`)
Freestyle jobs on `build.test.ros2.org` upload `.dsc` / `.deb` artifacts to `repo.test.ros2.org` using `<configName>repo</configName>` (`publish-over-ssh` plugin `409.v`, already installed on `build.test.ros2.org`) into `/var/repos/ubuntu/building/queue/$subfolder`.

To avoid requiring buildfarmers to mint or duplicate any private SSH key in Jenkins Credentials, `pipeline-library` (`rosReleaseSourceDeb.groovy` and `rosReleaseBinaryDeb.groovy`) will support `uploadMode: 'publish-over-ssh'` (`sshConfigName: 'repo'`) as the testfarm default while keeping `uploadMode: 'sshagent'` for the local Docker Compose lab:

```groovy
if ((cfg.uploadMode ?: 'sshagent') == 'publish-over-ssh') {
  sshPublisher(
    failOnError: true,
    publishers: [
      sshPublisherDesc(
        configName: (cfg.sshConfigName ?: 'repo') as String,
        transfers: [
          sshTransfer(
            sourceFiles: sourceGlob,
            removePrefix: removePrefix,
            remoteDirectory: remoteSubdir
          )
        ]
      )
    ]
  )
}
```

### 4.5 APT Repository Overlay & Bootstrap Resolution on `repo.test.ros2.org`
Just like existing `resolute` jobs on `build.test.ros2.org`, `poc_fs` and `poc_pipe` configure:
1. **Target upload repository**: `http://repo.test.ros2.org/ubuntu/building` (signed with `repo.test.ros2.org`'s public PGP key, so every newly imported Tier 1A `ros-lyrical-*` `.deb` is consumed immediately by downstream Tier 1A waves).
2. **Read-only bootstrap fallback**: `http://repo.ros2.org/ubuntu/building` (with the official Open Robotics PGP public key) listed second in `debian_repositories`, ensuring out-of-slice Python/ament bootstrap tools (`ros-lyrical-ros-workspace`, `python3-bloom`, `python3-rosdep`, `ament_lint`, etc.) resolve cleanly without building 100+ extra packages on `build.test.ros2.org`.
3. **Notifications Disabled**: `notification_emails: []` and `notifications.maintainers: false` across all staging configs so upstream package maintainers never receive testfarm emails.

---

## 5. Modular Codebase & Submodule Architecture (Separated from Local Lab)

### 5.1 Repository Layout in `KmoM88/ros-buildfarm-pipelines`

All buildfarm job generation templates and `ros_buildfarm_config` distribution YAMLs live in their respective official-repo fork submodules (`submodules/*`) rather than duplicated directories in the base repository:

```text
ros-buildfarm-pipelines/
├── docker/                         # UNTOUCHED — Local Docker Compose lab only
├── scripts/
│   ├── lab.sh                      # UNTOUCHED — Local Docker Compose lab wrapper
│   ├── testfarm.sh                 # Existing jenkinsapi inventory/overlap CLI wrapper
│   └── testfarm_stage.sh           # NEW — Wrapper for testfarm-stage CLI subcommands
├── pipeline-library/               # SHARED — Add publish-over-ssh (sshPublisher) uploadMode branch
│   └── vars/
│       ├── rosReleaseSourceDeb.groovy
│       ├── rosReleaseBinaryDeb.groovy
│       └── rosReleaseWaveOrchestrator.groovy
├── submodules/                     # KmoM88/* forks of official repos on topic-named test branches
│   ├── cookbook-ros-buildfarm/     # KmoM88/cookbook-ros-buildfarm @ testfarm/lyrical-option1a-pipeline-orchestrator
│   ├── ros_buildfarm/              # KmoM88/ros_buildfarm          @ testfarm/lyrical-option1a-pipeline-orchestrator
│   └── ros_buildfarm_config/       # KmoM88/ros_buildfarm_config   @ testfarm/lyrical-option1a-pipeline-orchestrator
└── tools/
    ├── buildfarm_tools/            # Existing local-lab package + shared jenkins_adapter / dotenv_loader
    └── testfarm_stage/             # NEW — Standalone package exclusively for build.test.ros2.org
        ├── core/
        │   ├── models.py           # CampaignConfig, StageWaveSummary, RebootSurvivalResult, ReadinessReport
        │   └── naming_policy.py    # Strict Option 1A prefix allowlist & collision validator
        ├── adapters/
        │   ├── view_manager.py     # jenkinsapi View creation/inspection for L*_poc_* views
        │   └── xml_renderer.py     # Renders poc_fs, poc_pipe & clean XMLs directly from submodules/{ros_buildfarm,ros_buildfarm_config}
        ├── orchestration/
        │   ├── preflight_flow.py   # Verifies auth, 0 collisions, queue load & 3+1 Pipeline plugin status
        │   ├── deploy_flow.py      # Deploys poc_fs / poc_pipe jobs & views via JenkinsApiAdapter
        │   ├── campaign_flow.py    # Executes S1 (A/B waves + APT clean) & S2 (coordinated reboot monitor)
        │   ├── cleanup_flow.py     # Runs Lrel_poc_clean-slice-packages & optional PoC job/view teardown
        │   └── report_flow.py      # Renders docs/reports/testfarm_stage1_metrics_report.md
        └── cli/
            └── main.py             # Entrypoint `testfarm-stage <preflight|deploy|run-s1|monitor-s2|clean-apt|teardown|report>`
```

### 5.2 Upstream Fork + Submodule Policy & Topic-Named Branches (`KmoM88/*`)

Live inspection of existing staging jobs on `https://build.test.ros2.org` (`Rrel_reconfigure-jobs`, `Crel_reconfigure-jobs`, `Erel_reconfigure-jobs`) confirms that OSRF staging experiments point directly to forks/branches of the official `ros_buildfarm` and `ros_buildfarm_config` repositories (for example, `ros-staging/ros_buildfarm_config` and feature forks).

We follow the exact same rule: **every official tool or job-configuration repository that needs modifications is forked under `KmoM88/<repo>`, tracked as a Git submodule under `submodules/<repo>`, and developed on a dedicated branch cut from clean upstream refs (zero local-Docker-lab commits) whose branch name explicitly describes what is being tested (`testfarm/lyrical-option1a-pipeline-orchestrator`)**:

1. **`submodules/ros_buildfarm` → `KmoM88/ros_buildfarm` (fork of `ros-infrastructure/ros_buildfarm`, branch `testfarm/lyrical-option1a-pipeline-orchestrator`)**:
   - Cut cleanly from official upstream `master`.
   - Adds `isolate_by_build_name` (qualifying `Lsrc_<build>_*`, `Lrel_<build>_import-package`, `Lrel_<build>_sync-*`, and `Lrel_<build>_reconfigure-jobs`), Option A `<flow-definition>` templates (`pipeline_release_job.xml.em`, `pipeline_utility_job.xml.em`) locked to `upload_mode: publish-over-ssh` and `docker_mode: baseline` (no `reverse-trigger`), and `Lrel_poc_clean-slice-packages` generator support.
2. **`submodules/ros_buildfarm_config` → `KmoM88/ros_buildfarm_config` (fork of `ros2/ros_buildfarm_config` aligned with `ros-staging/ros_buildfarm_config`, branch `testfarm/lyrical-option1a-pipeline-orchestrator`)**:
   - Cut cleanly from official upstream `ros2` (incorporating `ros-staging/ros_buildfarm_config`'s `https://build.test.ros2.org` URL and `http://repo.test.ros2.org/ubuntu/building` GPG key/repo settings).
   - Holds the canonical `index.yaml`, `lyrical/release-poc-fs.yaml`, and `lyrical/release-poc-pipe.yaml` definitions (`distributions.lyrical.release_builds: { poc_fs: ..., poc_pipe: ... }`) restricted to the 13 Tier 1A packages with all email notifications disabled—so both `tools/testfarm_stage/` and native `reconfigure-jobs` consume the exact same `KmoM88/ros_buildfarm_config` branch.
3. **`submodules/cookbook-ros-buildfarm` → `KmoM88/cookbook-ros-buildfarm` (fork of `ros-infrastructure/cookbook-ros-buildfarm`, branch `testfarm/lyrical-option1a-pipeline-orchestrator`)**:
   - Cut cleanly from official upstream `latest` (aligned with `2.580.2`).
   - Adds **only** the 4 missing plugins (`workflow-durable-task-step`, `workflow-basic-steps`, `pipeline-build-step`, `pipeline-stage-view`) in `recipes/plugins.rb` and the `ros-buildfarm-pipelines` Global Shared Library in `templates/jenkins/jenkins.yaml.erb`.
4. **Additional Upstream Tool/Job Forks Only If Modifications Are Needed**:
   - Unmodified upstream repos (`ros/rosdistro`, `ros2-gbp/*-release`, and `ros-infrastructure/reprepro-updater` if `remove_packages.py` works out of the box) are consumed directly from official upstream without unnecessary forks.
   - If any additional official tool or job repository requires a code/config change during `/develop`, fork it to `KmoM88/<repo>`, mount it under `submodules/<repo>`, and use the same `testfarm/lyrical-option1a-pipeline-orchestrator` branch naming convention.

---

## 6. Execution Phases, Coordination Checkpoints & Test Scenarios

### Phase 0 — Automated Pre-Flight & Maintainer Plugin Coordination
1. Run `testfarm-stage preflight`:
   - Confirms `jenkinsapi` authentication + CSRF crumb on `https://build.test.ros2.org`.
   - Confirms `0` pre-existing job/view collisions across all `59` `L*_poc_*` names.
   - Reports exact installation status of `workflow-durable-task-step`, `workflow-basic-steps`, `pipeline-build-step`, and `pipeline-stage-view`.
2. **Maintainer Coordination Gate**:
   - Share the turnkey `KmoM88/cookbook-ros-buildfarm` (`testfarm/lyrical-option1a-pipeline-orchestrator`) diff + list of `59` isolated `L*_poc_*` job names with the OSRF buildfarm maintainers to deploy the 3+1 plugins + JCasC Shared Library on `build.test.ros2.org` and agree on a test window (including the coordinated master reboot for Scenario `S2`).
   - *(Note: `testfarm-stage deploy --topology poc_fs --dry-run` and even `poc_fs` Freestyle deployment work prior to plugin installation, while `deploy --topology poc_pipe` automatically gates on `preflight` confirming all 3 required Pipeline plugins are active.)*

### Phase 1 — Scenario `S1`: Steady-State Apples-to-Apples Comparison (`poc_fs` vs. `poc_pipe`)
Executed via `testfarm-stage run-s1` (`jenkinsapi` only):
1. **Pre-Clean**: Trigger `Lrel_poc_clean-slice-packages` (waits for completion) so none of the 13 `ros-lyrical-*` packages pre-exist in `repo.test.ros2.org/ubuntu/building`.
2. **Campaign A (`poc_fs` — Stock Freestyle)**:
   - Trigger `Lrel_poc_fs_trigger-jobs` (or queue the 13 `Lsrc_poc_fs_*` jobs + `Lrel_poc_fs_trigger-jobs` binary cascade) and poll via `jenkinsapi` (`tree=`-filtered) until all 13 `ros-lyrical-*` binary `.deb`s complete and `Lrel_poc_fs_sync-packages-to-testing_resolute_amd64` succeeds.
   - Record total wave makespan, total builds triggered (including any diamond-dependency duplicate builds), queue wait time, and per-section console timings (`Docker Build #1`, `Task Gen`, `Docker Build #2`, `Compile`, `Upload/Import`).
3. **Mid-Campaign APT Reset**:
   - Trigger `Lrel_poc_clean-slice-packages` so `poc_pipe` starts from the exact same clean APT state.
4. **Campaign B (`poc_pipe` — Option A Pipeline + Wave Orchestrator)**:
   - Trigger **`Lrel_poc_pipe_pipeline-trigger-wave`** once via `jenkinsapi`.
   - Verify exact `13/13` source builds + `13/13` binary builds across Waves `0–8` + `Lrel_poc_pipe_sync-packages-to-testing_resolute_amd64` (`0` duplicate builds, `0` executor consumption by the orchestrator).
   - Record the identical telemetry schema into `artifacts/testfarm/s1_waves.jsonl` and `s1_builds.jsonl`.

### Phase 2 — Scenario `S2`: Coordinated Master Reboot During Active Wave (Core Motivation Test)
Executed during a scheduled window with OSRF buildfarm maintainers via `testfarm-stage monitor-s2`:

1. **Part 2A — Pipeline + Orchestrator Master Reboot (`poc_pipe`)**:
   - Reset the 13 APT packages via `Lrel_poc_clean-slice-packages` and trigger `Lrel_poc_pipe_pipeline-trigger-wave`.
   - Once **`BinaryDeb Wave 3`** (`rcutils`, `rmw_implementation_cmake`, `rosidl_typesupport_interface` — `3` concurrent C/C++ builds actively compiling on `buildagent` nodes; or during `SourceDeb Wave` with `4` running + `9` queued), signal the buildfarmer to execute a **standard master reboot / `systemctl restart jenkins`** on `build.test.ros2.org`.
   - `monitor-s2` tolerates transient `HTTP 502/503` / connection resets during controller restart via `jenkinsapi` backoff, measures exact controller recovery time, detects `quietingDown == True` (from `03-start-quiet.groovy`), verifies that **all in-flight agent builds continue compiling and reattach (`Resuming build after Jenkins restart`) even while quiet-down is active**, and verifies that once quiet-down is lifted, `Lrel_poc_pipe_pipeline-trigger-wave` automatically drives Waves `4–8` (`rcpputils` → `rclcpp`) and `sync-packages-to-testing` to **`13/13 (100%)` completion with zero manual job re-triggering**.
2. **Part 2B — Freestyle Master Reboot Contrast (`poc_fs`, optional if buildfarmers wish to observe side-by-side or simultaneously)**:
   - Trigger `poc_fs` either immediately before or alongside `poc_pipe` across the same master reboot window to demonstrate side-by-side on `build.test.ros2.org` that in-flight Freestyle builds sever (`FAILURE` / `ABORTED` / lost) while `poc_pipe` builds survive `100%`.

### Phase 3 — Reporting & Optional Clean Teardown
1. Generate `docs/reports/testfarm_stage1_metrics_report.md` (`testfarm-stage report`) summarizing `S1` (`poc_fs` vs. `poc_pipe` stock-Docker makespan & build counts) and `S2` (in-flight survival %, queued wave survival %, `03-start-quiet.groovy` behavior, recovery time, and APT `testing` verification).
2. Provide `testfarm-stage teardown --confirm` (`jenkinsapi` only, strictly restricted to `ALLOWED_TESTFARM_PREFIXES`) so all `59` `L*_poc_*` jobs and `6` `L*_poc_*` views can be cleanly disabled or removed whenever maintainers request cleanup.

---

## 7. Acceptance Criteria & Verification Gates for `/develop`

1. **Zero Coupling to Local Docker Lab & Strict Fork/Submodule Hygiene**: All existing unit/contract tests in `tools/tests/` continue to pass unchanged without Docker running; all upstream tool/configuration changes live exclusively in `KmoM88/*` submodule forks on `testfarm/lyrical-option1a-pipeline-orchestrator` branches (zero duplicated config directories in the base repo); all new base-repo orchestration code lives under `tools/testfarm_stage/`, `scripts/testfarm_stage.sh`, and `pipeline-library/` (`publish-over-ssh` support).
2. **Strict `jenkinsapi`-Only & Safety Enforcement**:
   - AST audit (`test_no_raw_http_imports.py`) extended to scan `tools/testfarm_stage/` (`0` imports/calls to `requests`, `urllib.request`, `httpx`, `curl`, `wget`).
   - Unit tests prove `https://build.ros2.org` raises `SafetyViolationError` on any mutation attempt and `https://build.test.ros2.org` raises `SafetyViolationError` on any job name outside `("Lsrc_poc_fs_", "Lbin_poc_fs_", "Lrel_poc_fs_", "Lsrc_poc_pipe_", "Lbin_poc_pipe_", "Lrel_poc_pipe_", "Lrel_poc_clean")`.
3. **100% Dry-Run XML & Pre-Flight Verification Against Live `build.test.ros2.org`**:
   - Automated contract tests render all `59` Option 1A XML configs (`29` `poc_fs` + `29` `poc_pipe` + `1` `Lrel_poc_clean-slice-packages`), verifying `0` `ReverseBuildTrigger` entries in `poc_pipe`, `dockerMode == 'baseline'`, `uploadMode == 'publish-over-ssh'` (`sshConfigName == 'repo'`), `notifications.emails == []`, and `0` name collisions against live `build.test.ros2.org`.
   - Live `testfarm-stage preflight` succeeds against `https://build.test.ros2.org` via `.env` credentials (`0` secrets logged or committed).
