' Independent, windowless recovery updater. Keep both updater files together.
Option Explicit
Dim shell, fs, folder, scriptPath, command, status
Set shell = CreateObject("WScript.Shell")
Set fs = CreateObject("Scripting.FileSystemObject")
folder = fs.GetParentFolderName(WScript.ScriptFullName)
scriptPath = fs.BuildPath(folder, "Uppdatera_MediaForge.ps1")
If Not fs.FileExists(scriptPath) Then
    MsgBox "Uppdatera_MediaForge.ps1 saknas i programmappen.", vbCritical, "MediaForge"
    WScript.Quit 1
End If
command = "powershell.exe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File " & Chr(34) & scriptPath & Chr(34)
On Error Resume Next
status = shell.Run(command, 0, False)
If Err.Number <> 0 Then
    MsgBox "Kunde inte starta uppdateraren: " & Err.Description, vbCritical, "MediaForge"
    WScript.Quit 1
End If
On Error GoTo 0
