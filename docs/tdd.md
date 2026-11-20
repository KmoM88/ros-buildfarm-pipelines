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

## 4. Local Storage Lifecycle, Quota Protection & Safe Cleanup Architecture

Repeatedly running `sourcedeb`/`binarydeb` waves, crash-recovery tests, and Docker caching benchmarks generates substantial churn across `.deb`/`.dsc` binaries, nested Docker layers, anonymous APT volumes, and Jenkins build directories. **Raw filesystem deletion (`rm -rf`) corrupts stateful indices (`reprepro` BerkeleyDB and live Jenkins `RunMap`)**.

All storage reclamation will be automated via a dedicated Python utility (`tools/farm_storage.py`) implementing the subsystem-safe procedures below.

### 4.1 APT Repository Cleanup (`repo` container: `/var/repos/ubuntu/*`)

> **CRITICAL INVARIANT**: **NEVER** run `rm` on files inside `/var/repos/ubuntu/{building,testing,main}/pool/` or `dists/`. `reprepro` maintains strict SHA256/size/reference-count tables in `/var/repos/ubuntu/*/db/*.db`. Deleting pool files behind `reprepro`'s back breaks all subsequent `import-package` and `sync` runs.

1. **Removing Test Packages or Resetting a Benchmark Wave (`reprepro` CLI via `docker compose exec -u jenkins-agent repo`)**:
   - **Single source + associated binaries removal**:
     ```bash
     reprepro -b /var/repos/ubuntu/building removesrc resolute ros-lyrical-rclcpp
     ```
     *(Using `removesrc` removes the `.dsc` source entry AND every binary `.deb` / `-dbgsym` built from that source package in one atomic transaction.)*
   - **Bulk wave cleanup (wiping all `lyrical` test outputs while preserving `ros_bootstrap` tools)**:
     ```bash
     reprepro -b /var/repos/ubuntu/building removematched resolute 'ros-lyrical-*'
     reprepro -b /var/repos/ubuntu/testing  removematched resolute 'ros-lyrical-*'
     reprepro -b /var/repos/ubuntu/main     removematched resolute 'ros-lyrical-*'
     ```
   - **Garbage-collecting unreferenced `pool/` blobs & compacting DBs**:
     ```bash
     reprepro -b /var/repos/ubuntu/building deleteunreferenced
     reprepro -b /var/repos/ubuntu/building clearvanished
     ```
   - **Selective old-version culling**: Because `reprepro` automatically unreferences superseded package versions when a newer `append_build_timestamp` version (`0.13.0-1lyrical.20261118...`) is imported into `building`, running `reprepro deleteunreferenced` after imports prevents old timestamped `.deb`s from piling up in `pool/`.
2. **Orphaned SSH Incoming Upload Folders**:
   - Before `Lrel_import-package` imports a build, `publish-over-ssh` stages `.deb`/`.dsc` files under the repo agent's incoming directory (`resolute/<JOB_NAME>__<BUILD_NUMBER>/`).
   - Controller crash tests (`SIGKILL` after `publish-over-ssh` but before `import-package` runs) leave orphaned incoming directories.
   - `farm_storage.py prune-apt-incoming` checks via `jenkinsapi` that `Lrel_import-package` is neither running nor queued, then removes incoming subdirectories older than a configurable TTL (default: `60m`).

### 4.2 Agent Nested Docker (`DinD`) Cleanup (`agent-amd64` container: `/var/lib/docker`)
Inside `agent-amd64`, storage accumulates in four distinct places inside `/var/lib/docker`:
1. **Exited/aborted containers** from `SIGKILL` chaos tests.
2. **Anonymous volumes** created by `VOLUME ["/var/cache/apt/archives"]` in `binarypkg_*.Dockerfile.em` whenever `docker run --rm` is interrupted.
3. **Per-package task images** (`sourcedeb.lyrical_*`, `binarydeb_task_generation.lyrical_*`, `binarydeb_build.lyrical_*`).
4. **BuildKit build cache** (`docker builder`).

`farm_storage.py prune-agent-docker` supports two distinct modes so storage cleanup never invalidates active cache experiments accidentally:
- **`--mode warm-preserve` (Default between benchmark runs)**:
  1. `docker container prune -f` (reclaims stopped/aborted containers).
  2. `docker volume prune -f` (reclaims leaked `/var/cache/apt/archives` anonymous volumes!).
  3. Removes only per-package leaf images (`docker images --format '{{.Repository}}:{{.Tag}}' | grep -E '^(sourcedeb|binarydeb_task_generation|binarydeb_build)\.'`) and dangling `<none>` images (`docker image prune -f`), **preserving** `ubuntu:resolute`, shared task-generator images, pre-baked `ros_buildfarm_base:*` images, and BuildKit cache capped at `--keep-storage 20GB`.
- **`--mode cold-reset` (Before cold-cache baseline runs or on critical disk pressure)**:
  1. Executes `docker system prune --all --volumes --force` + `docker builder prune --all --force` (matching and extending `cookbook-ros-buildfarm/files/docker-disk-cleanup.sh`, which only ran `docker system prune --all --force` without `--volumes`).
- **Optional `ccache` bound**: Configures `ccache --max-size=5G` inside `agent_ccache` so compiler caches never grow unbounded.

