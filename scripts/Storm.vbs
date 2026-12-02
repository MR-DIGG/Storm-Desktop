' Storm launcher - starts Storm with no console window.
' Pin Storm.lnk (made by make_storm_shortcut.bat) to the taskbar; it runs this script.
' If Storm is already running, this brings up the Hive instead.
Option Explicit
Dim sh, fso, dir, script, pyw, candidates, c
Set sh = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
dir = fso.GetParentFolderName(fso.GetParentFolderName(WScript.ScriptFullName))   ' the Storm folder (parent of scripts\)
script = """" & dir & "\storm.py"""
sh.CurrentDirectory = dir

candidates = Array( _
  sh.ExpandEnvironmentStrings("%LOCALAPPDATA%") & "\Programs\Python\Python313\pythonw.exe", _
  sh.ExpandEnvironmentStrings("%LOCALAPPDATA%") & "\Programs\Python\Python312\pythonw.exe", _
  sh.ExpandEnvironmentStrings("%LOCALAPPDATA%") & "\Programs\Python\Python311\pythonw.exe")
pyw = ""
For Each c In candidates
  If pyw = "" And fso.FileExists(c) Then pyw = """" & c & """"
Next

On Error Resume Next
If pyw <> "" Then
  sh.Run pyw & " " & script, 0, False
Else
  sh.Run "pythonw " & script, 0, False          ' Python on PATH
  If Err.Number <> 0 Then
    Err.Clear
    sh.Run "pyw " & script, 0, False            ' the py launcher
  End If
End If
If Err.Number <> 0 Then
  MsgBox "Storm couldn't find Python (pythonw.exe)." & vbCrLf & _
         "Install Python 3.10+ from python.org, or run scripts\run_storm.bat once.", vbExclamation, "Storm"
End If
