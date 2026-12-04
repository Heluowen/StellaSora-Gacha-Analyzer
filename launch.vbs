Option Explicit
Dim fso, shell, rootDir, pyw
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
rootDir = fso.GetParentFolderName(WScript.ScriptFullName)
pyw = rootDir & "\.venv\Scripts\pythonw.exe"
If Not fso.FileExists(pyw) Then
    MsgBox "Virtual environment not found (.venv\Scripts\pythonw.exe)." & vbCrLf & "Please run: py -3.11 -m venv .venv", vbCritical, "StellaSora Gacha Analyzer"
    WScript.Quit 1
End If
shell.CurrentDirectory = rootDir
shell.Environment("Process")("PYTHONUTF8") = "1"
shell.Run """" & pyw & """ -P -s -m stella_gacha", 0, False
