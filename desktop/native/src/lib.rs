//! hugagent_native.node: the small native surface of the Electron shell
//! (contract: desktop/src/main/contracts/native.ts). Functions not available on the
//! current OS throw a JavaScript Error.

pub mod credential;
pub mod job;
pub mod process_scan;

#[cfg(not(test))]
mod exports {
    use napi::{Error, Result};
    use napi_derive::napi;

    fn js(error: String) -> Error {
        Error::from_reason(error)
    }

    #[napi(js_name = "jobCreate")]
    pub fn job_create() -> Result<u32> {
        crate::job::create().map_err(js)
    }

    #[napi(js_name = "jobAssign")]
    pub fn job_assign(job: u32, pid: u32) -> Result<()> {
        crate::job::assign(job, pid).map_err(js)
    }

    #[napi(js_name = "jobTerminate")]
    pub fn job_terminate(job: u32) -> Result<()> {
        crate::job::terminate(job).map_err(js)
    }

    #[napi(js_name = "jobClose")]
    pub fn job_close(job: u32) -> Result<()> {
        crate::job::close(job).map_err(js)
    }

    #[napi(js_name = "credentialRead")]
    pub fn credential_read(service: String, key: String) -> Result<Option<String>> {
        crate::credential::read(&service, &key).map_err(js)
    }

    #[napi(js_name = "credentialWrite")]
    pub fn credential_write(service: String, key: String, secret: String) -> Result<()> {
        crate::credential::write(&service, &key, &secret).map_err(js)
    }

    #[napi(js_name = "credentialDelete")]
    pub fn credential_delete(service: String, key: String) -> Result<()> {
        crate::credential::delete(&service, &key).map_err(js)
    }

    #[napi(js_name = "findProcessesByExecutable")]
    pub fn find_processes_by_executable(executable_path: String) -> Result<Vec<u32>> {
        crate::process_scan::find_by_executable(&executable_path).map_err(js)
    }
}
