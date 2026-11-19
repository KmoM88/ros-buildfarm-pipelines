def call(Map cfg = [:]) {
  if (!cfg.rosdistroName || !cfg.osCodeName || !cfg.targetRepository || !cfg.rosBuildfarmRepoUrl) {
    throw new IllegalArgumentException(
      'rosPrepareBaseImages requires rosdistroName, osCodeName, targetRepository, and rosBuildfarmRepoUrl'
    )
  }
  String distro = cfg.rosdistroName as String
  String osName = (cfg.osName ?: 'ubuntu') as String
  String osCodeName = cfg.osCodeName as String
  String arch = (cfg.arch ?: 'amd64') as String
  String tgImage = (cfg.taskGeneratorImage ?: "registry:5000/ros-buildfarm/task-generator-${distro}-${arch}:${osCodeName}") as String
  String baseImage = (cfg.binarydebBaseImage ?: "registry:5000/ros-buildfarm/binarydeb-base-${distro}-${arch}:${osCodeName}") as String
  String parentImage = resolveParentImage(osName, osCodeName, (cfg.dockerBaseImageOverride ?: '') as String, tgImage, baseImage)
  String nodeLabel = (cfg.nodeLabel ?: 'buildagent') as String
  int timeoutMinutes = (cfg.timeoutMinutes ?: 60) as int
  boolean skipCleanup = (params?.skip_cleanup == true) || (params?.skip_cleanup?.toString() == 'true')

  currentBuild.description = "${distro} ${osCodeName}/${arch}"

  timeout(time: timeoutMinutes, unit: 'MINUTES') {
    node(nodeLabel) {
      try {
        stage('Prepare Base Image Contexts') {
          sh(label: 'Prepare Base Image Contexts', script: buildPrepareContextScript(cfg, parentImage, osName, osCodeName))
        }
        stage('Build & Push Task Generator Image') {
          sh(label: 'Build & Push Task Generator Image', script: buildAndPushScript('task-generator image', 'ctx_task_generator', arch, tgImage))
        }
        stage('Build & Push BinaryDeb Base Image') {
          sh(label: 'Build & Push BinaryDeb Base Image', script: buildAndPushScript('binarydeb-base image', 'ctx_binarydeb_base', arch, baseImage))
        }
      } finally {
        if (!skipCleanup) {
          deleteDir()
        }
      }
    }
  }
}

private String resolveParentImage(String osName, String osCodeName, String override, String tgImage, String baseImage) {
  if (!override || tgImage == override || tgImage.startsWith("${override}:") || baseImage == override || baseImage.startsWith("${override}:")) {
    return "${osName}:${osCodeName}"
  }
  return override.contains(':') ? override : "${override}:${osCodeName}"
}

