//! Windows process scan for stale local servers.
//!
//! Replaces the PowerShell `Get-CimInstance Win32_Process` scan of
//! local_server/process.rs: lists processes whose image path equals `executable`, or lies
//! below it when `executable` names a directory (the local-server install root), compared
//! case-insensitively on full paths like `[IO.Path]::GetFullPath(...).StartsWith(...)`.

pub const UNSUPPORTED: &str = "Process scan by executable is only available on Windows";

/// Whether `image` is `wanted` or inside the directory `wanted` (case-insensitive,
/// separators normalised to `\`).
pub fn image_matches(image: &str, wanted: &str) -> bool {
    fn norm(value: &str) -> String {
        value.replace('/', "\\").trim_end_matches('\\').to_lowercase()
    }
    let image = norm(image);
    let wanted = norm(wanted);
    if wanted.is_empty() {
        return false;
    }
    image == wanted || image.starts_with(&format!("{wanted}\\"))
}

#[cfg(target_os = "windows")]
pub fn find_by_executable(executable: &str) -> Result<Vec<u32>, String> {
    use windows_sys::Win32::Foundation::{CloseHandle, INVALID_HANDLE_VALUE};
    use windows_sys::Win32::System::Diagnostics::ToolHelp::{
        CreateToolhelp32Snapshot, Process32FirstW, Process32NextW, PROCESSENTRY32W,
        TH32CS_SNAPPROCESS,
    };
    use windows_sys::Win32::System::Threading::{
        OpenProcess, QueryFullProcessImageNameW, PROCESS_QUERY_LIMITED_INFORMATION,
    };
    let mut pids = Vec::new();
    unsafe {
        let snapshot = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
        if snapshot == INVALID_HANDLE_VALUE {
            return Err(format!(
                "无法检查已运行的本机服务：{}",
                std::io::Error::last_os_error()
            ));
        }
        let mut entry: PROCESSENTRY32W = std::mem::zeroed();
        entry.dwSize = std::mem::size_of::<PROCESSENTRY32W>() as u32;
        let mut more = Process32FirstW(snapshot, &mut entry) != 0;
        while more {
            let pid = entry.th32ProcessID;
            if pid != 0 {
                let process = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid);
                if !process.is_null() {
                    let mut buffer = vec![0u16; 32768];
                    let mut size = buffer.len() as u32;
                    if QueryFullProcessImageNameW(process, 0, buffer.as_mut_ptr(), &mut size) != 0 {
                        let image = String::from_utf16_lossy(&buffer[..size as usize]);
                        if image_matches(&image, executable) {
                            pids.push(pid);
                        }
                    }
                    CloseHandle(process);
                }
            }
            more = Process32NextW(snapshot, &mut entry) != 0;
        }
        CloseHandle(snapshot);
    }
    Ok(pids)
}

#[cfg(not(target_os = "windows"))]
pub fn find_by_executable(_executable: &str) -> Result<Vec<u32>, String> {
    Err(UNSUPPORTED.into())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn image_match_is_case_insensitive_and_scoped_to_the_directory() {
        let root = r"C:\Users\Test\AppData\Local\com.hugagent.desktop\local-server";
        assert!(image_matches(
            r"c:\users\test\appdata\local\com.hugagent.desktop\local-server\r\p\abc\python\python.exe",
            root
        ));
        assert!(image_matches(&format!(r"{root}\"), root));
        assert!(!image_matches(
            r"C:\Users\Test\AppData\Local\com.hugagent.desktop\local-server-old\python.exe",
            root
        ));
        assert!(image_matches(
            "C:/tools/python.exe",
            r"C:\TOOLS\python.exe"
        ));
        assert!(!image_matches(r"C:\tools\python.exe", ""));
    }

    #[cfg(not(target_os = "windows"))]
    #[test]
    fn scan_throws_off_windows() {
        assert_eq!(find_by_executable("/").unwrap_err(), UNSUPPORTED);
    }
}
