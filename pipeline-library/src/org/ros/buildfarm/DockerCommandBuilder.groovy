package org.ros.buildfarm

class DockerCommandBuilder implements Serializable {
  private static final long serialVersionUID = 1L
  private static final String CCACHE_DIR = '${HOME:-/home/jenkins-agent}/.ccache'

  static void validateDockerMode(String mode) {
    if (!(mode in ['baseline', 'shared-generator', 'shared-generator-and-base', 'buildkit-apt-cache', 'ephemeral-run', 'ament-base'])) {
      throw new IllegalArgumentException("Unsupported dockerMode: ${mode}")
    }
  }

  static String resolveCheckImage(Map cfg, boolean isBinary = false) {
    String mode = validatedMode(cfg)
    String base = (isBinary && isPrebakedBaseMode(mode))
      ? resolveBinaryBaseImage(cfg)
      : ((isBinary && cfg.dockerBaseImageOverride && mode == 'baseline') ? (cfg.dockerBaseImageOverride as String) : ((cfg.osName ?: 'ubuntu') as String))
    return "${base}:${cfg.osCodeName ?: 'resolute'}"
  }

  static String buildPrepareWorkspaceScript(Map cfg, boolean isBinary = false) {
    String mode = validatedMode(cfg)
    String checkImage = resolveCheckImage(cfg, isBinary)
    List<String> checkCmds = (isBinary && mode == 'ament-base')
      ? ["docker pull \"${checkImage}\"", "docker run --rm --network=host ${checkImage} true"]
      : ["docker run --rm --network=host ${checkImage} true"]
    String url = cfg.rosBuildfarmRepoUrl as String
    String ver = (cfg.rosBuildfarmRepoVersion ?: '') as String
    boolean isSha = ver.length() == 40 && ver.toLowerCase().replaceAll('[0-9a-f]', '').isEmpty()
    String cloneCmd = isSha
      ? "git clone '${url}' \"\$WORKSPACE/ros_buildfarm\" && git -C \"\$WORKSPACE/ros_buildfarm\" checkout '${ver}'"
      : (ver ? "git clone -b '${ver}' '${url}' \"\$WORKSPACE/ros_buildfarm\"" : "git clone '${url}' \"\$WORKSPACE/ros_buildfarm\"")
    List<String> keyCmds = ['rm -rf "$WORKSPACE/keys" && mkdir -p "$WORKSPACE/keys"']
    List keys = (List) (cfg.repositoryKeys ?: [])
    for (int i = 0; i < keys.size(); i++) {
      keyCmds.addAll(["cat <<'ROSBF_KEY_EOF_${i}' > \"\$WORKSPACE/keys/${i}.asc\"", (keys[i] ?: '') as String, "ROSBF_KEY_EOF_${i}"])
    }
    return [
      'set -e',
      section('Check free disk space', 'FREE_BYTES=$(df -PB1 "$WORKSPACE" | awk \'NR==2 {print $4}\')', 'if [ "${FREE_BYTES}" -lt 1073741824 ]; then echo "Insufficient free disk space: ${FREE_BYTES}" >&2; exit 1; fi'),
      section('cpu info', 'lscpu || true'),
      section('docker version', 'docker version'),
      section('docker info', 'docker info'),
      section('Check docker status', checkCmds as String[]),
      section('Clone ros_buildfarm', 'rm -rf "$WORKSPACE/ros_buildfarm"', cloneCmd, 'git -C "$WORKSPACE/ros_buildfarm" --no-pager log -n 1', 'rm -rf "$WORKSPACE/ros_buildfarm/.git" "$WORKSPACE/ros_buildfarm/doc"'),
      section('Write PGP repository keys', keyCmds as String[]),
    ].join('\n')
  }

