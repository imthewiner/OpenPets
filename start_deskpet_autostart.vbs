' DeskPet autostart launcher (Startup folder fallback entry "DeskPet 1.2.lnk" points here).
' Why: the old start_deskpet1.1_admin.bat used "Start-Process python -Verb RunAs":
' every logon waited for a UAC prompt, and PATH python (3.13) had no live2d.
' This launcher: same interpreter chain and dependency precheck as deskpet1.2.bat,
' no UAC, hidden window, single-instance guard, output appended to deskpet_autostart.log.
' Launcher events (START/SKIP/ERROR) go to deskpet_autostart_events.log because a
' running child holds deskpet_autostart.log open through cmd append redirection.
Option Explicit

Dim fso, sh, here, logFile, eventLog, Q
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")

here = fso.GetParentFolderName(WScript.ScriptFullName)
logFile = here & "\deskpet_autostart.log"
eventLog = here & "\deskpet_autostart_events.log"
Q = Chr(34)

Sub AppendLine(path, lineText)
    On Error Resume Next
    Dim f
    Set f = fso.OpenTextFile(path, 8, True)
    f.WriteLine lineText
    f.Close
End Sub

Sub RotateLog(path, limit)
    On Error Resume Next
    If fso.FileExists(path) Then
        If fso.GetFile(path).Size > limit Then
            If fso.FileExists(path & ".old") Then fso.DeleteFile path & ".old", True
            fso.MoveFile path, path & ".old"
        End If
    End If
End Sub

Function HasDeps(pyPath)
    Dim rc
    On Error Resume Next
    rc = sh.Run(Q & pyPath & Q & " -c " & Q & "import live2d, PyQt5.QtWidgets" & Q, 0, True)
    If Err.Number <> 0 Then
        Err.Clear
        HasDeps = False
    Else
        HasDeps = (rc = 0)
    End If
End Function

Function FindPython()
    Dim cands, i, c, penv, dirs, d
    FindPython = ""
    Set penv = sh.Environment("PROCESS")
    ' 1) explicit override, 2) project venv, 3) parent venv, 4) per-user venv, 5) shared 3.8 env
    cands = Array( _
        penv("DESKPET_PYTHON"), _
        here & "\.venv\Scripts\python.exe", _
        here & "\..\.venv\Scripts\python.exe", _
        sh.ExpandEnvironmentStrings("%USERPROFILE%") & "\.venvs\OpenPets\Scripts\python.exe")
    For i = 0 To UBound(cands)
        c = cands(i)
        If c <> "" And InStr(c, "%") = 0 Then
            If fso.FileExists(c) Then
                If HasDeps(c) Then
                    FindPython = c
                    Exit Function
                End If
            End If
        End If
    Next
    ' 6) last resort: python.exe on PATH, still must pass the dependency check
    dirs = Split(penv("PATH"), ";")
    For i = 0 To UBound(dirs)
        d = Trim(dirs(i))
        If Len(d) > 0 Then
            If Left(d, 1) = Q And Right(d, 1) = Q Then d = Mid(d, 2, Len(d) - 2)
            c = d & "\python.exe"
            If fso.FileExists(c) Then
                If HasDeps(c) Then
                    FindPython = c
                    Exit Function
                End If
            End If
        End If
    Next
End Function

Function RunningPid()
    Dim wmi, procs, p, cl
    RunningPid = ""
    On Error Resume Next
    Set wmi = GetObject("winmgmts:{impersonationLevel=impersonate}!\\.\root\cimv2")
    If Err.Number <> 0 Then
        Err.Clear
        Exit Function
    End If
    Set procs = wmi.ExecQuery("SELECT ProcessId, CommandLine FROM Win32_Process WHERE Name='python.exe' OR Name='pythonw.exe'")
    If Err.Number <> 0 Then
        Err.Clear
        Exit Function
    End If
    For Each p In procs
        cl = p.CommandLine
        If Not IsNull(cl) Then
            If InStr(1, cl, "deskpet1.2.py", vbTextCompare) > 0 _
               And InStr(1, cl, "--smoke", vbTextCompare) = 0 _
               And InStr(1, cl, "--list-models", vbTextCompare) = 0 Then
                RunningPid = CStr(p.ProcessId)
                Exit Function
            End If
        End If
    Next
End Function

Dim py, running, env, np, cmd
If Not fso.FileExists(here & "\deskpet1.2.py") Then
    AppendLine eventLog, "[autostart] " & Now & " ERROR: deskpet1.2.py not found in " & here
    WScript.Quit 1
End If

running = RunningPid()
If running <> "" Then
    AppendLine eventLog, "[autostart] " & Now & " SKIP: already running pid=" & running
    WScript.Quit 0
End If

py = FindPython()
If py = "" Then
    AppendLine eventLog, "[autostart] " & Now & " ERROR: no python with live2d + PyQt5 found (set DESKPET_PYTHON or add a Python with live2d + PyQt5 to PATH)"
    WScript.Quit 1
End If

RotateLog logFile, 2097152
RotateLog eventLog, 524288

Set env = sh.Environment("PROCESS")
np = env("NO_PROXY")
If InStr(1, np, "dashscope.aliyuncs.com", vbTextCompare) = 0 Then
    If Len(np) > 0 Then np = np & ","
    np = np & "dashscope.aliyuncs.com,*.aliyuncs.com"
End If
env("NO_PROXY") = np
env("no_proxy") = np

sh.CurrentDirectory = here
AppendLine eventLog, "[autostart] " & Now & " START python=" & py
AppendLine logFile, ""
AppendLine logFile, "[autostart] " & Now & " START python=" & py
' Outer quote pair is required: WshShell.Run + cmd /c breaks on a leading quoted exe.
cmd = "cmd /c " & Q & Q & py & Q & " " & Q & here & "\deskpet1.2.py" & Q & " >> " & Q & logFile & Q & " 2>&1" & Q
sh.Run cmd, 0, False
