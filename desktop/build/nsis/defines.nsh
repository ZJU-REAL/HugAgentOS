; Included in electron-builder's shared header (nsis.include): values
; installer.nsi needs that electron-builder does not define.
!define HUGAGENT_NSIS_DIR "${__FILEDIR__}"
; Publisher recorded by the 1.0.x installer: the second label of the identifier (com.hugagent.desktop →
; hugagent), set by electron-builder.config.cjs from the brand.
!define HUGAGENT_MANUFACTURER "$%HUGAGENT_NSIS_MANUFACTURER%"
; electron-builder's appId (JX_APP_IDENTIFIER, default com.hugagent.desktop): names the data directories.
!define HUGAGENT_BUNDLE_ID "${APP_ID}"
; The brand URL scheme (JX_PROTOCOL_SCHEME, default hugagent), set by electron-builder.config.cjs.
!define HUGAGENT_PROTOCOL "$%HUGAGENT_NSIS_PROTOCOL%"
; Desktop executable (<JX_PACKAGE_NAME>-desktop, default hugagent-desktop), set by electron-builder.config.cjs;
; the shortcuts and MainBinaryName registry value point to it.
!define HUGAGENT_MAIN_BINARY "$%HUGAGENT_NSIS_MAIN_BINARY%"