  static String buildSourceDebScript(Map cfg, boolean skipCleanup) {
    String mode = validatedMode(cfg)
    String tag = "sourcedeb.${cfg.rosdistroName}_${cfg.osName}_${cfg.osCodeName}_${cfg.pkgName}"
    String sshArgs = cfg.gitSshCredentialId ? ' -v "${HOME:-/home/jenkins-agent}/.ssh/known_hosts:/etc/ssh/ssh_known_hosts:ro" -v "$SSH_AUTH_SOCK:/tmp/ssh_auth_sock" -e SSH_AUTH_SOCK=/tmp/ssh_auth_sock' : ''
    List<String> blocks = [
      'set -e',
      'rm -rf "$WORKSPACE/docker_sourcedeb" "$WORKSPACE/.pkg_version" && mkdir -p "$WORKSPACE/docker_sourcedeb"',
      startReaper('docker_sourcedeb'),
      section('Generate Dockerfile - sourcedeb task', 'export TZ="UTC" PYTHONPATH="$WORKSPACE/ros_buildfarm:${PYTHONPATH:-}"', "python3 -u \"\$WORKSPACE/ros_buildfarm/scripts/release/run_sourcedeb_job.py\" --rosdistro-index-url '${cfg.rosdistroIndexUrl}' '${cfg.rosdistroName}' '${cfg.pkgName}' '${cfg.osName}' '${cfg.osCodeName}' ${buildHostRepoArgs(cfg)} --source-dir \"\$WORKSPACE/sourcedeb/source\" --dockerfile-dir \"\$WORKSPACE/docker_sourcedeb\""),
      section('Build Dockerfile - generate sourcedeb', 'cd "$WORKSPACE/docker_sourcedeb"', 'python3 -u "$WORKSPACE/ros_buildfarm/scripts/misc/docker_pull_baseimage.py"', dockerBuildCmd(mode, cfg.arch as String, tag)),
      section('Run Dockerfile - generate sourcedeb', 'rm -rf "$WORKSPACE/sourcedeb" && mkdir -p "$WORKSPACE/sourcedeb/source"', 'export PODMAN_USERNS=keep-id', "docker run --rm --network=host --cidfile=\"\$WORKSPACE/docker_sourcedeb/docker.cid\" -v \"\$WORKSPACE/ros_buildfarm:/tmp/ros_buildfarm:ro\" -v \"\$WORKSPACE/sourcedeb:/tmp/sourcedeb\"${sshArgs} ${tag}"),
      'awk \'/^Version:/ {print $2; exit}\' "$WORKSPACE"/sourcedeb/*_source.changes > "$WORKSPACE/.pkg_version"',
    ]
    appendCleanup(blocks, skipCleanup, mode, tag, 'rm -rf "$WORKSPACE/sourcedeb/source"')
    return blocks.join('\n')
  }

