; Praxis installer hooks (Tauri NSIS).
; The Python runtime ships as one zip (fast to build, under NSIS's 2 GB limit). Unpack it
; with Windows' own tar, then compile its bytecode so the first start is fast. Nothing
; outside $INSTDIR is touched.
!macro NSIS_HOOK_POSTINSTALL
  DetailPrint "Unpacking the Praxis runtime..."
  RMDir /r "$INSTDIR\runtime"
  nsExec::ExecToLog '"$SYSDIR\tar.exe" -xf "$INSTDIR\runtime.zip" -C "$INSTDIR"'
  Pop $0
  ${If} $0 == 0
    Delete "$INSTDIR\runtime.zip"
  ${EndIf}
  DetailPrint "Preparing Praxis: compiling its Python runtime (a minute or two)..."
  nsExec::ExecToLog '"$INSTDIR\runtime\python.exe" -s -m compileall -q -j 0 "$INSTDIR\runtime\Lib" "$INSTDIR\runtime\app"'
  Pop $0
!macroend

; Unpacked and compiled files are not in the uninstaller's list: remove them (ours alone).
!macro NSIS_HOOK_POSTUNINSTALL
  RMDir /r "$INSTDIR\runtime"
  Delete "$INSTDIR\runtime.zip"
!macroend