### 4.3 Jenkins Controller Build History & Workspace Cleanup (`jenkins` & `agent` containers)
- **Tight Local `logRotator` / `buildDiscarder` Defaults**:
  - Upstream `ros_buildfarm` retains `num_to_keep=30` (`days_to_keep=730`) per package job and `10,000` for `import-package`. In our local `ros_buildfarm_config` / templates, we set `num_to_keep=10` (`artifact_num_to_keep=2`) for package jobs and `num_to_keep=100` for `import-package`.
- **Export-Before-Prune & API-Only Deletion**:
  - `tools/metrics_collector.py` exports build metadata, console section timings, and flow-node counts to compressed JSONL/CSV in `artifacts/metrics/` immediately after each experiment wave.
  - `farm_storage.py prune-jenkins-builds --keep-last N` deletes older builds **strictly through `jenkinsapi`** (`job.delete_build(build_num)`), keeping Jenkins' in-memory `RunMap` consistent. **Never** run `rm -rf` inside `/var/lib/jenkins/jobs/*/builds/` while Jenkins is running.
- **Agent Workspace Hygiene**:
  - Pipeline jobs run `cleanWs()` (or explicit `chmod -R u+w` + `rm -rf binarydeb sourcedeb docker_*`) in a `finally` block when `skip_cleanup == false`.

### 4.4 Local Container Registry Garbage Collection (`registry` container)
When rotating pre-baked base images (`ros_buildfarm_base:lyrical-resolute-amd64-*`) in `registry:2`:
1. Delete obsolete manifest digests via the Registry v2 API (`DELETE /v2/<name>/manifests/<digest>`).
2. Run `docker compose exec registry bin/registry garbage-collect --delete-untagged /etc/docker/registry/config.yml` to reclaim unreferenced layer blobs on disk.

### 4.5 Automated Disk Watermarks
| Threshold (Host `/usr` or Container Volumes) | Automated Action |
| :--- | :--- |
| **Normal (`> 100 GB` free)** | Standard `logRotator` + `reprepro deleteunreferenced` after imports. |
| **Warning (`50–100 GB` free)** | Pre-wave hook automatically triggers `prune-apt-incoming`, `reprepro deleteunreferenced`, and `prune-agent-docker --mode warm-preserve`. |
| **Critical (`< 50 GB` free)** | Pauses new wave triggers (`doQuietDown` via `jenkinsapi`), exports pending metrics, runs `prune-jenkins-builds --keep-last 3`, `prune-agent-docker --mode cold-reset`, and `registry garbage-collect`. |

---

## 5. Jenkins Pipeline Architecture Options Matrix

To support iterative comparison, the TDD defines an extensible **Options Matrix**. **Option A** is selected for Iteration 1 implementation to isolate Freestyle-vs-Pipeline survival and overhead cleanly; **Options B and C** remain first-class comparative candidates for Iteration 2+.

### 5.1 Architectural Options Summary

| Dimension | Baseline (Freestyle `<project>`) | **Option A: 1:1 Generated `<flow-definition>` + Shared Library** *(Iteration 1 Target)* | **Option B: Consolidated Per-Package Pipeline** *(Iteration 2 Candidate)* | **Option C: Job DSL / SCM-Backed Pipelines** *(Iteration 2/3 Candidate)* |
| :--- | :--- | :--- | :--- | :--- |
| **Job Granularity** | 1 `sourcedeb` + $N_{arch}$ `binarydeb` jobs per package (~3 jobs/pkg for `amd64`+`arm64`). | **1:1 identical** (`Lsrc_*`, `Lbin_*` preserved). | **1 Pipeline job per package**: stages `sourcedeb` → `import` → `parallel(amd64, arm64)` → `import`. | Folder/DSL-generated Pipelines backed by Git `Jenkinsfile`s. |
| **Total Job Count Impact** | $1.0\times$ (Baseline) | $1.0\times$ (Drop-in compatible with status pages & `trigger-jobs`). | **$\approx 0.33\times$** (~67% fewer jobs in `Jenkins.instance` & `RunMap`!). | $0.33\times$ – $1.0\times$ depending on parameterization. |
| **Running Build Survival on Controller Reboot** | **0%** (Remoting drop kills build + `subprocess_reaper`). | **Yes** (`workflow-durable-task-step` detaches `sh` wrapper on agent; resumes on controller boot). | **Yes** (Both active `sh` steps AND intra-package `sourcedeb`→`binarydeb` flow state persist in `program.dat`!). | **Yes**. |
| **`ros_buildfarm` Change Scope** | None. | Moderate: Add `sourcepkg_pipeline_job.xml.em`, `binarypkg_pipeline_job.xml.em` (`<flow-definition>`) + Groovy Shared Library. | Larger: Refactor `trigger_jobs.py`, `reconfigure-jobs`, and status page scrapers for unified job names. | Large: Replace EmPy XML generator with Job DSL seed jobs (similar to `gazebo-tooling`). |
| **Upstream Coexistence** | Native. | **Seamless**: Can enable `--pipeline` per build-file or per package subset alongside Freestyle jobs! | Requires dual naming convention or status-page adapter during coexistence. | Separate Jenkins folder hierarchy. |

### 5.2 Detailed Design of Option A (Iteration 1 Target)

