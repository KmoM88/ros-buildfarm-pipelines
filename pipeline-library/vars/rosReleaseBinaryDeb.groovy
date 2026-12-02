import org.ros.buildfarm.DockerCommandBuilder
import org.ros.buildfarm.UpstreamVerifier

def call(Map cfg = [:]) {
  DockerCommandBuilder.validateDockerMode((cfg.dockerMode ?: 'baseline') as String)
  String orchestrationMode = (cfg.orchestrationMode ?: 'reverse-trigger') as String
  if (!(orchestrationMode in ['reverse-trigger', 'wave-orchestrator'])) {
    throw new IllegalArgumentException("Unsupported orchestrationMode: ${orchestrationMode}")
  }
  String uploadMode = (cfg.uploadMode ?: 'sshagent') as String
  if (!(uploadMode in ['sshagent', 'publish-over-ssh'])) {
    throw new IllegalArgumentException("Unsupported uploadMode: ${uploadMode}")
  }
  String debianPkgName = (cfg.debianPkgName ?: cfg.debianPackageName ?: '') as String
  if (!cfg.pkgName || !debianPkgName || !cfg.osCodeName || !cfg.targetRepository || !cfg.importPackageJobName) {
    throw new IllegalArgumentException(
      'rosReleaseBinaryDeb requires pkgName, debianPkgName, osCodeName, targetRepository, and importPackageJobName'
    )
  }
  if (uploadMode == 'sshagent' && !cfg.credentialId) {
    throw new IllegalArgumentException(
      'rosReleaseBinaryDeb requires credentialId when uploadMode is sshagent'
    )
  }
  boolean skipCleanup = (params?.skip_cleanup == true) || (params?.skip_cleanup?.toString() == 'true')
  String nodeLabel = (cfg.nodeLabel ?: 'buildagent') as String
  int timeoutMinutes = (cfg.timeoutMinutes ?: 90) as int
  String remoteSubdir = ''

  if (orchestrationMode == 'reverse-trigger') {
    boolean upstreamAborted = false
    stage('Verify Upstreams') {
      String upstreamReport = UpstreamVerifier.verifyRecursiveUpstreams(currentBuild)
      echo upstreamReport
      if (upstreamReport.contains('-> aborting build')) {
        currentBuild.result = 'ABORTED'
        upstreamAborted = true
      }
    }
    if (upstreamAborted) {
      return
    }
  }

  timeout(time: timeoutMinutes, unit: 'MINUTES') {
    for (int nodeAttempt = 0; nodeAttempt < 2; nodeAttempt++) {
    boolean enteredNode = false
    try {
    node(nodeLabel) {
      enteredNode = true
      try {
        remoteSubdir = "${cfg.osCodeName}/${env.JOB_NAME}__${env.BUILD_NUMBER}"
        stage('Prepare Workspace') {
          sh(label: 'Prepare Workspace', script: DockerCommandBuilder.buildPrepareWorkspaceScript(cfg, true))
        }
        stage('Generate BinaryDeb Task') {
          sh(label: 'Generate BinaryDeb Task', script: DockerCommandBuilder.buildBinaryTaskGenScript(cfg))
        }
        stage('Build BinaryDeb') {
          sh(label: 'Build BinaryDeb', script: DockerCommandBuilder.buildBinaryCompileScript(cfg, skipCleanup))
          if (fileExists('.pkg_version')) {
            String pkgVersion = readFile('.pkg_version').trim()
            if (pkgVersion) {
              currentBuild.description = pkgVersion
            }
          }
        }
        stage('Upload Artifacts') {
          retry(3) {
            if (uploadMode == 'publish-over-ssh') {
              String binaryGlob = cfg.binarydebFiles ? (cfg.binarydebFiles as List).join(', ') : 'binarydeb/*.changes, binarydeb/*.deb, binarydeb/*.ddeb'
              echo '# BEGIN SECTION: Upload artifacts'
              sshPublisher(
                failOnError: true,
                continueOnError: false,
                publishers: [
                  sshPublisherDesc(
                    configName: (cfg.sshConfigName ?: 'repo') as String,
                    transfers: [
                      sshTransfer(
                        sourceFiles: binaryGlob,
                        removePrefix: 'binarydeb',
                        remoteDirectory: remoteSubdir,
                        patternSeparator: '[, ]+'
                      )
                    ]
                  )
                ]
              )
              echo '# END SECTION'
            } else {
              sshagent(credentials: [cfg.credentialId as String]) {
                sh(
                  label: 'Upload Artifacts',
                  script: DockerCommandBuilder.buildRsyncUploadScript(cfg, remoteSubdir, 'binarydeb')
                )
              }
            }
          }
        }
      } finally {
        if (!skipCleanup) {
          deleteDir()
        }
      }
    }
    break
    } catch (Throwable err) {
      if (enteredNode || nodeAttempt == 1) {
        throw err
      }
      echo "Re-requesting node(${nodeLabel}) after pre-allocation queue interruption: ${err}"
    }
    }
    stage('Import Package') {
      build(
        job: cfg.importPackageJobName as String,
        parameters: [
          string(name: 'subfolder', value: remoteSubdir),
          string(name: 'debian_package_name', value: debianPkgName),
        ],
        quietPeriod: 0,
        wait: true,
        propagate: true
      )
    }
    List childProjects = (List) (cfg.childProjects ?: [])
    if (cfg.triggerSyncOnComplete != false && !childProjects.isEmpty()) {
      stage('Trigger Downstream Sync') {
        for (int i = 0; i < childProjects.size(); i++) {
          build(job: childProjects[i] as String, wait: false, propagate: false)
        }
      }
    }
  }
}
