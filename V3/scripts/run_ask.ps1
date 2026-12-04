param([Parameter(Mandatory=$true)][string]$Question)
. (Join-Path $PSScriptRoot 'stage5_eval/_root.ps1')
$V3Root = Get-V3Root
try {
    & python (Join-Path $V3Root 'scripts/v3_ask.py') $Question @args
    if ($null -eq $LASTEXITCODE) { exit 0 }
    exit $LASTEXITCODE
} catch [System.Management.Automation.PipelineStoppedException] {
    Write-Host "Остановлено."
    exit 130
}
