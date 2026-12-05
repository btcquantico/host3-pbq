Option Explicit
Dim shell, fso, pasta, script, comando
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
pasta = fso.GetParentFolderName(WScript.ScriptFullName)
script = fso.BuildPath(pasta, "Host3_Iniciar.ps1")
comando = "powershell.exe -NoProfile -ExecutionPolicy Bypass -File """ & script & """"
shell.Run comando, 0, False
