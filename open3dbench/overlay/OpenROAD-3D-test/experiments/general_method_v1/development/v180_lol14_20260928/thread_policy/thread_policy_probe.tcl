set _thread_limit [string trim [exec nproc]]
if {[file exists "/sys/fs/cgroup/cpu.max"]} {
  set _quota_file [open "/sys/fs/cgroup/cpu.max" r]
  lassign [split [gets $_quota_file]] _cpu_quota _cpu_period
  close $_quota_file
  if {$_cpu_quota ne "max" && [string is integer -strict $_cpu_quota] &&
      [string is integer -strict $_cpu_period] && $_cpu_period > 0} {
    set _quota_threads [expr {($_cpu_quota + $_cpu_period - 1) / $_cpu_period}]
    if {$_quota_threads > 0 && $_quota_threads < $_thread_limit} {
      set _thread_limit $_quota_threads
    }
  }
}
set_thread_count $_thread_limit
puts "THREAD_POLICY_NPROC=[string trim [exec nproc]]"
puts "THREAD_POLICY_CPU_MAX=[string trim [exec cat /sys/fs/cgroup/cpu.max]]"
puts "THREAD_POLICY_THREAD_LIMIT=$_thread_limit"
