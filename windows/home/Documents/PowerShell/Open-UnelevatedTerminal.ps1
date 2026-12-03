param(
    [Parameter(Mandatory)]
    [guid]$ProfileId
)

$ErrorActionPreference = 'Stop'

$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
try {
    $principal = [Security.Principal.WindowsPrincipal]::new($identity)
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        return $false
    }
} finally {
    $identity.Dispose()
}

# The desktop Explorer object launches with the desktop user's token.
$shell = New-Object -ComObject Shell.Application
$desktopHandle = 0
$desktop = $shell.Windows().FindWindowSW(0, 0, 8, [ref]$desktopHandle, 1)
if (-not $desktop) {
    throw 'The Explorer desktop is unavailable.'
}
$explorer = $desktop.Document.Application

# Let Explorer pass foreground activation to the Terminal it opens.
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;

public static class TerminalForeground {
    [DllImport("ole32.dll")]
    public static extern int CoAllowSetForegroundWindow(
        [MarshalAs(UnmanagedType.IUnknown)] object server, IntPtr reserved);
}
'@
[void][TerminalForeground]::CoAllowSetForegroundWindow($explorer, [IntPtr]::Zero)

$terminal = Join-Path $env:LOCALAPPDATA 'Microsoft\WindowsApps\Microsoft.WindowsTerminalPreview_8wekyb3d8bbwe\wt.exe'
$explorer.ShellExecute($terminal, "-w new new-tab -p $($ProfileId.ToString('B'))", $env:USERPROFILE, 'open', 1)
return $true
