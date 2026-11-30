@echo off
setlocal EnableExtensions DisableDelayedExpansion
if not "%~2"=="" (
  echo Usage: stop.cmd [coordinator-port]
  exit /b 2
)
set "IMAGE_VECTOR_STOP_SCRIPT=%~dp0run.py"
set "IMAGE_VECTOR_STOP_PORT=%~1"

"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -Command ^
  "$ErrorActionPreference = 'Stop'; $port = 8760;" ^
  "if ($env:IMAGE_VECTOR_STOP_PORT -and (-not [int]::TryParse($env:IMAGE_VECTOR_STOP_PORT, [ref]$port) -or $port -lt 1 -or $port -gt 65535)) {" ^
  "  [Console]::Error.WriteLine('Usage: stop.cmd [coordinator-port from 1 to 65535]'); exit 2;" ^
  "}" ^
  "$scriptPath = [regex]::Escape($env:IMAGE_VECTOR_STOP_SCRIPT);" ^
  "$command = '(?:^|\s)(?:\x22' + $scriptPath + '\x22|' + $scriptPath + ')\s+';" ^
  "$processes = @(Get-CimInstance Win32_Process -Filter 'Name = ''python.exe''');" ^
  "$coordinators = @($processes | Where-Object { $_.CommandLine -match ($command + 'coordinator\s+--port\s+' + $port + '(?:\s|$)') });" ^
  "if ($coordinators.Count -eq 0) { Write-Host ('No image-vector-db cluster found on port {0}.' -f $port); exit 0; }" ^
  "if ($coordinators.Count -ne 1) { throw ('Multiple coordinators match port {0}. Try again shortly.' -f $port); }" ^
  "$coordinator = $coordinators[0];" ^
  "$nodeList = [regex]::Match($coordinator.CommandLine, '\s--nodes\s+(http://127\.0\.0\.1:\d+(?:,http://127\.0\.0\.1:\d+)*)(?:\s|$)');" ^
  "if (-not $nodeList.Success) { throw 'Could not identify the cluster storage ports.'; }" ^
  "$nodePorts = $nodeList.Groups[1].Value -split ',' | ForEach-Object { ([uri]$_).Port };" ^
  "$nodes = @($processes | Where-Object {" ^
  "  $_.ParentProcessId -eq $coordinator.ParentProcessId -and" ^
  "  $_.CommandLine -match ($command + 'node\s+--id\s+\d+\s+--port\s+(\d+)(?:\s|$)') -and [int]$Matches[1] -in $nodePorts" ^
  "});" ^
  "foreach ($target in $nodes + @($coordinator)) {" ^
  "  $process = Get-Process -Id $target.ProcessId -ErrorAction SilentlyContinue;" ^
  "  if ($null -eq $process) { continue; }" ^
  "  try {" ^
  "    if ($process.HasExited -or ($process.StartTime - $target.CreationDate).Duration().TotalMilliseconds -gt 1) { continue; }" ^
  "    $process.Kill();" ^
  "    if (-not $process.WaitForExit(5000)) { throw ('Timed out stopping PID {0}.' -f $target.ProcessId); }" ^
  "  } catch { if (-not $process.HasExited) { throw; } } finally { $process.Dispose(); }" ^
  "}" ^
  "Write-Host ('Stopped image-vector-db cluster on port {0}.' -f $port);"
exit /b %errorlevel%
