# Technical Design Document: Migrating ROS 2 Buildfarm Jobs from Freestyle to Jenkins Pipelines

| Metadata | Value |
| :--- | :--- |
| **Document Status** | Draft v0.1 — Iteration 1 Baseline & Architecture Plan |
| **Repository (Source of Truth)** | `KmoM88/ros-buildfarm-pipelines` (`docs/tdd.md`) |
| **Published Deliverables Folder** | [Google Drive: `ros-buildfarm-pipelines`](https://drive.google.com/drive/folders/1OIJLAvCTdJkqgtGF5NM9CFCwcld7Ctrf) |
| **Iteration 1 Target Distro** | ROS 2 `lyrical` (`Ubuntu 26.04 resolute`, `amd64`) |
| **Iteration 1 Job Family** | Core `release` jobs (`sourcedeb`, `binarydeb`, `import-package`, `sync`) |
| **Primary Validation Environment** | Local Headless Docker Compose Buildfarm (`cinc-solo` + JCasC, zero GUI) |

---

## Iteration Log & Living-Document Charter

This TDD is intentionally structured as an **iterative, living engineering document**. Rather than locking a single monolithic migration design upfront, each iteration defines concrete hypotheses, benchmarks them quantitatively, records empirical results, and unlocks new dimensions (additional Pipeline architectures, target distributions, architectures, or job families).

| Iteration | Target Distro(s) | Package & Job Slice | Platforms | Architecture Options Evaluated | Primary Objectives | Status |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Iteration 1** *(Current)* | `lyrical` | Foundational `ros_core` bottom-up chain (`release`: `sourcedeb` + `binarydeb` + APT `import`/`sync`) | Ubuntu 26.04 (`resolute`) `amd64` (Local Compose Lab + Read-Only Prod Baseline) | Freestyle Baseline vs. **Option A** (1:1 Generated `<flow-definition>` Pipeline) + Docker Opts 1 & 2 | Stand up 100% programmatic local replica; reproduce running/queued job loss on controller restart/`SIGKILL`; prove Pipeline survival, controller heap safety, and Docker image reuse | **Planned** |
| **Iteration 2** *(Candidate)* | `lyrical` | Full closed `ros_core` dependency tree (~90–110 packages, no `desktop` / 3rd-party) | Ubuntu `resolute` `amd64` + `arm64` (BuildKit/`binfmt`) | Option A vs. **Option B** (Consolidated Per-Package Pipeline) + Opt 3 (Registry Cache) | Stress-test concurrency, multi-arch fan-out, queue throughput, and controller heap at ~300-job scale | Backlog |
| **Iteration 3** *(Candidate)* | `lyrical` + `rolling` | Core `release` + `devel` / `ci` job families | Ubuntu `amd64`/`arm64` (+ optional RPM / Windows evaluation) | Best of Option A/B vs. **Option C** (Job DSL / SCM-backed Shared Library) | Validate high-churn `rolling` reconfigurations, JUnit/warnings reporting in Pipelines, and broader job-type coverage | Backlog |
| **Iteration 4** *(Candidate)* | `lyrical` (or `rolling`) | Agreed slice with buildfarm maintainers | `build.test.ros2.org` (Staging) | Winning Pipeline + Docker optimization stack | Turnkey PRs for `cookbook-ros-buildfarm` & `ros_buildfarm`; coordinated side-by-side run & scheduled controller restart on staging | Backlog |

---

## 1. Executive Summary & Problem Statement

### 1.1 Problem Statement
The ROS 2 buildfarm (`build.ros2.org`) relies on `ros_buildfarm` to generate thousands of **Jenkins Freestyle (`<project>`)** jobs across multiple active ROS 2 distributions (`humble`, `jazzy`, `kilted`, `lyrical`, `rolling`), operating systems, and CPU architectures.

While job configuration XML files (`config.xml`) remain persisted on the controller disk across restarts, **any graceful or ungraceful restart of the Jenkins controller causes severe operational disruption**:
1. **In-flight (running) Freestyle builds are lost**: Freestyle builds require a continuous synchronous remoting connection between a Jenkins controller `Executor` thread and the Swarm build agent. When the controller JVM stalls, runs out of heap, drops remoting channels, or is restarted (`systemctl restart jenkins` or `SIGKILL`), every running `sourcedeb`, `binarydeb` (up to 150-minute timeout), `devel`, or `ci` build is aborted or orphaned.
2. **Queued builds and release cascades are disrupted**: Ungraceful controller terminations (`SIGKILL` when shutdown times out) prevent Jenkins from flushing in-memory queue mutations (`queue.xml`) and drop in-flight upstream/downstream trigger edges (`publish-over-ssh` → `import-package` → downstream `binarydeb` children). Furthermore, the controller intentionally boots into **quiet-down (shutdown) mode**, stalling recovery until manual intervention occurs and requiring `trigger-jobs` sweeps to repair broken release cascades.
3. **Redundant container builds across jobs**: Every `binarydeb` build currently executes **two sequential `docker build` + `docker run` lifecycles**, invalidating task-generation layers on *every run* and invalidating base OS/tooling layers *daily* across autoscaled agents.

### 1.2 Core Project Goals
1. **Reboot & Crash Survivability**: Prove via repeatable chaos testing that migrating jobs to Jenkins Pipelines (`workflow-job` + `workflow-durable-task-step`) allows running builds on agents to continue executing across Jenkins controller restarts (`SIGTERM` and `SIGKILL`) and preserves queued downstream release cascades.
2. **Broader Pipeline Advantages**: Evaluate and document maintainability, stage-level observability, Pipeline-as-Code / Shared Library reuse, declarative retries/timeouts, replacement of controller-bound System Groovy steps, and potential job-count reduction.
3. **Buildfarm Execution Optimizations**: Quantify wall-clock, CPU, network, and disk savings from reusing shared task-generator images, pre-baked `(distro, os, codename, arch)` base images (`docker_base_image_override`), and BuildKit/registry layer caching.
4. **Metrics-Driven Engineering**: Collect apples-to-apples quantitative metrics (via Python `jenkinsapi` tooling—never raw HTTP requests) across controller resilience, JVM heap/GC footprint, reconfiguration duration, container build overhead, and storage consumption.

### 1.3 3-Tier Execution Strategy
Because proposing plugin changes directly to upstream `cookbook-ros-buildfarm` or restarting `build.test.ros2.org` is not viable during initial exploration, this project uses a **3-tier environment strategy**:
- **Tier 1 — Production (`build.ros2.org`, Strictly Read-Only)**: Python `jenkinsapi` scripts extract real-world baseline distributions (job counts, console section durations, queue behavior, installed plugin versions) without modifying anything.
- **Tier 2 — Local Headless Docker Compose Buildfarm (Primary PoC & Chaos Lab)**: A 100% programmatic, zero-GUI local replica provisioned using forked upstream Chef cookbooks (`cinc-solo` + JCasC) running `jenkins`, DinD Swarm `agent`, and `reprepro` APT `repo` containers on an internal Docker network. All plugin additions, Pipeline prototypes, APT publishing, storage pruning, and destructive controller crash tests happen here first.
- **Tier 3 — Test Buildfarm (`build.test.ros2.org`, Coordinated Staging)**: Reserved for later iterations once local metrics and turnkey `cookbook-ros-buildfarm` / `ros_buildfarm` branches are ready to review and schedule with the buildfarm maintainers group.

### 1.4 Non-Goals (Iteration 1)
- Modifying anything on `build.ros2.org` or existing jobs/configs on `build.test.ros2.org`.
- Migrating all `lyrical` packages (`desktop`, third-party vendor packages) or RPM (`rhel`/`fedora`) targets in Iteration 1.
- Relying on any manual Jenkins Web UI clicks or host/public IP bindings in the local lab.

---

## 2. Baseline Architecture & Root-Cause Analysis

### 2.1 Upstream Repository Map
Multi-org inspection across `ros-infrastructure`, `ros2`, `osrf`, and `gazebo-tooling` establishes how the current ROS 2 buildfarm is assembled:

| Repository | Role in Current Buildfarm | Relevance to PoC / Submodule Plan |
| :--- | :--- | :--- |
| `ros-infrastructure/cookbook-ros-buildfarm` | Chef/Cinc cookbook provisioning `jenkins` controller (Jenkins `2.580.1`, JDK `25`, JCasC `jenkins.yaml.erb`, `plugins.rb`, `approved-signatures.groovy`), Swarm `agent`, and `reprepro` `repo`. Includes `kitchen.dokken.yml` for systemd-in-Docker testing. | **Fork + Submodule (`KmoM88/cookbook-ros-buildfarm`)** to pin missing Pipeline plugins and provision the local Compose lab headlessly. |
| `ros-infrastructure/ros_buildfarm` | Python package generating Jenkins XML job configs (via EmPy `.xml.em` templates), `Dockerfile`s (`.Dockerfile.em`), and agent task scripts (`run_sourcedeb_job.py`, `run_binarydeb_job.py`, etc.). Uses `jenkinsapi` in `ros_buildfarm/jenkins.py`. | **Fork + Submodule (`KmoM88/ros_buildfarm`)** to add Pipeline `<flow-definition>` templates, Shared Library calls, and Docker reuse hooks. |
| `ros2/ros_buildfarm_config` | Declarative YAML index (`index.yaml`) and per-distro build configs (`lyrical/release-build.yaml` targeting Ubuntu 26.04 `resolute` `amd64`, `release-ubuntu-arm64-build.yaml`, `source-build.yaml`, `ci-*.yaml`). | **Fork + Submodule (`KmoM88/ros_buildfarm_config`)** to point the local buildfarm index at `http://jenkins:8080` and `http://repo/ubuntu/*` with a `lyrical` core whitelist. |
| `ros-infrastructure/reprepro-updater` | Python wrappers (`include_folder.py`, `prepare_sync.py`, `remove_packages.py`) invoked on the `building_repository` agent to import `.dsc`/`.deb` uploads and sync `building` → `testing` → `main`. | Used inside the `repo` container via `cookbook-ros-buildfarm` for both package imports and safe `reprepro` storage cleanup. |
| `ros2/variants` (`lyrical` branch) | Defines canonical ROS 2 metapackages (`ros_core` v0.13.0 with 28 direct core packages; `ros_base`; `desktop`). | Defines the authoritative boundary for Iteration 1/2 core package selection. |
| `gazebo-tooling/release-tools` | Uses Jenkins Job DSL + CPS Pipeline definitions (`OSRFCIWorkFlowMultiAnyGitHub.groovy`) on `build.osrfoundation.org`. | Internal OSRF prior art for CPS Pipelines and Job DSL patterns. |

### 2.2 Current `release` Job Topology & Execution Flow
For a given ROS 2 distribution (`lyrical` → prefix `L`) and Ubuntu target (`resolute` → `uR`, `amd64` → `uR64`), `ros_buildfarm` generates:
- **Management jobs** (bound to `agent_on_jenkins` or `building_repository`):
  - `Lrel_reconfigure-jobs`: Generates all `config.xml` files in a container and runs a **controller-side System Groovy script** (`reconfigure_jobs.groovy.em`) that diffs XMLs against `Jenkins.instance`, calls `createProjectFromXML` / `updateByXml`, deletes obsolete jobs, and calls `Jenkins.instance.rebuildDependencyGraph()`.
  - `Lrel_trigger-jobs`: Scans APT repository state vs. `rosdistro` versions and queues missing `sourcedeb` / `binarydeb` builds.
  - `Lrel_import-package`: Single-executor (`building_repository`) job triggered synchronously by package builds to import uploaded `.dsc`/`.deb` files into `/var/repos/ubuntu/building` via `reprepro-updater`.
  - `Lrel_sync-packages-to-testing` & `Lrel_sync-packages-to-main`: Batch promotion jobs across APT suites.
- **Per-package jobs** (bound to `buildagent` Swarm nodes):
  - `Lsrc_uR__<pkg>__ubuntu_resolute__source` (`sourcedeb` job, 1 per package per OS codename).
  - `Lbin_uR64__<pkg>__ubuntu_resolute_amd64__binary` (`binarydeb` job, 1 per package per OS/codename/arch, wired with `trigger_reverse-build` on upstream `binarydeb` dependencies and `publisher_build-trigger` for downstream `child_projects`).

```mermaid
flowchart LR
    Reconf["Lrel_reconfigure-jobs (System Groovy XML Diff)"] --> Src["Lsrc_uR__pkg (Freestyle sourcedeb)"]
    Trig["Lrel_trigger-jobs"] --> Src
    Src -->|"publish-over-ssh (.dsc, .tar.gz)"| StagingS["repo: incoming folder"]
    Src -->|"parameterized-trigger (sync)"| Imp1["Lrel_import-package (building_repository)"]
    Imp1 -->|"reprepro include"| AptBuild["APT: /var/repos/ubuntu/building"]
    Trig --> Bin["Lbin_uR64__pkg (Freestyle binarydeb)"]
    AptBuild -.->|"apt-src & build-deps"| Bin
    Bin -->|"publish-over-ssh (.deb)"| StagingB["repo: incoming folder"]
    Bin -->|"parameterized-trigger (sync)"| Imp2["Lrel_import-package (building_repository)"]
    Imp2 --> AptBuild
    Bin -->|"publisher_build-trigger"| ChildBin["Downstream Lbin_uR64__child_pkg"]
```

### 2.3 Root-Cause Anatomy: Why Running & Queued Freestyle Jobs Are Lost on Controller Restart

```mermaid
sequenceDiagram
    participant J as Jenkins Controller JVM
    participant Q as In-Memory Queue (queue.xml)
    participant A as Swarm Build Agent (buildagent)
    participant D as Agent Docker Daemon

    J->>A: Start FreeStyleBuild over JNLP4 Remoting Channel
    A->>D: subprocess_reaper.py + docker build / docker run
    Note over J: Heap exhaustion / GC stall / Planned restart
    Note over J: systemctl stop times out -> SIGKILL (kill -9)
    J--xQ: Queue.save() skipped on SIGKILL (recent triggers lost)
    J--xA: Remoting channel severed
    A->>D: Process group terminated / orphaned; build lost
    Note over J: systemd restarts Jenkins JVM
    J->>J: init.groovy.d/03-start-quiet.groovy -> doQuietDown()
    Note over J,Q: Controller sits in Quiet-Down mode; broken Freestyle builds marked FAILED/ABORTED; downstream triggers never fire
```

1. **Why Running Freestyle Builds Die**:
   - `FreeStyleBuild` (`<project>`) streams stdout/stderr and step control directly between a controller JVM thread (`Executor`) and the agent's remoting JVM over TCP/JNLP4. There is no detached process supervisor or durable checkpoint on the agent.
   - Worse, `binarypkg_job.xml.em` spawns `subprocess_reaper.py $$ --cid-file .../docker.cid` specifically to *kill* the running Docker container as soon as the parent shell process exits when remoting drops. Thus, a 90-minute C++ compile (`rclcpp`, `rviz`, etc.) is immediately destroyed when the controller restarts or drops JNLP connections under GC pressure.
2. **Why Queued Builds & Trigger Cascades Are Lost**:
   - Jenkins holds `hudson.model.Queue` in memory and only snapshots `queue.xml` periodically (`QueueSaver`, default 60s) or during clean shutdown. When the controller is unresponsive and terminated via `SIGKILL`, any items queued since the last snapshot—and any `parameterized-trigger` (`Lrel_import-package`) or `publisher_build-trigger` (`child_projects`) waiting on builds that just died—are permanently lost.
   - Upon startup, `cookbook-ros-buildfarm` executes `/var/lib/jenkins/init.groovy.d/03-start-quiet.groovy` (`Jenkins.get().doQuietDown()`), holding the queue paused until an administrator (or script) cancels quiet-down, and lost cascade branches stay unbuilt until the next scheduled `Lrel_trigger-jobs` timer run.
3. **Controller JVM Heap & Deserialization Sensitivity**:
   - The controller caches `Run` build records behind Java soft references and parses build XMLs (`RunMap`), JUnit test reports (`TestResultAction`), and `warnings-ng` results on demand. When heap approaches capacity, GC clears soft references, causing repeated disk reloads and GC pauses.
   - **Implication for Pipelines**: Every Jenkins Pipeline build persists CPS execution state (`workflow/*.xml` flow nodes and `program.dat`). If a Pipeline executes dozens of chatty Groovy steps per build or uses `MAX_SURVIVABILITY` atomic fsyncs on every step across thousands of jobs, controller disk I/O and heap usage can *increase*. Our Pipeline architecture must therefore use **coarse-grained durable `sh` steps** and benchmark controller JVM heap/GC directly.

### 2.4 Jenkins Plugin Gap Analysis (`cookbook-ros-buildfarm`)
Inspecting `attributes/plugins.rb` in `cookbook-ros-buildfarm` reveals that several foundational Pipeline libraries are already installed (as transitive dependencies of `github-branch-source` and `warnings-ng`), while the **agent step execution plugins** are currently absent:

| Plugin ID | Status in `cookbook-ros-buildfarm` | Role in Pipeline Migration |
| :--- | :--- | :--- |
| `workflow-job` (`1571.1585.v...`) | **Installed** | Provides the `<flow-definition>` Pipeline job type. |
| `workflow-cps` (`4393.v...`) | **Installed** | Groovy CPS execution engine and `program.dat` continuation persistence. |
| `workflow-api`, `workflow-step-api`, `workflow-support`, `workflow-scm-step` | **Installed** | Core Pipeline APIs, SCM checkout step (`checkout`), and flow storage support. |
| `durable-task` (`686.v...`) | **Installed** | Low-level library for detached OS process monitoring on agents. |
| `pipeline-groovy-lib` (`806.v...`) | **Installed** | Supports versioned global/folder **Jenkins Shared Libraries** (`@Library`). |
| `pipeline-utility-steps`, `cloudbees-folder`, `ssh-agent`, `credentials-binding`, `junit`, `warnings-ng`, `timestamper`, `PrioritySorter`, `heavy-job` | **Installed** | Folder isolation, SSH agent socket binding (`sshagent`), credentials (`withCredentials`), JUnit/warnings publishing, job priority & weight properties. |
| **`workflow-durable-task-step`** | **MISSING (Add in Fork)** | **CRITICAL**: Provides `node`, `ws`, and durable `sh` steps that detach agent processes from controller remoting so builds survive controller reboots. |
| **`workflow-basic-steps`** | **MISSING (Add in Fork)** | **CRITICAL**: Provides `timeout`, `retry`, `dir`, `deleteDir`, `catchError`, `mail`, `archiveArtifacts`, `stash`/`unstash`. |
| **`pipeline-stage-step`** | **MISSING (Add in Fork)** | Provides `stage('...')` blocks for structured stage timing and visualization. |
| **`pipeline-build-step`** | **MISSING (Add in Fork)** | Provides `build(job: '...', parameters: [...], wait: true)` to trigger `Lrel_import-package` and downstream jobs durably. |
| **`pipeline-graph-view`** *(or `pipeline-stage-view`)* | **MISSING (Optional)** | Renders modern stage timelines and per-stage logs (not required for headless operation, useful if inspecting UI). |
| **`pipeline-model-definition`** | **MISSING (Optional)** | Needed *only* if using Declarative `pipeline { ... }` syntax; **not needed** if using Scripted Pipeline + `pipeline-groovy-lib` Shared Library. |
| **`lockable-resources`** *(Optional)* | **MISSING (Evaluate)** | Optional lightweight mutex alternative for serializing APT repo imports if consolidating steps. |

> **Architectural Takeaway**: Using **Scripted Pipeline (`workflow-cps`) + Shared Library (`pipeline-groovy-lib`)** requires adding **only 4 core plugins** (`workflow-durable-task-step`, `workflow-basic-steps`, `pipeline-stage-step`, `pipeline-build-step`) to `KmoM88/cookbook-ros-buildfarm`—minimizing plugin surface area and controller memory overhead compared to loading the full Declarative `pipeline-model-definition` stack. (We can benchmark Scripted vs. Declarative if desired in a subsequent iteration.)

### 2.5 Baseline Container Lifecycle & Redundancy Analysis
Inspecting `ros_buildfarm/templates/release/deb/binarypkg_job.xml.em`, `binarypkg_create_task.Dockerfile.em`, and `binarypkg_task.Dockerfile.em` exposes three major inefficiencies:

1. **Two `docker build` Cycles Per `binarydeb` Job**:
   - **Container 1 (`binarydeb_task_generation.<distro>_<os>_<codename>_<arch>_<pkg>`)**:
     - Installs `python3`, `apt-src`, `devscripts`, `dpkg-dev`, `python3-apt`, `python3-catkin-pkg-modules`, `python3-empy`, `python3-rosdistro-modules`, `python3-yaml`.
     - Contains `# always invalidate to actually have the latest apt repo state: RUN echo "@now_str"` followed by `apt.py update`, **forcing a cache miss on every single build**, and tags the image *per package* even though the tooling packages installed in Container 1 are **100% identical for every package in `(lyrical, ubuntu, resolute, amd64)`**.
     - All Container 1 does at runtime (`CMD`) is run `get_sourcedeb.py`, `append_build_timestamp.py`, and `create_binarydeb_task_generator.py` to emit Container 2's `Dockerfile`! Running `apt.py update` *inside* `docker run` (or mounting a refreshed host/volume apt list) on a **single pre-built task-generator image** eliminates Container 1's `docker build` completely.
   - **Container 2 (`binarydeb_build.<distro>_<os>_<codename>_<arch>_<pkg>`)**:
     - Configures locale, bazelrc, `buildfarm` user, APT keys/sources, wrapper scripts, and then hits `RUN echo "@today_str"`, **wiping all cached layers below it every 24 hours** (`python3`, `git`, `python3-yaml`, `dh-python`, `ccache`) before installing package-specific `build-depends`.
     - Notably, `ros_buildfarm` **already plumbs `--docker-base-image-override`** through `binarypkg_job.xml.em` and `snippet/from_base_image.Dockerfile.em`. Pre-baking a daily/triggered base image with locale, APT repos, `python3`, `git`, `dh-python`, and `ccache` already installed bypasses 8+ `Dockerfile` layers on every package build.
2. **Anonymous Docker Volume Accumulation**:
   - Both `binarypkg_create_task.Dockerfile.em` and `binarypkg_task.Dockerfile.em` declare `VOLUME ["/var/cache/apt/archives"]` without mounting a named host cache directory, creating ephemeral anonymous volumes on every `docker run` that leak if `docker run --rm` is interrupted by a crash.

---

## 3. Local Headless Buildfarm Lab Architecture (Docker Compose + `cinc-solo`)

### 3.1 Design Principles
1. **100% Programmatic & Zero-GUI**: Every step—image provisioning, Jenkins setup, plugin installation, credential injection, script-security approval, quiet-down cancellation, job generation, build triggering, chaos testing, and metric extraction—runs via CLI/Python scripts (`cinc-solo`, JCasC, `ros_buildfarm`, `jenkinsapi`).
2. **Zero Host / Public IP Dependency**: All containers communicate exclusively over an isolated Docker Compose bridge network (`buildfarm_net`) via deterministic DNS service names (`http://jenkins:8080`, `http://repo/ubuntu/building`, `ssh://repo:22`, `http://registry:5000`). No ports need to be exposed on public interfaces.
3. **Production Cookbook Fidelity**: Reuses the exact `cookbook-ros-buildfarm` recipes (`ros_buildfarm::jenkins`, `ros_buildfarm::agent`, `ros_buildfarm::repo`) and synthetic test `data_bags` structure proven in upstream's `kitchen.dokken.yml`.

### 3.2 Multi-Container Topology

```mermaid
flowchart TD
    subgraph Compose["Docker Compose Internal Network (buildfarm_net — Headless)"]
        Tools["tools container / host venv (Python jenkinsapi + ros_buildfarm CLI)"]
        Jenkins["jenkins container (systemd + cinc-solo: Jenkins 2.580.1, JDK 25, JCasC, agent_on_jenkins)"]
        Agent1["agent-amd64 container (privileged systemd + cinc-solo: Swarm buildagent + nested dockerd)"]
        Repo["repo container (systemd + cinc-solo: reprepro + nginx + sshd + building_repository Swarm agent)"]
        Reg["registry container (registry:2 — Base Images & BuildKit Cache)"]
    end

    Tools -->|"jenkinsapi (port 8080)"| Jenkins
    Agent1 -->|"JNLP/Swarm HTTP"| Jenkins
    Repo -->|"JNLP/Swarm HTTP"| Jenkins
    Agent1 -->|"SSH upload (.dsc / .deb)"| Repo
    Agent1 -->|"apt fetch http://repo/ubuntu/building"| Repo
    Agent1 -->|"docker pull / --cache-from"| Reg
```

| Service | Base & Runtime | Provisioned Recipes / Components | Persistent Named Volumes | Resource Allocation (Host: 31 GiB RAM, 799 GB Free) |
| :--- | :--- | :--- | :--- | :--- |
| **`jenkins`** | `ubuntu:24.04` (`/bin/systemd`, `cinc-solo`) | `ros_buildfarm::jenkins` + `ros_buildfarm::agent` (`agent_on_jenkins` label, 1 executor for `reconfigure-jobs` / `trigger-jobs`). `-Xmx4g -Xms2g` (tunable for heap profiling). | `jenkins_home` (`/var/lib/jenkins`), `jenkins_logs` (`/var/log/jenkins`) | Mem limit: `6g` |
| **`agent-amd64`** | `ubuntu:24.04` (`privileged: true`, `/bin/systemd`, `cinc-solo`) | `ros_buildfarm::agent` (`buildagent` label, 2–4 executors) running **real nested `dockerd`** (DinD) so inner `$WORKSPACE` bind mounts (`-v $WORKSPACE/binarydeb:/tmp/binarydeb`) work identically to EC2 hosts. | `agent_workspace` (`/home/jenkins-agent`), `agent_docker` (`/var/lib/docker`), `agent_ccache` (`/home/jenkins-agent/.ccache`) | Mem limit: `12g` |
| **`repo`** | `ubuntu:24.04` (`privileged: true`, `/bin/systemd`, `cinc-solo`) | `ros_buildfarm::repo` (`building_repository` Swarm agent, 1 executor) + `reprepro` (`/var/repos/ubuntu/{building,testing,main}`) + `nginx` (`http://repo`) + `openssh-server` + local test GPG vault & SSH upload keys. | `repo_data` (`/var/repos`) | Mem limit: `3g` |
| **`registry`** | `registry:2` (with `storage.delete.enabled=true`) | Local OCI registry (`http://registry:5000`) hosting pre-baked `ros_buildfarm` base images and BuildKit layer caches; mirrors `cookbook-ros-buildfarm`'s `container_registry_cache_enabled` concept. | `registry_data` (`/var/lib/registry`) | Mem limit: `1g` |
| **`tools`** | Python 3.12 (`jenkinsapi`, `empy`, `rosdistro`, `catkin_pkg`, `pyyaml`) | Runs `ros_buildfarm` job generators, our `jenkinsapi` orchestrator, chaos/restart controller, storage manager, and metrics analyzer directly inside `buildfarm_net`. | Bind-mounts repo `tools/`, `submodules/`, and `artifacts/` (gitignored raw data) | Mem limit: `2g` |

### 3.3 Bootstrapping APT Prerequisites for `lyrical` (`Ubuntu 26.04 resolute`)
To build `lyrical` `sourcedeb` and `binarydeb` packages in an isolated local `reprepro` instance without building external Python build tools from scratch:
1. **Local GPG Signing Key**: Generated ephemerally during initial bootstrap (stored in untracked local `data_bags`, never committed to Git) and injected into both `repo` (`gpg-vault`) and `KmoM88/ros_buildfarm_config` (`index.yaml` / `lyrical/*.yaml`).
2. **Bootstrap Tooling Availability**: ROS 2 `sourcedeb`/`binarydeb` builds require `ros_bootstrap` packages (`python3-bloom`, `python3-colcon-*`, `python3-rosdep`, `python3-vcstool`/`vcs2l`, `ros-lyrical-ament-package` / `ros-lyrical-ros-workspace`). We support two clean modes in `KmoM88/ros_buildfarm_config`:
   - **Mode 1 (Seeded Local APT — Fully Self-Contained)**: Import required `ros_bootstrap` `.deb`/`.dsc` packages for `resolute` into `/var/repos/ubuntu/building` once during bootstrap (tagged in a tracked bootstrap manifest list so cleanup scripts never purge them), plus build `ros_workspace` first in the bottom-up chain.
   - **Mode 2 (Layered Prerequisite Repo)**: Configure `http://repo/ubuntu/building` as `target_repository` and primary APT source (highest priority), with upstream `http://repo.ros2.org/ubuntu/building` as a read-only fallback prerequisite repository for unmigrated bootstrap dependencies outside our PoC package slice. *(Mode 2 lets any arbitrary slice of `lyrical` build immediately on Day 1 while prioritizing locally built `.deb`s from `http://repo/ubuntu/building`!)*

### 3.4 Programmatic Day-0 / Day-1 Bootstrap Sequence
```bash
# Conceptual automated flow orchestrated by tools/lab_ctl.py (no GUI required):
1. docker compose up -d repo registry jenkins agent-amd64
2. docker compose exec repo cinc-solo -c /etc/cinc/solo.rb -j /etc/cinc/dna-repo.json
3. docker compose exec jenkins cinc-solo -c /etc/cinc/solo.rb -j /etc/cinc/dna-jenkins.json
4. docker compose exec agent-amd64 cinc-solo -c /etc/cinc/solo.rb -j /etc/cinc/dna-agent.json
5. docker compose run --rm tools python3 -m buildfarm_tools.admin wait-online --cancel-quiet-down
6. docker compose run --rm tools python3 -m buildfarm_tools.provision generate-jobs --mode freestyle --slice lyrical-core-tier1
```
- Note on **`publish-over-ssh` vs. Pipeline SSH upload**: `cookbook-ros-buildfarm` configures `jenkins.plugins.publish_over_ssh.BapSshPublisherPlugin.xml` pointing to `repo` and registers the `jenkins-agent` SSH credential in `02-credentials_config.groovy`. Both Freestyle (`builder_publish-over-ssh`) and Pipeline (`sshagent(['jenkins-agent']) { sh 'scp/rsync ...' }` or `sshPublisher`) work out-of-the-box with zero manual UI setup.

### 3.5 Extensibility to Future Architectures (`arm64`, RPM, Windows)
- **`arm64` (`lyrical/release-ubuntu-arm64-build.yaml`)**: Register `tonistiigi/binfmt --install arm64` on the host kernel binfmt_misc table and launch an `agent-arm64` Compose service with label `buildagent_arm64 || lyrical_binarydeb_unv8`. Inner `docker build --platform=linux/arm64` works seamlessly with BuildKit.
- **RPM (`rhel` / `fedora`)**: `cookbook-ros-buildfarm/recipes/repo.rb` already provisions RPM repo directories (`rpm_repos` attribute) alongside Ubuntu APT repos.
- **Windows (`ci` future iteration)**: If `/dev/kvm` is available on the host, a `dockur/windows` container running the Jenkins Swarm Windows service can join `http://jenkins:8080` on `buildfarm_net`.

---

