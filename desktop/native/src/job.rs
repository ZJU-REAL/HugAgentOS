//! Windows Job Object with KILL_ON_JOB_CLOSE.
//!
//! Every managed process joins one job. The kernel ends the whole tree when the last
//! handle closes, which includes the shell crashing: no orphaned server or sidecar can
//! survive the desktop process on Windows. Handles are kept in a registry and exposed to
//! JavaScript as small integer ids.

pub const UNSUPPORTED: &str = "Job Object is only available on Windows";

#[cfg(target_os = "windows")]
mod imp {
    use std::collections::HashMap;
    use std::sync::atomic::{AtomicU32, Ordering};
    use std::sync::Mutex;
    use windows_sys::Win32::Foundation::{CloseHandle, HANDLE};
    use windows_sys::Win32::System::JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, JobObjectExtendedLimitInformation,
        SetInformationJobObject, TerminateJobObject, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    };
    use windows_sys::Win32::System::Threading::{
        OpenProcess, PROCESS_SET_QUOTA, PROCESS_TERMINATE,
    };

    struct Handle(HANDLE);
    unsafe impl Send for Handle {}

    static NEXT: AtomicU32 = AtomicU32::new(1);
    static JOBS: Mutex<Option<HashMap<u32, Handle>>> = Mutex::new(None);

    fn with_job<T>(id: u32, f: impl FnOnce(HANDLE) -> Result<T, String>) -> Result<T, String> {
        let guard = JOBS.lock().map_err(|_| "进程作业对象表异常".to_string())?;
        let handle = guard
            .as_ref()
            .and_then(|jobs| jobs.get(&id))
            .map(|handle| handle.0)
            .ok_or_else(|| format!("未知的进程作业对象：{id}"))?;
        f(handle)
    }

    pub fn create() -> Result<u32, String> {
        unsafe {
            let handle = CreateJobObjectW(std::ptr::null(), std::ptr::null());
            if handle.is_null() {
                return Err(format!(
                    "创建进程作业对象失败：{}",
                    std::io::Error::last_os_error()
                ));
            }
            let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = std::mem::zeroed();
            info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
            let ok = SetInformationJobObject(
                handle,
                JobObjectExtendedLimitInformation,
                &info as *const _ as *const core::ffi::c_void,
                std::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
            );
            if ok == 0 {
                let error = std::io::Error::last_os_error();
                CloseHandle(handle);
                return Err(format!("配置进程作业对象失败：{error}"));
            }
            let id = NEXT.fetch_add(1, Ordering::SeqCst);
            let mut guard = JOBS.lock().map_err(|_| "进程作业对象表异常".to_string())?;
            guard.get_or_insert_with(HashMap::new).insert(id, Handle(handle));
            Ok(id)
        }
    }

    pub fn assign(id: u32, pid: u32) -> Result<(), String> {
        with_job(id, |job| unsafe {
            let process = OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, 0, pid);
            if process.is_null() {
                return Err(format!(
                    "本机服务进程加入作业对象失败：{}",
                    std::io::Error::last_os_error()
                ));
            }
            let ok = AssignProcessToJobObject(job, process);
            let error = std::io::Error::last_os_error();
            CloseHandle(process);
            if ok == 0 {
                return Err(format!("本机服务进程加入作业对象失败：{error}"));
            }
            Ok(())
        })
    }

    pub fn terminate(id: u32) -> Result<(), String> {
        with_job(id, |job| {
            if unsafe { TerminateJobObject(job, 1) } == 0 {
                return Err(format!(
                    "结束进程作业失败：{}",
                    std::io::Error::last_os_error()
                ));
            }
            Ok(())
        })
    }

    pub fn close(id: u32) -> Result<(), String> {
        let mut guard = JOBS.lock().map_err(|_| "进程作业对象表异常".to_string())?;
        if let Some(handle) = guard.as_mut().and_then(|jobs| jobs.remove(&id)) {
            unsafe {
                CloseHandle(handle.0);
            }
        }
        Ok(())
    }
}

#[cfg(not(target_os = "windows"))]
mod imp {
    use super::UNSUPPORTED;
    pub fn create() -> Result<u32, String> {
        Err(UNSUPPORTED.into())
    }
    pub fn assign(_id: u32, _pid: u32) -> Result<(), String> {
        Err(UNSUPPORTED.into())
    }
    pub fn terminate(_id: u32) -> Result<(), String> {
        Err(UNSUPPORTED.into())
    }
    pub fn close(_id: u32) -> Result<(), String> {
        Err(UNSUPPORTED.into())
    }
}

pub use imp::{assign, close, create, terminate};

#[cfg(all(test, not(target_os = "windows")))]
mod tests {
    #[test]
    fn job_functions_throw_off_windows() {
        assert_eq!(super::create().unwrap_err(), super::UNSUPPORTED);
        assert!(super::assign(1, 1).is_err());
        assert!(super::terminate(1).is_err());
        assert!(super::close(1).is_err());
    }
}

#[cfg(all(test, target_os = "windows"))]
mod tests {
    #[test]
    fn terminating_the_job_ends_an_assigned_process() {
        let mut child = std::process::Command::new("powershell.exe")
            .args(["-NoProfile", "-NonInteractive", "-Command", "Start-Sleep -Seconds 60"])
            .spawn()
            .unwrap();
        let job = super::create().unwrap();
        super::assign(job, child.id()).unwrap();
        super::terminate(job).unwrap();
        let status = child.wait().unwrap();
        assert_eq!(status.code(), Some(1));
        super::close(job).unwrap();
        assert!(super::terminate(job).is_err());
    }
}