  static String buildBinaryTaskGenScript(Map cfg) {
    String mode = validatedMode(cfg)
    List<String> envVars = validatedEnvVars(cfg)
    String envArg = envVars ? " --env-vars ${envVars.join(' ')}" : ''
    String skipTestsArg = cfg.skipTests ? ' --skip-tests' : ''
    String ccacheMount = cfg.sharedCcache ? " -v \"${CCACHE_DIR}:/home/buildfarm/.ccache\"" : ''
    String baseOverride = isPrebakedBaseMode(mode) ? resolveBinaryBaseImage(cfg) : ((mode == 'baseline' && cfg.dockerBaseImageOverride) ? (cfg.dockerBaseImageOverride as String) : '')
    String overrideArgs = (baseOverride ? " --docker-base-image-override \"${baseOverride}\"" : '') + ((isPrebakedBaseMode(mode) && cfg.prebakedBaseImage != false) ? ' --prebaked-base-image' : '')
    String cacheArg = (mode == 'buildkit-apt-cache' || (mode == 'ament-base' && cfg.amentBaseExecution == 'buildkit-apt-cache')) ? ' --buildkit-apt-cache' : ''
    List<String> blocks = [
      'set -e',
      'rm -rf "$WORKSPACE/docker_generating_docker" "$WORKSPACE/.pkg_version" && mkdir -p "$WORKSPACE/docker_generating_docker"',
      'if [ -d "$WORKSPACE/binarydeb" ]; then chmod -R u+w "$WORKSPACE/binarydeb"; fi',
      'rm -rf "$WORKSPACE/binarydeb" "$WORKSPACE/docker_build_binarydeb" && mkdir -p "$WORKSPACE/binarydeb" "$WORKSPACE/docker_build_binarydeb"',
    ] + (cfg.sharedCcache ? ["mkdir -p \"${CCACHE_DIR}\""] : []) + [startReaper('docker_generating_docker')]
    if (mode == 'baseline') {
      String tag = "binarydeb_task_generation.${cfg.rosdistroName}_${cfg.osName}_${cfg.osCodeName}_${cfg.arch}_${cfg.pkgName}"
      String tsArg = (cfg.appendTimestamp != false) ? ' --append-timestamp' : ''
      blocks.addAll([
        section('Generate Dockerfile - binarydeb task', 'export TZ="UTC" PYTHONPATH="$WORKSPACE/ros_buildfarm:${PYTHONPATH:-}"', "python3 -u \"\$WORKSPACE/ros_buildfarm/scripts/release/run_binarydeb_job.py\" --rosdistro-index-url '${cfg.rosdistroIndexUrl}' '${cfg.rosdistroName}' '${cfg.pkgName}' '${cfg.osName}' '${cfg.osCodeName}' '${cfg.arch}' ${buildHostRepoArgs(cfg)} --target-repository '${cfg.targetRepository}' --binarypkg-dir /tmp/binarydeb --dockerfile-dir \"\$WORKSPACE/docker_generating_docker\"${envArg}${tsArg}${skipTestsArg}${overrideArgs}"),
        section('Build Dockerfile - binarydeb task', 'cd "$WORKSPACE/docker_generating_docker"', 'python3 -u "$WORKSPACE/ros_buildfarm/scripts/misc/docker_pull_baseimage.py"', dockerBuildCmd('baseline', cfg.arch as String, tag)),
        section('Run Dockerfile - binarydeb task', 'export PODMAN_USERNS=keep-id', "docker run --rm --network=host --cidfile=\"\$WORKSPACE/docker_generating_docker/docker.cid\" -v \"\$WORKSPACE/ros_buildfarm:/tmp/ros_buildfarm:ro\" -v \"\$WORKSPACE/binarydeb:/tmp/binarydeb\" -v \"\$WORKSPACE/docker_build_binarydeb:/tmp/docker_build_binarydeb\"${ccacheMount} ${tag}"),
      ])
      return blocks.join('\n')
    }
    String tgImage = cfg.taskGeneratorImage ?: "registry:5000/ros-buildfarm/task-generator-${cfg.rosdistroName}-${cfg.arch}:${cfg.osCodeName}"
    List urls = (List) (cfg.repositoryUrls ?: [])
    List keys = (List) (cfg.repositoryKeys ?: [])
    List<String> containerKeys = []
    blocks.addAll(['cat <<\'ROSBF_TASKGEN_EOF\' > "$WORKSPACE/docker_generating_docker/entrypoint.sh"', '#!/bin/sh', 'set -e', 'mkdir -p /etc/apt/keyrings /etc/apt/preferences.d && rm -f /etc/apt/sources.list.d/buildfarm.list /etc/apt/sources.list.d/ros-buildfarm.list'])
    for (int i = 0; i < urls.size(); i++) {
      String kp = "/etc/apt/keyrings/ros-buildfarm-${i}.asc"
      containerKeys.add(kp)
      boolean hasKey = i < keys.size() && keys[i]
      String opt = hasKey ? "signed-by=${kp}" : 'trusted=yes'
      blocks.add(hasKey ? "cp /tmp/keys/${i}.asc ${kp} && chmod 644 ${kp}" : "touch ${kp}")
      blocks.add("echo 'deb [${opt}] ${urls[i]} ${cfg.osCodeName} main' >> /etc/apt/sources.list.d/buildfarm.list")
      if (urls[i] == cfg.targetRepository) {
        blocks.add("echo 'deb-src [${opt}] ${urls[i]} ${cfg.osCodeName} main' >> /etc/apt/sources.list.d/buildfarm.list")
      }
    }
    String pyPrefix = 'PYTHONPATH=/tmp/ros_buildfarm:${PYTHONPATH:-} python3 -u /tmp/ros_buildfarm/scripts/release'
    List<String> userCmds = ["${pyPrefix}/get_sourcedeb.py --rosdistro-index-url \"${cfg.rosdistroIndexUrl}\" \"${cfg.rosdistroName}\" \"${cfg.pkgName}\" --sourcepkg-dir /tmp/binarydeb"]
    if (cfg.appendTimestamp != false) {
      userCmds.add("${pyPrefix}/append_build_timestamp.py \"${cfg.rosdistroName}\" \"${cfg.pkgName}\" --sourcepkg-dir /tmp/binarydeb")
    }
    userCmds.add("${pyPrefix}/create_binarydeb_task_generator.py --rosdistro-index-url \"${cfg.rosdistroIndexUrl}\" \"${cfg.rosdistroName}\" \"${cfg.pkgName}\" \"${cfg.osName}\" \"${cfg.osCodeName}\" \"${cfg.arch}\" --distribution-repository-urls ${urls.join(' ')} --distribution-repository-key-files ${containerKeys.join(' ')} --binarypkg-dir /tmp/binarydeb${envArg} --dockerfile-dir /tmp/docker_build_binarydeb${skipTestsArg}${overrideArgs}${cacheArg}")
    blocks.addAll([
      'printf \'Package: *\\nPin: origin "repo"\\nPin-Priority: 600\\n\' > /etc/apt/preferences.d/ros-local-repo',
      'if [ -f /tmp/wrapper_scripts/apt.py ]; then python3 -u /tmp/wrapper_scripts/apt.py update; else apt-get update; fi',
      'exec runuser -u buildfarm -- sh -c ' + shellQuote(userCmds.join(' && ')),
      'ROSBF_TASKGEN_EOF',
      'chmod +x "$WORKSPACE/docker_generating_docker/entrypoint.sh"',
      section('Run Dockerfile - binarydeb task', "docker image inspect ${tgImage} >/dev/null 2>&1 || docker pull ${tgImage}", 'export PODMAN_USERNS=keep-id', "docker run --rm --network=host --user 0 --cidfile=\"\$WORKSPACE/docker_generating_docker/docker.cid\" -v \"\$WORKSPACE/keys:/tmp/keys:ro\" -v \"\$WORKSPACE/ros_buildfarm:/tmp/ros_buildfarm:ro\" -v \"\$WORKSPACE/binarydeb:/tmp/binarydeb\" -v \"\$WORKSPACE/docker_build_binarydeb:/tmp/docker_build_binarydeb\" -v \"\$WORKSPACE/docker_generating_docker:/tmp/docker_generating_docker:ro\"${ccacheMount} --entrypoint sh ${tgImage} /tmp/docker_generating_docker/entrypoint.sh"),
    ])
    return blocks.join('\n')
  }

