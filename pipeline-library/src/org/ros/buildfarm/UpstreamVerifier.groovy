package org.ros.buildfarm

import com.cloudbees.groovy.cps.NonCPS
import hudson.model.AbstractProject
import hudson.model.Items
import hudson.model.Job
import hudson.model.Result
import jenkins.model.ParameterizedJobMixIn
import jenkins.triggers.ReverseBuildTrigger

class UpstreamVerifier implements Serializable {
  private static final long serialVersionUID = 1L

  @NonCPS
  static String verifyRecursiveUpstreams(Object target) {
    Job project = (target instanceof Job) ? (Job) target : (Job) target?.rawBuild?.parent
    List<String> lines = ['# BEGIN SECTION: Check upstream projects', 'Verify that no recursive upstream project is broken:', '']
    boolean ok = (project != null) && checkRecursive(project, new LinkedHashSet<String>(), 0, lines)
    lines.addAll(ok ? ['All recursive upstream projects are (un)stable'] : ['', '  -> aborting build'])
    lines.add('# END SECTION')
    return lines.join('\n')
  }
  @NonCPS
  private static Set<Job> getUpstreamProjects(Job project) {
    Set<Job> upstreams = new LinkedHashSet<Job>()
    if (project instanceof AbstractProject) {
      upstreams.addAll(((AbstractProject) project).getUpstreamProjects())
    }
    def trigger = ParameterizedJobMixIn.getTrigger(project, ReverseBuildTrigger.class)
    if (trigger != null && trigger.getUpstreamProjects()) {
      upstreams.addAll(Items.fromNameList(project.getParent(), trigger.getUpstreamProjects(), Job.class))
    }
    return upstreams
  }
  @NonCPS
  private static boolean checkProject(Job project, int depth, List<String> lines) {
    String pfx = "${'  ' * depth}- '${project.name}'"
    if (project.isBuilding() || project.isInQueue() || project.getNextBuildNumber() == 1) {
      String state = project.isBuilding() ? 'is currently building' : (project.isInQueue() ? 'is currently queued' : 'has not been built yet')
      lines.add("${pfx} ${state}")
      return false
    }
    def lb = project.getLastBuild()
    Result r = lb?.getResult()
    if (lb == null || r == null) {
      lines.add(lb == null ? "${pfx} can't provide last build" : "${pfx} build '${lb.getNumber()}' can't provide last result")
      return false
    }
    lines.add("${pfx} build '${lb.getNumber()}' has result '${r}'")
    return !r.isWorseOrEqualTo(Result.FAILURE)
  }
  @NonCPS
  private static boolean checkRecursive(Job project, Set<String> checked, int depth, List<String> lines) {
    checked.add(project.name)
    for (Job upstream : getUpstreamProjects(project)) {
      if (!checked.contains(upstream.name) && (!checkProject(upstream, depth, lines) || !checkRecursive(upstream, checked, depth + 1, lines))) {
        return false
      }
    }
    return true
  }
}
