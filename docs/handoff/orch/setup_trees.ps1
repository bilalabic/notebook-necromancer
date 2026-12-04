# Create integration worktrees for new plans and 8 builder slot worktrees, each with web deps.
# Log: C:\Users\bilal\workspace\necro-wt\_orch\setup.log
$ErrorActionPreference = "Continue"
$repo = "C:\Users\bilal\projects\KiroWeen\notebook-necromancer"
$root = "C:\Users\bilal\workspace\necro-wt"
$log = "$root\_orch\setup.log"
"start $(Get-Date -Format o)" | Out-File -Encoding utf8 $log
git -C $repo fetch -q origin
foreach ($p in "scheduler-events", "link-pulse", "reports", "web-panel") {
    if (-not (Test-Path "$root\$p")) {
        git -C $repo worktree add -b "build/$p" "$root\$p" origin/main 2>&1 | Out-File -Append -Encoding utf8 $log
    }
}
foreach ($k in 1..8) {
    if (-not (Test-Path "$root\slot$k")) {
        git -C $repo worktree add --detach "$root\slot$k" origin/main 2>&1 | Out-File -Append -Encoding utf8 $log
    }
}
$dirs = @("scheduler-events", "link-pulse", "reports", "web-panel") + (1..8 | ForEach-Object { "slot$_" })
foreach ($d in $dirs) {
    if (-not (Test-Path "$root\$d\apps\web\node_modules")) {
        npm.cmd ci --prefix "$root\$d\apps\web" --no-audit --no-fund 2>&1 | Select-Object -Last 1 | Out-File -Append -Encoding utf8 $log
        "npm ci done: $d" | Out-File -Append -Encoding utf8 $log
    }
}
"end $(Get-Date -Format o)" | Out-File -Append -Encoding utf8 $log