In Option A, `ros_buildfarm` generates `<flow-definition plugin="workflow-job">` XML configs instead of `<project>` XML configs when `job_type: pipeline` (or `--pipeline-jobs`) is enabled in the build file, delegating execution logic to a versioned **Jenkins Shared Library** (`vars/rosReleaseSourceDeb.groovy`, `vars/rosReleaseBinaryDeb.groovy`) loaded via `pipeline-groovy-lib` (`implicit: false`, pinned to local submodule/Git ref).

#### Component-by-Component Translation Table (Freestyle → Option A Pipeline)

| Freestyle XML Snippet (`binarypkg_job.xml.em`) | Current Behavior / Failure Mode | Option A Pipeline Equivalent | Improvement |
| :--- | :--- | :--- | :--- |
| `<assignedNode>buildagent</assignedNode>` | Ties controller `Executor` thread directly to JNLP channel for entire build. | `node(config.nodeLabel) { ws { ... } }` (`workflow-durable-task-step`) | Detached durable task daemon on agent survives controller `SIGTERM`/`SIGKILL` and JNLP reconnects. |
| `builder_system-groovy_verify-upstream` | Runs raw Groovy inside **controller JVM** iterating `Jenkins.instance` upstream projects before build starts. | Lightweight Shared Library `@NonCPS` helper checking upstream `Run.isBuilding()` / `Result` (or `blockBuildWhenUpstreamBuilding()` job property). | Eliminates AST-parsed System Groovy compilation per build; preserves upstream safety check. |
| `builder_system-groovy_check-free-disk-space` | Runs System Groovy on controller querying `DiskSpaceMonitor` and disabling agent if `< X GB`. | Agent-side `sh` pre-flight check (`df -BG /var/lib/docker $WORKSPACE`) + automatic local prune trigger if below warning threshold. | Accurate real-time check of `/var/lib/docker` inside the agent rather than stale controller monitor cache. |
| `subprocess_reaper.py $$ --cid-file ...` | Kills Docker container when Freestyle shell parent PID dies on JNLP disconnect! | Tied to the **durable-task wrapper shell PID** (`nohup` watcher on agent), *not* the JNLP remoting socket! | Container keeps compiling if Jenkins controller restarts, **and** is still cleanly reaped if the Pipeline build is explicitly aborted or times out! |
| Monolithic `builder_shell` blocks (`Generate`, `Build`, `Run`, `Cleanup`) | Single opaque Freestyle shell build step; relies on regex `# BEGIN SECTION` log folding. | Explicit `stage('Generate Task')`, `stage('Build Image')`, `stage('Build Package')`, `stage('Publish & Import')` with `timestamps` (`timestamper`). | Native per-stage timing metrics via Jenkins `wfapi` / `FlowNode` API **plus** preserved `# BEGIN SECTION` markers for log-parser compatibility. |
| `build-wrapper_ssh-agent` + `builder_publish-over-ssh` | Streams `.deb`/`.dsc` through controller (`publish-over-ssh`) to `repo` host! | Direct agent-to-repo `sshagent([config.credentialId]) { sh 'rsync -e ssh ... repo:incoming/...' }` (or `sshPublisher`). | **Eliminates streaming `.deb` binaries through the Jenkins controller JVM**, reducing controller heap/network load AND making uploads retryable (`retry(3)`). |
| `builder_parameterized-trigger` (`Lrel_import-package`) | Synchronous Freestyle trigger; lost if controller crashes mid-wait. | `build(job: config.importJobName, parameters: [...], wait: true, propagate: true)` (`pipeline-build-step`). | CPS checkpoints the `build` step wait state in `program.dat`; survives controller restart while waiting on `import-package`! |
| `publisher_build-trigger` (`child_projects`) | Freestyle post-build downstream trigger. | Standard `jenkins.triggers.ReverseBuildTrigger` on `<flow-definition>` `properties/PipelineTriggersJobProperty` (with `Result.SUCCESS` threshold). | Native Jenkins dependency graph (`rebuildDependencyGraph()`) works identically across `<project>` and `<flow-definition>`! |
| `publisher_description-setter` | Regex scan of full console log on controller post-build. | Extracted cleanly during build (`currentBuild.description = pkgVersion`) without re-scanning multi-MB console logs on controller! | Zero controller regex-scan overhead on large logs. |
| `build-wrapper_build-timeout` (`150m` / `30m`) | Freestyle wrapper timeout. | `timeout(time: config.timeoutMinutes, unit: 'MINUTES') { ... }` (`workflow-basic-steps`). | Resumable wall-clock deadline persisted across controller restarts. |
| `publisher_mailer` / `disable-failed-job` | Post-build email & auto-disable after 5 consecutive failures. | `catchError` / `finally` block in Shared Library calling `mail(...)` and checking consecutive failure count. | Explicit, version-controlled error handling in Groovy Shared Library. |

#### Concrete Option A `<flow-definition>` Structure
Each generated `Lbin_uR64__<pkg>__ubuntu_resolute_amd64__binary` job XML becomes a compact (~50-line vs. ~300-line) `<flow-definition>` carrying job properties (`PrioritySorterJobProperty`, `HeavyJobProperty`, `BuildDiscarderProperty`, `ParametersDefinitionProperty`, `PipelineTriggersJobProperty` with `ReverseBuildTrigger`) and a minimal CPS script invoking the Shared Library:

