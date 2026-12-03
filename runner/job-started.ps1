# Runner hook (ACTIONS_RUNNER_HOOK_JOB_STARTED) for Windows: refuse a job when
# the disk is nearly full, instead of letting installs fill it mid-job.
$min = if ($env:LOCAL_CI_RUNNER_MIN_FREE_GB) { [int]$env:LOCAL_CI_RUNNER_MIN_FREE_GB } else { 5 }
$path = if ($env:RUNNER_WORKSPACE) { $env:RUNNER_WORKSPACE } else { $PWD.Path }
$drive = (Get-Item $path).PSDrive
$free = [math]::Floor($drive.Free / 1GB)
Write-Output "local-ci runner: $free GB free on this machine (minimum $min GB)"
if ($free -lt $min) {
    Write-Output "::error title=local-ci runner::only $free GB free; free some space or run 'local-ci runner stop' to use GitHub-hosted runners"
    exit 1
}