  static String buildBinaryCompileScript(Map cfg, boolean skipCleanup) {
    String mode = validatedMode(cfg)
    List<String> envVars = validatedEnvVars(cfg)
    String ccacheMount = cfg.sharedCcache ? " -v \"${CCACHE_DIR}:/home/buildfarm/.ccache\"" : ''
    String compileImage = "${resolveBinaryBaseImage(cfg)}:${cfg.osCodeName}"
    if (mode == 'ephemeral-run' || (mode == 'ament-base' && (cfg.amentBaseExecution ?: 'ephemeral-run') == 'ephemeral-run')) {
      String aptCacheDir = '${HOME:-/home/jenkins-agent}/.cache/ros-buildfarm-apt/' + "${cfg.osCodeName}-${cfg.arch}/archives"
      String skipTestsArg = cfg.skipTests ? ' --skip-tests' : ''
      String envFlags = ''
      for (int i = 0; i < envVars.size(); i++) { envFlags += " -e ${envVars[i]}" }
      List<String> repoCmds = ['mkdir -p /etc/apt/keyrings /etc/apt/preferences.d && rm -f /etc/apt/sources.list.d/buildfarm.list /etc/apt/sources.list.d/ros-buildfarm.list']
      List urls = (List) (cfg.repositoryUrls ?: [])
      List keys = (List) (cfg.repositoryKeys ?: [])
      for (int i = 0; i < urls.size(); i++) {
        String kp = "/etc/apt/keyrings/ros-buildfarm-${i}.asc"
        boolean hasKey = i < keys.size() && keys[i]
        repoCmds.add(hasKey ? "cp /tmp/keys/${i}.asc ${kp} && chmod 644 ${kp}" : "touch ${kp}")
        repoCmds.add("echo 'deb [${hasKey ? ('signed-by=' + kp) : 'trusted=yes'}] ${urls[i]} ${cfg.osCodeName} main' >> /etc/apt/sources.list.d/buildfarm.list")
      }
      List<String> installCmds = [
        'case "${BUILDFARM_UID}" in \'\'|*[!0-9]*) echo "Invalid BUILDFARM_UID: ${BUILDFARM_UID}" >&2; exit 1 ;; esac',
        'if [ "$(id -u buildfarm 2>/dev/null)" != "${BUILDFARM_UID}" ]; then if EXISTING_USER=$(id -nu "${BUILDFARM_UID}" 2>/dev/null) && [ "${EXISTING_USER}" != "buildfarm" ]; then userdel -r "${EXISTING_USER}" 2>/dev/null || true; fi; usermod -u "${BUILDFARM_UID}" buildfarm; chown -R "${BUILDFARM_UID}" /home/buildfarm; fi',
      ] + repoCmds + [
        'printf \'Package: *\\nPin: origin "repo"\\nPin-Priority: 600\\n\' > /etc/apt/preferences.d/ros-local-repo',
        'rm -f /etc/apt/apt.conf.d/docker-clean',
        'printf \'Binary::apt::APT::Keep-Downloaded-Packages "true";\\nAPT::Keep-Downloaded-Packages "true";\\n\' > /etc/apt/apt.conf.d/keep-cache',
        'mkdir -p /var/cache/apt/archives/partial',
        'flock --timeout 600 /var/cache/apt/archives/.rosbf-apt-cache.lock xargs -r -d \'\\n\' -a /tmp/docker_build_binarydeb/build_depends.txt python3 -u /tmp/ros_buildfarm/ros_buildfarm/wrapper/apt.py update-install -q -y -o Debug::pkgProblemResolver=yes',
      ]
      List<String> epBlocks = [
        'set -e',
        'rm -f "$WORKSPACE/docker_build_binarydeb/docker.cid"',
        "mkdir -p \"${aptCacheDir}\"" + (cfg.sharedCcache ? " \"${CCACHE_DIR}\"" : ''),
        startReaper('docker_build_binarydeb'),
        'cat <<\'ROSBF_EPHEMERAL_EOF\' > "$WORKSPACE/docker_build_binarydeb/ephemeral_entrypoint.sh"',
        '#!/bin/sh',
        'set -e',
        section('install binarydeb build-depends', installCmds as String[]),
        section('Run Dockerfile - build binarydeb', "runuser -u buildfarm -- env HOME=/home/buildfarm USER=buildfarm LOGNAME=buildfarm PYTHONPATH=\"/tmp/ros_buildfarm:\${PYTHONPATH:-}\" PATH=\"/usr/lib/ccache:\${PATH}\" python3 -u /tmp/ros_buildfarm/scripts/release/build_binarydeb.py \"${cfg.rosdistroName}\" \"${cfg.pkgName}\" --sourcepkg-dir /tmp/binarydeb${skipTestsArg}"),
        'ROSBF_EPHEMERAL_EOF',
        'chmod +x "$WORKSPACE/docker_build_binarydeb/ephemeral_entrypoint.sh"',
        'AGENT_UID=$(id -u)',
      ] + (mode == 'ament-base' ? ["docker pull \"${compileImage}\""] : []) + [
        "docker run --rm --network=host --user 0 --cidfile=\"\$WORKSPACE/docker_build_binarydeb/docker.cid\" -e BUILDFARM_UID=\"\${AGENT_UID}\" -e DEBIAN_FRONTEND=noninteractive${envFlags} -v \"\$WORKSPACE/keys:/tmp/keys:ro\" -v \"\$WORKSPACE/ros_buildfarm:/tmp/ros_buildfarm:ro\" -v \"\$WORKSPACE/binarydeb:/tmp/binarydeb\" -v \"\$WORKSPACE/docker_build_binarydeb:/tmp/docker_build_binarydeb:ro\" -v \"${aptCacheDir}:/var/cache/apt/archives\"${ccacheMount} --entrypoint sh \"${compileImage}\" /tmp/docker_build_binarydeb/ephemeral_entrypoint.sh",
        'awk \'/^Version:/ {print $2; exit}\' "$WORKSPACE"/binarydeb/*.changes > "$WORKSPACE/.pkg_version"',
      ]
      if (!skipCleanup) {
        epBlocks.add(section('Clean up to save disk space on agents', 'chmod -R u+w "$WORKSPACE/binarydeb"', 'rm -rf "$WORKSPACE"/binarydeb/*/*'))
      }
      return epBlocks.join('\n')
    }
    String tag = "binarydeb_build.${cfg.rosdistroName}_${cfg.osName}_${cfg.osCodeName}_${cfg.arch}_${cfg.pkgName}"
    String cacheFrom = isPrebakedBaseMode(mode) ? compileImage : ''
    List<String> buildCmds = ['cd "$WORKSPACE/docker_build_binarydeb"'] + (mode == 'ament-base' ? ["docker pull \"${compileImage}\""] : []) + ['python3 -u "$WORKSPACE/ros_buildfarm/scripts/misc/docker_pull_baseimage.py"', dockerBuildCmd(mode, cfg.arch as String, tag, cacheFrom)]
    List<String> runCmds = cfg.sharedCcache ? ["mkdir -p \"${CCACHE_DIR}\""] : []
    runCmds.addAll(['export PODMAN_USERNS=keep-id', "docker run --rm --network=host --cidfile=\"\$WORKSPACE/docker_build_binarydeb/docker.cid\" -e=HOME=/home/buildfarm -v \"\$WORKSPACE/ros_buildfarm:/tmp/ros_buildfarm:ro\" -v \"\$WORKSPACE/binarydeb:/tmp/binarydeb\"${ccacheMount} ${tag}"])
    List<String> blocks = [
      'set -e',
      'rm -f "$WORKSPACE/docker_build_binarydeb/docker.cid"',
      startReaper('docker_build_binarydeb'),
      section('Build Dockerfile - build binarydeb', buildCmds as String[]),
      section('Run Dockerfile - build binarydeb', runCmds as String[]),
      'awk \'/^Version:/ {print $2; exit}\' "$WORKSPACE"/binarydeb/*.changes > "$WORKSPACE/.pkg_version"',
    ]
    appendCleanup(blocks, skipCleanup, mode, tag, 'chmod -R u+w "$WORKSPACE/binarydeb"', 'rm -rf "$WORKSPACE"/binarydeb/*/*')
    return blocks.join('\n')
  }

