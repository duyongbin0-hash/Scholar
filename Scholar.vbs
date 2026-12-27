Set fso = CreateObject("Scripting.FileSystemObject")
Set WshShell = CreateObject("WScript.Shell")
dirPath = fso.GetParentFolderName(WScript.ScriptFullName)
WshShell.CurrentDirectory = dirPath
WshShell.Run """" & dirPath & "\.venv\Scripts\pythonw.exe"" """ & dirPath & "\launcher.py""", 1, False
