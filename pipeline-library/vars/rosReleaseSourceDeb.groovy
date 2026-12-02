import org.ros.buildfarm.DockerCommandBuilder

def call(Map cfg = [:]) {
  DockerCommandBuilder.validateDockerMode((cfg.dockerMode ?: 'baseline') as String)
  String uploadMode = (cfg.uploadMode ?: 'sshagent') as String
  if (!(uploadMode in ['sshagent', 'publish-over-ssh'])) {
    throw new IllegalArgumentException("Unsupported uploadMode: ${uploadMode}")
  }
  String debianPkgName = (cfg.debianPkgName ?: cfg.debianPackageName ?: '') as String
  if (!cfg.pkgName || !debianPkgName || !cfg.osCodeName || !cfg.importPackageJobName) {
    throw new IllegalArgumentException(
      'rosReleaseSourceDeb requires pkgName, debianPkgName, osCodeName, and importPackageJobName'
    )
  }
  if (uploadMode == 'sshagent' && !cfg.credentialId) {
    throw new IllegalArgumentException(
      'rosReleaseSourceDeb requires credentialId when uploadMode is sshagent'
    )
  }
  boolean skipCleanup = (params?.skip_cleanup == true) || (params?.skip_cleanup?.toString() == 'true')
  String nodeLabel = (cfg.nodeLabel ?: 'buildagent') as String
  int timeoutMinutes = (cfg.timeoutMinutes ?: 90) as int
  String remoteSubdir = ''

  timeout(time: timeoutMinutes, unit: 'MINUTES') {
    for (int nodeAttempt = 0; nodeAttempt < 2; nodeAttempt++) {
    boolean enteredNode = false
    try {
    node(nodeLabel) {
      enteredNode = true
      try {
        remoteSubdir = "${cfg.osCodeName}/${env.JOB_NAME}__${env.BUILD_NUMBER}"
        stage('Prepare Workspace') {
          sh(label: 'Prepare Workspace', script: DockerCommandBuilder.buildPrepareWorkspaceScript(cfg, false))
        }
        stage('Build SourceDeb') {
          Closure execSourceDeb = {
            sh(label: 'Build SourceDeb', script: DockerCommandBuilder.buildSourceDebScript(cfg, skipCleanup))
          }
          if (cfg.gitSshCredentialId) {
            sshagent(credentials: [cfg.gitSshCredentialId as String]) {
              execSourceDeb()
            }
          } else {
            execSourceDeb()
          }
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
              String sourceGlob = cfg.sourcedebFiles ? (cfg.sourcedebFiles as List).join(', ') : 'sourcedeb/*.debian.tar.gz, sourcedeb/*.debian.tar.xz, sourcedeb/*.dsc, sourcedeb/*.orig.tar.gz, sourcedeb/*_source.buildinfo, sourcedeb/*_source.changes'
              echo '# BEGIN SECTION: Upload artifacts'
              sshPublisher(
                failOnError: true,
                continueOnError: false,
                publishers: [
                  sshPublisherDesc(
                    configName: (cfg.sshConfigName ?: 'repo') as String,
                    transfers: [
                      sshTransfer(
                        sourceFiles: sourceGlob,
                        removePrefix: 'sourcedeb',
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
                  script: DockerCommandBuilder.buildRsyncUploadScript(cfg, remoteSubdir, 'sourcedeb')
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
  }
}