private String buildPrepareContextScript(Map cfg, String parentImage, String osName, String osCodeName) {
  String url = cfg.rosBuildfarmRepoUrl as String
  String ver = (cfg.rosBuildfarmRepoVersion ?: '') as String
  boolean isSha = ver.length() == 40 && ver.toLowerCase().replaceAll('[0-9a-f]', '').isEmpty()
  String cloneCmd = isSha
    ? "git clone '${url}' \"\$WORKSPACE/ros_buildfarm\" && git -C \"\$WORKSPACE/ros_buildfarm\" checkout '${ver}'"
    : (ver ? "git clone -b '${ver}' '${url}' \"\$WORKSPACE/ros_buildfarm\"" : "git clone '${url}' \"\$WORKSPACE/ros_buildfarm\"")

  List urls = (List) (cfg.repositoryUrls ?: [])
  List keys = (List) (cfg.repositoryKeys ?: [])
  List<String> ctxCmds = [
    'rm -rf "$WORKSPACE/ctx_task_generator" "$WORKSPACE/ctx_binarydeb_base"',
    'mkdir -p "$WORKSPACE/ctx_task_generator/keys" "$WORKSPACE/ctx_task_generator/wrapper_scripts"',
    'mkdir -p "$WORKSPACE/ctx_binarydeb_base/keys" "$WORKSPACE/ctx_binarydeb_base/wrapper_scripts"',
    'cp "$WORKSPACE/ros_buildfarm/ros_buildfarm/wrapper/apt.py" "$WORKSPACE/ros_buildfarm/ros_buildfarm/wrapper/git.py" "$WORKSPACE/ctx_task_generator/wrapper_scripts/"',
    'cp "$WORKSPACE/ros_buildfarm/ros_buildfarm/wrapper/apt.py" "$WORKSPACE/ros_buildfarm/ros_buildfarm/wrapper/git.py" "$WORKSPACE/ctx_binarydeb_base/wrapper_scripts/"',
    ': > "$WORKSPACE/ctx_task_generator/ros-buildfarm.list"',
    ': > "$WORKSPACE/ctx_binarydeb_base/ros-buildfarm.list"',
  ]
  for (int i = 0; i < urls.size(); i++) {
    boolean hasKey = i < keys.size() && keys[i]
    String opt = hasKey ? "signed-by=/etc/apt/keyrings/ros-buildfarm-${i}.asc" : 'trusted=yes'
    if (hasKey) {
      ctxCmds.addAll([
        "cat <<'ROSBF_KEY_EOF_${i}' > \"\$WORKSPACE/ctx_task_generator/keys/ros-buildfarm-${i}.asc\"",
        keys[i] as String,
        "ROSBF_KEY_EOF_${i}",
        "cp \"\$WORKSPACE/ctx_task_generator/keys/ros-buildfarm-${i}.asc\" \"\$WORKSPACE/ctx_binarydeb_base/keys/ros-buildfarm-${i}.asc\"",
      ])
    }
    String debLine = "deb [${opt}] ${urls[i]} ${osCodeName} main"
    ctxCmds.add("echo '${debLine}' >> \"\$WORKSPACE/ctx_task_generator/ros-buildfarm.list\"")
    ctxCmds.add("echo '${debLine}' >> \"\$WORKSPACE/ctx_binarydeb_base/ros-buildfarm.list\"")
    if (urls[i] == cfg.targetRepository) {
      ctxCmds.add("echo 'deb-src [${opt}] ${urls[i]} ${osCodeName} main' >> \"\$WORKSPACE/ctx_task_generator/ros-buildfarm.list\"")
    }
  }
  ctxCmds.addAll([
    'printf \'Package: *\\nPin: origin "repo"\\nPin-Priority: 600\\n\' > "$WORKSPACE/ctx_task_generator/ros-local-repo"',
    'cp "$WORKSPACE/ctx_task_generator/ros-local-repo" "$WORKSPACE/ctx_binarydeb_base/ros-local-repo"',
    renderDockerfileCmd('ctx_task_generator', parentImage, osName, osCodeName, false, 'devscripts dpkg-dev python3-apt python3-catkin-pkg-modules python3-empy python3-rosdistro-modules python3-yaml', 'buildfarm'),
    renderDockerfileCmd('ctx_binarydeb_base', parentImage, osName, osCodeName, true, 'git python3-yaml dh-python ccache apt-src debhelper build-essential cmake', 'root'),
  ])

  return [
    'set -e',
    section('Check free disk space', 'FREE_BYTES=$(df -PB1 "$WORKSPACE" | awk \'NR==2 {print $4}\')', 'if [ "${FREE_BYTES}" -lt 1073741824 ]; then echo "Insufficient free disk space: ${FREE_BYTES}" >&2; exit 1; fi'),
    section('Check docker status', 'docker version', "docker run --rm --network=host ${parentImage} true"),
    section('Clone ros_buildfarm', 'rm -rf "$WORKSPACE/ros_buildfarm"', cloneCmd, 'git -C "$WORKSPACE/ros_buildfarm" --no-pager log -n 1'),
    section('Generate base image contexts', ctxCmds as String[]),
  ].join('\n')
}

