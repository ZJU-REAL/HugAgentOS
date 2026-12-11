; Included in electron-builder's shared header (nsis.include): values
; installer.nsi needs that electron-builder does not define.
!define HUGAGENT_NSIS_DIR "${__FILEDIR__}"
; Publisher recorded by the 1.0.x installer: the second label of the identifier com.hugagent.desktop.
!define HUGAGENT_MANUFACTURER "hugagent"
!define HUGAGENT_BUNDLE_ID "com.hugagent.desktop"
; Executable name of 1.0.x; the shortcuts and MainBinaryName registry value point to it.
!define HUGAGENT_MAIN_BINARY "hugagent-desktop"
