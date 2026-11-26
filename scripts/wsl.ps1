param(
    [ValidateSet('setup', 'serve', 'check', 'dsh', 'test', 'doctor', 'cli')]
    [string]$Action = 'serve',
    [string]$Distribution = 'Ubuntu-22.04',
    [string]$ConnectionFile,
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$Arguments = @()
)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$linuxRoot = & wsl.exe -d $Distribution --exec wslpath -a $projectRoot.Replace('\', '/')
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
if ($ConnectionFile) {
    if ($Action -notin @('check', 'dsh')) { throw 'ConnectionFile is supported by check and dsh' }
    $resolvedFile = (Resolve-Path -LiteralPath $ConnectionFile).Path
    $linuxFile = & wsl.exe -d $Distribution --exec wslpath -a $resolvedFile.Replace('\', '/')
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    $Arguments = @('--config', $linuxFile.Trim()) + $Arguments
}
& wsl.exe -d $Distribution --cd $linuxRoot.Trim() --exec bash scripts/wsl.sh $Action @Arguments
exit $LASTEXITCODE