private String renderDockerfileCmd(String ctxDir, String parentImage, String osName, String osCodeName, boolean includeBazelRc, String aptPackages, String finalUser) {
  String multiverseCmd = (osName == 'ubuntu')
    ? " && if [ ! -f /etc/apt/sources.list.d/ubuntu.sources ] && [ -f /etc/apt/sources.list ] && ! grep -q multiverse /etc/apt/sources.list; then echo 'deb http://archive.ubuntu.com/ubuntu/ ${osCodeName} multiverse' >> /etc/apt/sources.list; fi"
    : ''
  String bazelCmd = includeBazelRc ? " && echo 'build --jobs=1' >> /etc/bazel.bazelrc" : ''
  return [
    "cat <<'ROSBF_DOCKERFILE_EOF' > \"\$WORKSPACE/${ctxDir}/Dockerfile\"",
    "FROM ${parentImage}",
    'ARG BUILDFARM_UID=1000',
    'VOLUME ["/var/cache/apt/archives"]',
    'ENV DEBIAN_FRONTEND=noninteractive LANG=en_US.UTF-8 TZ=UTC',
    'RUN find /etc/apt -type f \\( -name \'*.list\' -o -name \'*.sources\' \\) -exec sed -i -e \'s|http://archive.ubuntu.com/ubuntu|http://us-central1.gce.archive.ubuntu.com/ubuntu|g\' -e \'s|http://security.ubuntu.com/ubuntu|http://us-central1.gce.archive.ubuntu.com/ubuntu|g\' {} + && printf \'Acquire::ForceIPv4 "true";\\nAcquire::Retries "3";\\nAcquire::http::Timeout "15";\\n\' > /etc/apt/apt.conf.d/99rosbf-fast-mirror',
    'RUN for i in 1 2 3; do apt-get update && apt-get install -q -y locales tzdata ca-certificates gnupg python3 && apt-get clean && break || if [ $i -lt 3 ]; then sleep 5; else false; fi; done' +
      multiverseCmd +
      ' && echo "en_US.UTF-8 UTF-8" >> /etc/locale.gen && locale-gen en_US.UTF-8' +
      bazelCmd +
      ' && if EXISTING_USER=$(id -nu "${BUILDFARM_UID}" 2>/dev/null); then userdel -r "${EXISTING_USER}" 2>/dev/null || true; fi' +
      ' && useradd -u "${BUILDFARM_UID}" -l -m buildfarm',
    'COPY keys/ /etc/apt/keyrings/',
    'COPY ros-buildfarm.list /etc/apt/sources.list.d/ros-buildfarm.list',
    'COPY ros-local-repo /etc/apt/preferences.d/ros-local-repo',
    'COPY wrapper_scripts/ /tmp/wrapper_scripts/',
    "RUN chmod -R a+rX /etc/apt/keyrings /etc/apt/sources.list.d /etc/apt/preferences.d /tmp/wrapper_scripts && python3 -u /tmp/wrapper_scripts/apt.py update-install-clean -q -y ${aptPackages}",
    "USER ${finalUser}",
    'ROSBF_DOCKERFILE_EOF',
  ].join('\n')
}

private String buildAndPushScript(String labelName, String ctxDir, String arch, String imageTag) {
  return [
    'set -e',
    section(
      "Build ${labelName}",
      'AGENT_UID=$(id -u)',
      "DOCKER_BUILDKIT=1 docker build --network=host --force-rm --platform=linux/${arch} --build-arg BUILDFARM_UID=\${AGENT_UID} --build-arg BUILDKIT_INLINE_CACHE=1 -t '${imageTag}' \"\$WORKSPACE/${ctxDir}\""
    ),
    section("Push ${labelName}", "docker push '${imageTag}'"),
  ].join('\n')
}

private String section(String name, String... cmds) {
  return (["echo \"# BEGIN SECTION: ${name}\""] + (cmds as List<String>) + ['echo "# END SECTION"']).join('\n')
}
