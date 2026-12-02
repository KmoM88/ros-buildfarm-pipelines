import org.ros.buildfarm.DockerCommandBuilder

def call(Map cfg = [:]) {
  String dockerMode = (cfg.dockerMode ?: 'baseline') as String
  DockerCommandBuilder.validateDockerMode(dockerMode)
  String orchestrationMode = (cfg.orchestrationMode ?: 'wave-orchestrator') as String
  if (orchestrationMode != 'wave-orchestrator') {
    throw new IllegalArgumentException(
      "rosReleaseWaveOrchestrator requires orchestrationMode='wave-orchestrator', got: ${orchestrationMode}"
    )
  }
  String syncJobName = (cfg.syncJobName ?: '') as String
  if (!syncJobName) {
    throw new IllegalArgumentException('rosReleaseWaveOrchestrator requires syncJobName')
  }

  List sourceJobs = (List) (cfg.sourceJobs ?: [])
  List binaryWaves = (List) (cfg.binaryWaves ?: [])
  int timeoutMinutes = (cfg.timeoutMinutes ?: 240) as int
  int jobTimeoutMinutes = (cfg.jobTimeoutMinutes ?: 20) as int
  List<String> completedJobs = []
  List seedJobs = (List) (cfg.initialCompletedJobs ?: [])
  for (int i = 0; i < seedJobs.size(); i++) {
    String doneJob = (seedJobs[i] ?: '') as String
    if (doneJob && !completedJobs.contains(doneJob)) {
      completedJobs.add(doneJob)
    }
  }

  String distro = (cfg.rosdistroName ?: 'lyrical') as String
  String codeName = (cfg.osCodeName ?: 'resolute') as String
  String arch = (cfg.arch ?: 'amd64') as String
  String refreshAmentJob = (cfg.prepareBaseImagesJobName ?: '') as String
  def refreshWaveRaw = cfg.refreshAmentAfterWave
  currentBuild.description = "${distro} ${codeName}/${arch} (${dockerMode})"

  timeout(time: timeoutMinutes, unit: 'MINUTES') {
    if (!sourceJobs.isEmpty()) {
      runParallelWave('SourceDeb Wave', sourceJobs, completedJobs, jobTimeoutMinutes)
    }
    for (int w = 0; w < binaryWaves.size(); w++) {
      List waveJobs = (List) (binaryWaves[w] ?: [])
      if (!waveJobs.isEmpty()) {
        runParallelWave("BinaryDeb Wave ${w}", waveJobs, completedJobs, jobTimeoutMinutes)
      }
      if (dockerMode == 'ament-base' && refreshAmentJob && refreshWaveRaw != null && w == (refreshWaveRaw as int)) {
        stage('Refresh Ament Base Image') {
          if (completedJobs.contains('refresh-ament-base')) {
            echo "Skipping already-completed ament-base refresh: ${refreshAmentJob}"
          } else {
            build(job: refreshAmentJob, parameters: [booleanParam(name: 'ament_only', value: true)], quietPeriod: 0, wait: true, propagate: true)
            completedJobs.add('refresh-ament-base')
          }
        }
      }
    }
    stage('Sync Packages to Testing') {
      if (completedJobs.contains(syncJobName)) {
        echo "Skipping already-completed sync job: ${syncJobName}"
      } else {
        build(job: syncJobName, quietPeriod: 0, wait: true, propagate: true)
        completedJobs.add(syncJobName)
      }
    }
  }
}

private void runParallelWave(String stageName, List rawJobs, List<String> completedJobs, int jobTimeoutMinutes) {
  Map<String, Closure> branches = [:]
  for (int i = 0; i < rawJobs.size(); i++) {
    String jobName = (rawJobs[i] ?: '') as String
    if (!jobName) {
      continue
    }
    if (completedJobs.contains(jobName)) {
      echo "Skipping already-completed job in ${stageName}: ${jobName}"
      continue
    }
    branches[jobName] = createJobBranch(jobName, completedJobs, jobTimeoutMinutes)
  }
  stage(stageName) {
    if (branches.isEmpty()) {
      echo "All jobs in ${stageName} already completed"
    } else {
      parallel(branches)
    }
  }
}

private Closure createJobBranch(String jobName, List<String> completedJobs, int jobTimeoutMinutes) {
  return {
    if (completedJobs.contains(jobName)) {
      echo "Skipping already-completed job: ${jobName}"
    } else {
      for (int trigAttempt = 0; trigAttempt < 2; trigAttempt++) {
        def run = null
        boolean triggeredOk = false
        try {
          timeout(time: jobTimeoutMinutes, unit: 'MINUTES') {
            run = build(job: jobName, quietPeriod: 0, wait: true, propagate: false)
            triggeredOk = true
          }
        } catch (Throwable err) {
          if (trigAttempt == 1) {
            throw err
          }
          echo "Retrying ${jobName} after trigger timeout/interruption (SIGKILL queue recovery): ${err}"
          continue
        }
        if (triggeredOk) {
          if (run.result == 'ABORTED') {
            echo "Retrying ${jobName} once after ABORTED status (controller SIGKILL queue recovery)"
            timeout(time: jobTimeoutMinutes, unit: 'MINUTES') {
              build(job: jobName, quietPeriod: 0, wait: true, propagate: true)
            }
          } else if (run.result && run.result != 'SUCCESS') {
            error("${jobName} completed with status ${run.result}")
          }
          break
        }
      }
      if (!completedJobs.contains(jobName)) {
        completedJobs.add(jobName)
      }
    }
  }
}
