$ErrorActionPreference = 'Stop'
$repo = Split-Path $PSScriptRoot -Parent
$python = Join-Path (Split-Path $repo -Parent) 'ml-venv\Scripts\python.exe'
$log = Join-Path (Split-Path $repo -Parent) 'lottery-local-sync.log'
$mutex = New-Object System.Threading.Mutex($false, 'Local\Lottery539Sync')
if (-not $mutex.WaitOne(0)) { exit 0 }
try {
    Set-Location -LiteralPath $repo
    $env:GIT_TERMINAL_PROMPT = '0'
    if (git status --porcelain) { throw 'Working tree has changes; refusing to overwrite them.' }
    git pull --ff-only
    if ($LASTEXITCODE -ne 0) { throw 'Git pull failed' }
    & $python scripts/update_data.py
    $syncCode = $LASTEXITCODE
    git add archive data.json data.js status.json
    git diff --cached --quiet
    if ($LASTEXITCODE -eq 1) {
        git -c user.name=Codex -c user.email=codex@users.noreply.github.com commit -m 'Sync official results from local scheduled worker'
        if ($LASTEXITCODE -ne 0) { throw 'Git commit failed' }
    }
    git push origin HEAD:main
    if ($LASTEXITCODE -ne 0) { throw 'Git push failed; local commit retained for retry' }
    if ($syncCode -ne 0) { throw 'Official sync failed; previous valid data retained' }
    Add-Content -LiteralPath $log -Value ((Get-Date -Format o) + ' Sync and push succeeded')
} catch {
    Add-Content -LiteralPath $log -Value ((Get-Date -Format o) + ' ERROR: ' + $_.Exception.Message)
    throw
} finally {
    $mutex.ReleaseMutex()
    $mutex.Dispose()
}
