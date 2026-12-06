# One narrowly bound launcher action. Never sends game input or clicks coordinates.
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
# KG-01c: GetFullPath does not expand 8.3 names, so every path is compared in its spelling as given and in the
# long spelling GetLongPathName returns (when it can), on both sides: a short spelling cannot hide the game.
Add-Type -Namespace Kitguide -Name PathNames -MemberDefinition @'
[DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
public static extern uint GetLongPathName(string shortPath, System.Text.StringBuilder longPath, uint bufferLength);
'@
function Get-Spellings([string]$path) {
    if (-not $path) { return @() }
    $full = [IO.Path]::GetFullPath($path)
    $buffer = New-Object System.Text.StringBuilder 32768
    $length = [Kitguide.PathNames]::GetLongPathName($full, $buffer, [uint32]$buffer.Capacity)
    if ($length -gt 0 -and $length -lt $buffer.Capacity) { return @($full, $buffer.ToString()) }
    return @($full)
}
function Test-SamePath([string[]]$first, [string[]]$second) {
    foreach ($one in $first) { foreach ($other in $second) { if ($one -eq $other) { return $true } } }
    return $false
}
function Test-GameRunning {
    foreach ($process in @(Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'Wow.exe' -and $_.ExecutablePath })) {
        if (Test-SamePath (Get-Spellings $process.ExecutablePath) $game) { return $true }
    }
    return $false
}
$launcher = Get-Spellings $env:ADDONWELL_LAUNCHER
$launcherFolders = @($launcher | ForEach-Object { [IO.Path]::GetDirectoryName($_) + '\' })
$game = Get-Spellings $env:ADDONWELL_GAME_EXE
if (Test-GameRunning) { Write-Output 'already_running'; exit }
$processes = @(Get-Process -Name 'Battle.net' -ErrorAction SilentlyContinue | Where-Object {
    $spellings = Get-Spellings $_.Path
    $_.Path -and ((Test-SamePath $spellings $launcher) -or
    @($spellings | Where-Object { $folder = [IO.Path]::GetDirectoryName($_)
        @($launcherFolders | Where-Object { $folder.StartsWith($_, [StringComparison]::OrdinalIgnoreCase) }).Count }).Count)
})
$windows = [Windows.Automation.AutomationElement]::RootElement.FindAll([Windows.Automation.TreeScope]::Children, [Windows.Automation.Condition]::TrueCondition)
$matches = @()
foreach ($window in $windows) {
    if ($processes.Id -notcontains $window.Current.ProcessId -or $window.Current.IsOffscreen) { continue }
    $nodes = $window.FindAll([Windows.Automation.TreeScope]::Descendants, [Windows.Automation.Condition]::TrueCondition)
    $forever = @($nodes | Where-Object { -not $_.Current.IsOffscreen -and $_.Current.Name -eq 'WoW: Forever' })
    $play = @($nodes | Where-Object { -not $_.Current.IsOffscreen -and $_.Current.IsEnabled -and $_.Current.Name -eq 'Play' -and $_.Current.ControlType -eq [Windows.Automation.ControlType]::Button })
    if ($forever.Count -and $play.Count -eq 1) { $matches += $play[0] }
}
if ($matches.Count -ne 1) { Write-Output 'not_ready'; exit }
$pattern = $null
if (-not $matches[0].TryGetCurrentPattern([Windows.Automation.InvokePattern]::Pattern, [ref]$pattern)) { Write-Output 'unsupported_control'; exit }
# Recheck the game immediately before the single invocation.
if (Test-GameRunning) { Write-Output 'already_running'; exit }
$pattern.Invoke()
Write-Output 'play_invoked'
