import org.ros.buildfarm.DockerCommandBuilder

def call(Map cfg = [:]) {
  DockerCommandBuilder.validateDockerMode((cfg.dockerMode ?: 'baseline') as String)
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
  currentBuild.description = "${distro} ${codeName}/${arch} (${cfg.dockerMode ?: 'baseline'})"

  timeout(time: timeoutMinutes, unit: 'MINUTES') {
    if (!sourceJobs.isEmpty()) {
      runParallelWave('SourceDeb Wave', sourceJobs, completedJobs)
    }
    for (int w = 0; w < binaryWaves.size(); w++) {
      List waveJobs = (List) (binaryWaves[w] ?: [])
      if (!waveJobs.isEmpty()) {
        runParallelWave("BinaryDeb Wave ${w}", waveJobs, completedJobs)
      }
    }
    stage('Sync Packages to Testing') {
      if (completedJobs.contains(syncJobName)) {
        echo "Skipping already-completed sync job: ${syncJobName}"
      } else {
        build(job: syncJobName, wait: true, propagate: true)
        completedJobs.add(syncJobName)
      }
    }
  }
}

private void runParallelWave(String stageName, List rawJobs, List<String> completedJobs) {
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
    branches[jobName] = createJobBranch(jobName, completedJobs)
  }
  stage(stageName) {
    if (branches.isEmpty()) {
      echo "All jobs in ${stageName} already completed"
    } else {
      parallel(branches)
    }
  }
}

private Closure createJobBranch(String jobName, List<String> completedJobs) {
  return {
    if (completedJobs.contains(jobName)) {
      echo "Skipping already-completed job: ${jobName}"
    } else {
      build(job: jobName, wait: true, propagate: true)
      if (!completedJobs.contains(jobName)) {
        completedJobs.add(jobName)
      }
    }
  }
}