  static String buildRsyncUploadScript(Map cfg, String remoteSubdir, String artifactDir) {
    String host = (cfg.uploadHost ?: 'repo') as String
    String dest = "/var/repos/ubuntu/building/queue/${remoteSubdir}"
    String checkCmd = (artifactDir == 'sourcedeb') ? 'ls "$WORKSPACE"/sourcedeb/*.dsc "$WORKSPACE"/sourcedeb/*_source.changes >/dev/null' : 'ls "$WORKSPACE"/binarydeb/*.changes "$WORKSPACE"/binarydeb/*.deb >/dev/null'
    String includes = (artifactDir == 'sourcedeb') ? "--include='*.dsc' --include='*.debian.tar.*' --include='*.orig.tar.*' --include='*_source.buildinfo' --include='*.changes' --exclude='*'" : "--include='*.changes' --include='*.deb' --include='*.ddeb' --exclude='*'"
    return "set -e\n" + section('Upload artifacts', checkCmd, "ssh -o StrictHostKeyChecking=accept-new \"jenkins-agent@${host}\" \"mkdir -p '${dest}'\"", "rsync -av --chmod=F644,D755 -e \"ssh -o StrictHostKeyChecking=accept-new\" ${includes} \"\$WORKSPACE/${artifactDir}/\" \"jenkins-agent@${host}:${dest}/\"")
  }