```groovy
@Library('ros-buildfarm-pipelines@main') _

rosReleaseBinaryDeb(
    rosdistro: 'lyrical',
    pkgName: 'rclcpp',
    debianPkgName: 'ros-lyrical-rclcpp',
    osName: 'ubuntu',
    osCodeName: 'resolute',
    arch: 'amd64',
    nodeLabel: 'buildagent',
    rosdistroIndexUrl: 'https://raw.githubusercontent.com/ros/rosdistro/master/index-v4.yaml',
    repositoryUrls: ['http://repo/ubuntu/building'],
    importJobName: 'Lrel_import-package',
    credentialId: 'jenkins-agent',
    timeoutMinutes: 150,
    sharedCcache: true,
    dockerMode: 'shared-generator-and-base' // 'baseline' | 'shared-generator' | 'shared-generator-and-base'
)
```

### 5.3 Solving Both Running AND Queued Job Loss Across Controller Restarts

Migrating individual jobs to `<flow-definition>` with `workflow-durable-task-step` solves **running** build survival automatically, but **queued** job survival requires three explicit mechanisms included in our PoC design:

1. **Durable Orchestrator / Wave Trigger Pipeline (`Lrel_pipeline-trigger-wave`)**:
   - In Freestyle, `Lrel_trigger-jobs` dumps 50–500 independent items into Jenkins' volatile in-memory `Queue` and exits; if `SIGKILL` hits 10 seconds later (before `QueueSaver` runs), unpersisted queue items and downstream `ReverseBuildTrigger` edges from dying builds vanish.
   - Alongside testing `QueueSaver` persistence, we introduce an optional lightweight **Wave Orchestrator Pipeline** (and/or Option B's per-package Pipeline) whose `program.dat` persists the topological build plan on disk (`build(job: ..., wait: true)` in topological tiers). Even if `queue.xml` loses transient entries on `SIGKILL` *and* Jenkins boots into `03-start-quiet.groovy`, as soon as quiet-down is lifted, the resumed Pipeline orchestrator immediately re-submits any unstarted child builds!
2. **Faster `QueueSaver` & Graceful Shutdown Tuning in JCasC / JVM Flags**:
   - Configure `-Dhudson.model.Queue.saver.intervalSeconds=10` (down from 60s) on the local controller so `queue.xml` flushes frequently with negligible overhead.
   - Replace `03-start-quiet.groovy` unconditionally stalling local unattended restarts with a configurable JCasC/attribute flag (`start_in_quiet_mode: true/false`, kept `true` when simulating production's exact restart behavior and lifted programmatically via `jenkinsapi` once health checks pass).
3. **Controller Heap & CPS Durability Tuning**:
   - Set default Pipeline durability hint to **`SURVIVABLE_NONATOMIC`** (persists CPS state on stage boundaries and before/after every `sh` / `build` wait without synchronously calling `fsync()` on every tiny Groovy expression like `MAX_SURVIVABILITY` does).
   - Consolidate shell commands inside each stage into **1 coarse-grained `sh` step per stage** (4 `sh` steps total per `binarydeb` build), keeping `workflow/*.xml` node count under ~25 FlowNodes per build so controller heap and `RunMap` footprint stay minimal.

---

## 6. Buildfarm Optimization Candidates (Docker & Build Execution)

The PoC Shared Library supports a `dockerMode` toggle so we can benchmark Pipeline migration **with and without** Docker optimizations on the exact same `lyrical` packages:

### Optimization 1: Eliminate Container #1 `docker build` (`shared-generator`)
- **Problem**: `binarypkg_job.xml.em` runs `docker build` for `binarydeb_task_generation.<distro>_<os>_<codename>_<arch>_<pkg>` on every build with `RUN echo "@now_str"` cache invalidation, installing the exact same 9 Debian/Python packages (`apt-src`, `dpkg-dev`, `devscripts`, `python3-apt`, `python3-catkin-pkg-modules`, `python3-empy`, `python3-rosdistro-modules`, `python3-yaml`) every single time.
- **Solution**: Build and push **one shared image** `registry:5000/ros-buildfarm/task-generator:ubuntu-resolute-amd64` (via a lightweight maintenance Pipeline job `Lrel_prepare-base-images`). Inside `rosReleaseBinaryDeb`, skip `docker build` #1 completely and run `docker run --rm ... registry:5000/ros-buildfarm/task-generator:ubuntu-resolute-amd64` which performs only a fast `apt.py update` (~2–4s against local `http://repo/ubuntu/building`) before running `get_sourcedeb.py` and `create_binarydeb_task_generator.py`.
- **Expected Gain**: Eliminates 100% of Container #1 `docker build` time and layer churn on every `binarydeb` build.

### Optimization 2: Pre-Baked `(distro, os, codename, arch)` Build Base Image (`shared-generator-and-base`)
- **Problem**: Container #2 (`binarypkg_task.Dockerfile.em`) starts from raw `ubuntu:resolute` and runs locale setup, user creation, APT repo setup, `RUN echo "@today_str"`, `python3`, `git`, `dh-python`, and `ccache` installation—rebuilding from scratch daily and on every newly launched agent.
- **Solution**: `Lrel_prepare-base-images` builds and pushes `registry:5000/ros-buildfarm/binarydeb-base:lyrical-ubuntu-resolute-amd64` containing all invariant setup layers plus `ros-lyrical-ament-cmake` / `build-essential` / `debhelper` / `dh-python` / `ccache`, and passes `--docker-base-image-override registry:5000/ros-buildfarm/binarydeb-base:lyrical-ubuntu-resolute-amd64` (already natively supported by `ros_buildfarm`!). Container #2's `Dockerfile` then only runs `apt-get update && apt-get install` for the package's delta `build-depends`.
- **Expected Gain**: Eliminates daily base-layer rebuilds across all agents and cuts `docker build` #2 wall time dramatically, especially for cold agents and small/medium ROS 2 packages.

### Optimization 3: BuildKit Registry Cache (`--cache-from` / `--cache-to`) & Named APT Archive Cache
- Enable `DOCKER_BUILDKIT=1` with `--cache-from type=registry,ref=registry:5000/ros-buildfarm/cache:lyrical-resolute-amd64` and bind-mount a persistent agent-managed read/write APT package cache (with `flock` locking or `apt-cacher-ng` / `repo` read-through proxy) instead of leaking anonymous `VOLUME ["/var/cache/apt/archives"]` volumes.

---

## 7. Metrics-Driven Evaluation Framework & Chaos Test Protocol

All interactions with Jenkins (`build.ros2.org` read-only, local `http://jenkins:8080`, and future `build.test.ros2.org`) are implemented in Python using **`jenkinsapi`** (`Jenkins`, `CrumbRequester`)—**strictly zero raw HTTP requests**.

### 7.1 Quantitative Metrics Catalog

| Category | Metric Name | Source (`jenkinsapi` / Local Docker Stats) | Target Comparison |
| :--- | :--- | :--- | :--- |
| **1. Controller Reboot Resilience** | **In-Flight Build Survival Rate (%)** | Jobs actively in `RUNNING` state at `t_crash` that finish `SUCCESS` without manual re-trigger after controller restart. | Freestyle (`~0%`) vs. Pipeline (`100%` target) |
| | **Queued Cascade Completion Rate (%)** | Downstream jobs queued or awaiting upstream completion at `t_crash` that execute to completion post-recovery. | Freestyle vs. Pipeline (Option A + Wave Orchestrator / Option B) |
| | **Controller Recovery Time (s)** | Time from `systemctl start jenkins` until API responds + quiet-down lifted + running agents re-attach. | Freestyle vs. Pipeline |
| **2. Controller Overhead & Scale** | **Reconfiguration Duration (s)** | `Lrel_reconfigure-jobs` build duration (`get_duration()`) for $N$ jobs. | Freestyle XML vs. `<flow-definition>` XML |
| | **Per-Job & Per-Build Disk Size (KB)** | Size of `config.xml` + `builds/<n>/` (`build.xml` + `workflow/*.xml` + `log`) inside `jenkins_home`. | Freestyle vs. Pipeline (`SURVIVABLE_NONATOMIC`) |
| | **Controller Peak Heap & GC Pause** | GC log metrics (`/var/log/jenkins/gc.log`) & container memory stats during concurrent wave + simulated history reads. | Verify Pipeline CPS adds negligible heap pressure |
| **3. Build & Container Performance** | **Total Job Wall-Clock Time (s)** | `Build.get_duration()` per package (`sourcedeb` & `binarydeb`). | Baseline vs. Pipeline vs. Pipeline + Docker Opts 1/2/3 |
| | **Phase Breakdown (s)** | Parsed via `Build.get_console()` timestamps between `# BEGIN SECTION: ...` and `# END SECTION` (`Generate Dockerfile`, `Build Dockerfile #1`, `Run Task Gen`, `Build Dockerfile #2`, `Compile & Package`, `Publish & Import`). | Isolate exact `docker build` vs. `dpkg-buildpackage` time (calibrated against read-only `build.ros2.org` logs!) |
| **4. Storage Footprint** | **Agent `/var/lib/docker` & `repo` Growth (MB/wave)** | `farm_storage.py status` before/after wave and after `warm-preserve` prune. | Baseline (2 images/pkg + anon volumes) vs. Shared Base Image |

### 7.2 Automated 4-Scenario Benchmark & Chaos Matrix (Local Lab)

Each scenario runs deterministically via `tools/run_experiment.py` against the exact same `lyrical` core package wave, resetting APT (`removematched 'ros-lyrical-*'` + `deleteunreferenced`) between full-wave runs:

1. **Scenario S1 — Clean Steady-State Wave (Cold & Warm Agent Docker Cache)**:
   - Run full `lyrical` core slice in **(a) Freestyle Baseline**, **(b) Option A Pipeline (unmodified Docker)**, and **(c) Option A Pipeline + Docker Opts 1 & 2**.
   - Measure total wave makespan, per-section `docker build` vs. compile times, `reconfigure-jobs` speed, and controller heap/disk footprint.
2. **Scenario S2 — Graceful Controller Restart Mid-Wave (`systemctl restart jenkins`)**:
   - Trigger the `lyrical` build wave; wait until $k \ge 2$ `binarydeb` builds are actively inside `Build Package` (`dpkg-buildpackage`) and $m \ge 3$ downstream builds are queued/waiting.
   - Execute `docker compose exec jenkins systemctl restart jenkins`, wait for startup, programmatically lift `doQuietDown()` via `jenkinsapi`, and record survival of all in-flight and queued jobs without manual re-triggering.
3. **Scenario S3 — Hard Unresponsive Controller Crash Mid-Wave (`kill -9 <jenkins_java_pid>`)**:
   - Replicates production's exact `jenkins_server_restart` worst-case path when the JVM ignores `SIGTERM` during heap/thread starvation.
   - Send `SIGKILL` directly to the Jenkins Java PID inside `jenkins` while builds are compiling on `agent-amd64` and `publish-over-ssh`/`import-package` triggers are pending; restart `jenkins.service`, lift `doQuietDown()`, and measure running + queued cascade completion.
4. **Scenario S4 — Storage Reclamation & Repeatability Verification**:
   - Execute `farm_storage.py prune --mode warm-preserve` and verify zero orphaned `reprepro` pool blobs (`reprepro checkpool` / `check`), zero leaked anonymous volumes on `agent-amd64`, and intact `jenkinsapi` build history queries.

---

## 8. Iteration 1 Scope, `lyrical` Package Slice & Repository Layout

### 8.1 Iteration 1 `lyrical` Core Package Slice
In `ros2/variants` (`lyrical` branch), `ros_core` (`0.13.0`) specifies 28 direct runtime packages across 16 core `ros`/`ros2` repositories. Because `release` `binarydeb` jobs depend bottom-up on `build-depends` in `/var/repos/ubuntu/building`, Iteration 1 structures the `lyrical` slice into two progressive tiers (using Layered Prerequisite Repo Mode on Day 1 so even small sub-chains build immediately, and Seeded Self-Contained Mode once Tier 1A+1B are complete):

- **Tier 1A — Minimal End-to-End Core Spine (13 packages — fast ~15–25 min chaos-test loop)**:
  1. `ament_package` → `ament_cmake_core`, `ament_cmake` *(buildsystem foundation)*
  2. `rcutils`, `rcpputils` *(core C/C++ utilities)*
  3. `rosidl_typesupport_interface`, `rmw`, `rmw_implementation_cmake` *(middleware interface layer)*
  4. `rcl_logging_interface`, `rcl_logging_spdlog`, `rcl_yaml_param_parser`, `rcl`, `rclcpp` *(client library spine — `rclcpp` gives a substantial multi-minute C++ compile ideal for mid-build `SIGKILL` testing!)*
- **Tier 1B — Full Direct `ros_core` Closure (~35–95 packages)**:
  - Expands the whitelist in `KmoM88/ros_buildfarm_config` to all 28 direct packages in `lyrical` `ros_core/package.xml` (`ament_index_*`, `ament_lint_*`, `common_interfaces`, `launch*`, `ros2cli_common_extensions`, `rclpy`, `sros2*`, `class_loader`, `pluginlib`) and their core `ros2` transitive dependencies—explicitly excluding `desktop`, GUI (`rviz`/`rqt`), Gazebo, and third-party packages.

### 8.2 Repository & Git Submodule Organization
All work lives in `KmoM88/ros-buildfarm-pipelines` (Source of Truth), with upstream modifications strictly isolated in `KmoM88/*` forks added as submodules:

```text
ros-buildfarm-pipelines/
├── AGENTS.md                        # Mandatory operational & safety guardrails
├── README.md                        # Project overview & quick navigation
├── docs/
│   └── tdd.md                       # Living Technical Design Document (published to Google Drive)
├── docker/                          # Headless Docker Compose buildfarm lab
│   ├── compose.yaml                 # jenkins, agent-amd64 (DinD), repo (reprepro), registry, tools
│   ├── Dockerfiles/                 # systemd + cinc-solo container definitions
│   └── cinc/                        # solo.rb, node attributes, local non-secret test data_bags
├── submodules/                      # Forked repos under KmoM88/* ONLY (never upstream)
│   ├── cookbook-ros-buildfarm/      # KmoM88/cookbook-ros-buildfarm (Pipeline plugins + local JCasC)
│   ├── ros_buildfarm/               # KmoM88/ros_buildfarm (<flow-definition> templates + Shared Lib)
│   └── ros_buildfarm_config/        # KmoM88/ros_buildfarm_config (local lyrical core build files)
├── pipeline-library/                # Jenkins Shared Library (vars/rosRelease*.groovy)
├── tools/                           # Python package (jenkinsapi only — zero raw HTTP)
│   ├── buildfarm_tools/
│   │   ├── jenkins_client.py        # Read-only prod & local lab jenkinsapi wrapper
│   │   ├── prod_baseline.py         # Strictly read-only build.ros2.org timing & job profiler
│   │   ├── lab_ctl.py               # Headless bootstrap, quiet-down control, job provisioning
│   │   ├── chaos_runner.py          # Automated S1–S4 wave & controller restart/SIGKILL harness
│   │   ├── farm_storage.py          # Safe reprepro, DinD, registry, and jenkinsapi build pruner
│   │   └── metrics_report.py        # Generates comparison tables & charts for Drive deliverables
│   └── pyproject.toml
└── artifacts/                       # Gitignored local raw metrics, logs, and generated local keys
```

### 8.3 Step-by-Step Execution Plan for Iteration 1
1. **Milestone 1 — Submodules & Python Tooling Skeleton**:
   - Fork `cookbook-ros-buildfarm`, `ros_buildfarm`, and `ros_buildfarm_config` into `KmoM88/*` and register under `submodules/`.
   - Build `tools/buildfarm_tools` with strict read-only safety guards for `build.ros2.org` and collect baseline `lyrical` release metrics from prod (`sourcedeb`/`binarydeb` counts, section timings).
2. **Milestone 2 — Local Headless Docker Compose Lab (Freestyle Baseline)**:
   - Stand up `docker/compose.yaml` (`jenkins`, `agent-amd64`, `repo`, `registry`, `tools`) using `cinc-solo` and `KmoM88/cookbook-ros-buildfarm`.
   - Implement `farm_storage.py` and verify safe `reprepro`, DinD volume/image, and `jenkinsapi` cleanup commands.
   - Provision Freestyle `lyrical` Tier 1A release jobs (`Lsrc_uR__*`, `Lbin_uR64__*`, `Lrel_import-package`) and execute Scenarios **S1–S3** to capture baseline performance and reproduce running/queued job loss under `systemctl restart` and `SIGKILL`.
3. **Milestone 3 — Option A Pipeline Migration & Chaos Validation**:
   - Pin the 4 required Pipeline plugins (`workflow-durable-task-step`, `workflow-basic-steps`, `pipeline-stage-step`, `pipeline-build-step`) + script approvals in `KmoM88/cookbook-ros-buildfarm`.
   - Implement `<flow-definition>` templates in `KmoM88/ros_buildfarm` + `pipeline-library/` (`rosReleaseSourceDeb`, `rosReleaseBinaryDeb`, and Wave Orchestrator).
   - Re-run Scenarios **S1–S3** and verify 100% survival of in-flight builds and queued downstream triggers across graceful restart and `SIGKILL`, plus controller heap/disk parity.
4. **Milestone 4 — Docker Reuse Optimizations & Iteration 1 Deliverable**:
   - Enable Optimization 1 (shared task-generator image) and Optimization 2 (`docker_base_image_override` pre-baked base image) via `registry:5000`, re-run **S1 & S4**, update `docs/tdd.md` with empirical Iteration 1 results, publish the Iteration 1 Metrics Report to Google Drive, and scope Iteration 2 (`ros_core` full closure / Option B / `arm64` / `rolling`).

---

## 9. Risks, Trade-Offs & Mitigations

| Risk | Likelihood | Impact | Mitigation |
| :--- | :--- | :--- | :--- |
| **CPS Pipeline `workflow/*.xml` files increase controller heap or disk I/O** | Medium | High | Use `SURVIVABLE_NONATOMIC` durability hint (avoid per-step `fsync`), keep steps coarse-grained ($\le 4$ `sh` steps per build), use `@NonCPS` helpers where appropriate, and measure GC/heap & per-build disk size directly in Scenario S1. |
| **Script-Security (`RejectedAccessException`) blocks Groovy Shared Library or `reconfigure-jobs`** | High (if unconfigured) | Medium | Load Shared Library as a trusted Global Library via JCasC (`pipeline-groovy-lib` Global Trusted libraries bypass the Groovy sandbox cleanly!) and persist any required method signatures in `cookbook-ros-buildfarm/files/jenkins/groovy-scripts/approved-signatures.groovy`. |
| **Concurrent `binarydeb` completions race on `reprepro` BerkeleyDB locks during `import-package`** | Medium | High | Preserve `Lrel_import-package` bound to single-executor `building_repository` node (`concurrentBuild: false`) triggered via `build(job: 'Lrel_import-package', wait: true)` so Jenkins serializes `reprepro` imports identically to production. |
| **Nested Docker (`DinD`) storage fills host disk during multi-wave testing** | Medium | Medium | Enforce `farm_storage.py` pre-wave watermarks, `docker volume prune -f` for leaked `/var/cache/apt/archives` volumes, `reprepro deleteunreferenced`, and `ccache` max-size caps. |
| **Downstream tools (`build_release_status_page.py`, `trigger_jobs.py`) assume `<project>` job names or console markers** | Low (Option A) / High (Option B) | Medium | Option A keeps exact `Lsrc_*` / `Lbin_*` job names and `# BEGIN SECTION` log markers, maintaining 100% compatibility with status pages and `reconfigure_jobs.groovy.em`. |

---

## 10. Iteration 2 — Scope, Architecture & Optimization Plan

With Iteration 1 empirically validated end-to-end on the 13-package ROS 2 `lyrical` (`ubuntu:resolute:amd64`) Tier 1A slice—achieving `100.0%` in-flight build and wave-cascade survival across both graceful restarts and `SIGKILL` (`S2`/`S3`, vs. `0.0%` in-flight survival in Freestyle), a `+33.0%` full-wave speedup (`1816.3s` vs. `2709.9s`) via pre-baked registry images (`Opts 1 & 2`), flat `154 MiB` post-GC controller heap, and `+60.2 GiB` subsystem-safe warm storage reclamation (`S4`), as detailed in [`docs/reports/iteration1_metrics_report.md`](reports/iteration1_metrics_report.md)—Iteration 2 scales the Pipeline architecture across the full `ros_core` closure and multi-arch builds. Candidate optimizations and expansions deferred beyond Iteration 2 (`BL-01`–`BL-05`) are tracked separately in [`docs/backlog.md`](backlog.md).

### 10.1 Baseline Architecture & Production Hardening Carry-Over

Iteration 2 standardizes on **`option-a-wave-orchestrator-shared-generator-and-base`** (`Lrel_pipeline-trigger-wave` topological wave orchestration, `SURVIVABLE_NONATOMIC` CPS durability, detached executor release prior to `Lrel_import-package`, and shared `task-generator` + `binarydeb-base` images) as its reference baseline, and promotes all three live production-hardening fixes uncovered during Iteration 1 into permanent cookbook and generator defaults:

1. **`pam_systemd` `gpg-agent` Socket Persistence on `repo`**: Enforce `loginctl enable-linger jenkins-agent` in `cookbook-ros-buildfarm/recipes/repo.rb` so `systemd-logind` (`UserStopDelaySec=10s`, `Linger=no` on Ubuntu 24.04) never tears down `/run/user/<uid>/gnupg/S.gpg-agent` mid-`reprepro` `InRelease` signing after short-lived `sshagent` + `rsync` artifact uploads disconnect.
2. **Automatic Legacy Cron Suppression Under `wave-orchestrator`**: Keep `Lrel_trigger-jobs` and `Lrel_trigger-missed-jobs` automatically disabled in `generate_release_maintenance_jobs.py` whenever `orchestration_mode == 'wave-orchestrator'`, preventing `H/15 * * * *` periodic cron sweeps from queuing duplicate or out-of-order binary builds mid-wave.
3. **Ubuntu 24.04 DinD Storage Driver & BuildKit Packaging**: Codify explicit `"storage-driver": "overlay2"` on `/var/lib/docker` alongside `package 'docker-buildx'` in `cookbook-ros-buildfarm` so Ubuntu 24.04 build agents avoid Docker 29.1's `io.containerd.snapshotter.v1` overlay-on-overlay failures and guarantee BuildKit CLI availability.

### 10.2 Dynamic APT-Diff Wave Partitioning & Full `lyrical` `ros_core` Scaling (`amd64` + `arm64`)

1. **Dynamic APT-State Wave Computation**: Upgrade `Lrel_pipeline-trigger-wave` (`rosReleaseWaveOrchestrator`) from static Tier 1A `binaryWaves` arrays to dynamic missing/outdated package wave calculation against live `/var/repos/ubuntu/building` APT state (mirroring `partition_packages` topological diffing in `ros_buildfarm` while preserving idempotent post-restart wave resumption).
2. **Progressive `ros_core` Closure Expansion**: Scale the `lyrical` slice in `KmoM88/ros_buildfarm_config` from the `13`-package Tier 1A spine first to the **`116`-package Tier 1A transitive closure**, and then to the **full `lyrical` `ros_core` closure** (`32` direct `<exec_depend>` packages / `170` transitive build-and-run packages in current `ros2/variants`, excluding `desktop`, GUI, and third-party packages), transitioning from Mode 2 prerequisite fallback toward self-contained Mode 1 local APT closure.
3. **Multi-Architecture Waves (`ubuntu:resolute:arm64`)**: Provision an `agent-arm64` Swarm builder (`BuildKit` + `QEMU`/`binfmt_misc` execution for `release-ubuntu-arm64-build.yaml`), extend `Lrel_prepare-base-images` to publish per-target `amd64` and `arm64` base images, and validate concurrent multi-arch wave fan-out and serialized `reprepro` imports.

### 10.3 Head-to-Head Benchmark: Option A (`wave-orchestrator`) vs. Option B (Consolidated Per-Package Pipeline)

1. **Option B Implementation**: Add consolidated per-package `<flow-definition>` templates and Shared Library entrypoints (`1` Pipeline job per ROS package executing `sourcedeb` → `import-package` → `parallel(binarydeb amd64, binarydeb arm64)` → `import-package` within a single `WorkflowRun`).
2. **Controlled `ros_core`-Scale Comparison**: Benchmark Option B directly against Option A (`wave-orchestrator`) across Scenarios S1–S3 on the `116`–`170` package `amd64` + `arm64` closure, measuring:
   - Total Jenkins job-count and controller `RunMap` / disk reduction (`~50%` single-arch, `~67%` dual-arch) plus `Lrel_reconfigure-jobs` reconfiguration latency.
   - End-to-end wave makespan and intra-package `sourcedeb` → `binarydeb` handoff latency vs. global topological wave barriers.
   - `systemctl restart` / `SIGKILL` recovery behavior, controller JVM heap/GC profile, and compatibility trade-offs with `reprepro --invalidate` and upstream release status pages.

### 10.4 Persistent BuildKit APT Cache Mounts & Public Base-Image Registry Hosting

1. **BuildKit Persistent APT Cache Mounts (`--mount=type=cache`)**: Replace upstream `VOLUME ["/var/cache/apt/archives"]` declarations in `ros_buildfarm` `binarypkg_create_task.Dockerfile.em` and `binarypkg_task.Dockerfile.em` with `RUN --mount=type=cache,target=/var/cache/apt/archives,sharing=locked`. Measure the reduction in per-package `Docker Build #2` `apt-get` download/unpack wall time (currently `49.2s` with Opts 1+2) while eliminating leaked anonymous DinD volumes at the source (`0` leaked volumes without waiting for `farm-storage` pruning).
2. **External OCI Registry Evaluation (`GHCR` vs. `AWS ECR`)**: Because production `build.ros2.org` runs no internal container registry, benchmark publishing and pulling the public-only, zero-secret `task-generator` (`~713 MB`) and `binarydeb-base` (`~712 MB`) images via **GitHub Container Registry (`ghcr.io/ros-infrastructure/*`)** vs. **same-region Amazon ECR**, comparing cold/warm pull throughput, BuildKit `--cache-from` layer reuse, egress cost, and unauthenticated/IAM pull ergonomics for autoscaled EC2 agents.
