# Adds "Deadlock Helper" to the Start menu. The shortcut launches helper.py, so it always follows the code.
# Only run again if this folder is moved.
$ErrorActionPreference = "Stop"
$path = Join-Path ([Environment]::GetFolderPath("Programs")) "Deadlock Helper.lnk"
$link = (New-Object -ComObject WScript.Shell).CreateShortcut($path)
$link.TargetPath = (Get-Command pythonw).Source
$link.Arguments = "`"$PSScriptRoot\helper.py`""
$link.WorkingDirectory = $PSScriptRoot
$link.IconLocation = "$PSScriptRoot\icon.ico,0"
$link.Save()
"Shortcut created: $path"