  private static boolean isPrebakedBaseMode(String mode) {
    return mode in ['shared-generator-and-base', 'buildkit-apt-cache', 'ephemeral-run', 'ament-base']
  }
  private static String shellQuote(String s) {
    return "'" + s.replace("'", "'\"'\"'") + "'"
  }
  private static List<String> validatedEnvVars(Map cfg) {
    List raw = (List) (cfg.envVars ?: [])
    List<String> quoted = []
    for (int i = 0; i < raw.size(); i++) {
      String entry = (raw[i] ?: '') as String
      if (!entry.matches('^[A-Za-z_][A-Za-z0-9_]*=[\\s\\S]*')) {
        throw new IllegalArgumentException("Invalid envVars entry: ${entry}")
      }
      quoted.add(shellQuote(entry))
    }
    return quoted
  }
  private static String validatedMode(Map cfg) {
    String mode = (cfg.dockerMode ?: 'baseline') as String
    validateDockerMode(mode)
    return mode
  }
  private static void appendCleanup(List<String> blocks, boolean skipCleanup, String mode, String tag, String... rmCmds) {
    if (!skipCleanup) {
      if (mode != 'baseline') { blocks.add("docker image rm -f ${tag} || true") }
      blocks.add(section('Clean up to save disk space on agents', rmCmds))
    }
  }
  private static String dockerBuildCmd(String mode, String arch, String tag, String cacheFrom = '') {
    String pfx = (mode == 'baseline') ? '' : 'DOCKER_BUILDKIT=1 '
    String flags = (mode == 'baseline') ? '' : (' --build-arg BUILDKIT_INLINE_CACHE=1' + (cacheFrom ? " --cache-from=${cacheFrom}" : ''))
    return "${pfx}docker build --network=host --force-rm --platform=linux/${arch}${flags} -t ${tag} ."
  }
  private static String resolveBinaryBaseImage(Map cfg) {
    return (cfg.dockerBaseImageOverride ?: "registry:5000/ros-buildfarm/binarydeb-base-${cfg.rosdistroName}-${cfg.arch}") as String
  }
  private static String section(String name, String... cmds) {
    return (["echo \"# BEGIN SECTION: ${name}\""] + (cmds as List<String>) + ['echo "# END SECTION"']).join('\n')
  }
  private static String startReaper(String dirName) {
    return "python3 -u \"\$WORKSPACE/ros_buildfarm/scripts/subprocess_reaper.py\" \$\$ --cid-file \"\$WORKSPACE/${dirName}/docker.cid\" > \"\$WORKSPACE/${dirName}/subprocess_reaper.log\" 2>&1 &\nsleep 1"
  }
  private static String buildHostRepoArgs(Map cfg) {
    List urls = (List) (cfg.repositoryUrls ?: [])
    List<String> keyFiles = []
    for (int i = 0; i < urls.size(); i++) {
      keyFiles.add("\"\$WORKSPACE/keys/${i}.asc\"")
    }
    return urls ? "--distribution-repository-urls ${urls.join(' ')} --distribution-repository-key-files ${keyFiles.join(' ')}" : ''
  }
}
