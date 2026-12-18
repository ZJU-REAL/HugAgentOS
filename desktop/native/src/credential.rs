//! OS credential storage: Windows Credential Manager and the macOS Keychain.
//!
//! Only read/write/delete live here; the account key (`<prefix>/session/<sha256>`) is
//! computed by the TypeScript session module and the macOS Keychain service is the brand's
//! (`Brand.keychainService`, "HugAgentOS Desktop" for HugAgentOS). Windows names the entry by
//! the account key alone and ignores the service. No plaintext fallback and no secret
//! command-line arguments. Credential types and the Windows user name are unchanged from
//! earlier releases so an upgraded install keeps its login. Linux keeps its sessions through
//! secret-tool in the TypeScript platform adapter, not here.

pub const UNSUPPORTED: &str = "The native credential store is only available on Windows and macOS";

pub fn read(service: &str, key: &str) -> Result<Option<String>, String> {
    platform::read(service, key)
}
pub fn write(service: &str, key: &str, token: &str) -> Result<(), String> {
    platform::write(service, key, token)
}
pub fn delete(service: &str, key: &str) -> Result<(), String> {
    platform::delete(service, key)
}

#[cfg(target_os = "windows")]
mod platform {
    use std::{ffi::c_void, ptr};
    #[repr(C)]
    struct Credential {
        flags: u32,
        kind: u32,
        target: *mut u16,
        comment: *mut u16,
        last_written: [u32; 2],
        blob_size: u32,
        blob: *mut u8,
        persist: u32,
        attribute_count: u32,
        attributes: *mut c_void,
        alias: *mut u16,
        user: *mut u16,
    }
    #[link(name = "advapi32")]
    extern "system" {
        fn CredReadW(target: *const u16, kind: u32, flags: u32, value: *mut *mut Credential)
            -> i32;
        fn CredWriteW(value: *const Credential, flags: u32) -> i32;
        fn CredDeleteW(target: *const u16, kind: u32, flags: u32) -> i32;
        fn CredFree(value: *mut c_void);
    }
    fn wide(value: &str) -> Vec<u16> {
        value.encode_utf16().chain(Some(0)).collect()
    }
    fn error() -> String {
        format!(
            "Windows Credential Manager: {}",
            std::io::Error::last_os_error()
        )
    }
    pub fn read(_service: &str, key: &str) -> Result<Option<String>, String> {
        let key = wide(key);
        let mut value = ptr::null_mut();
        unsafe {
            if CredReadW(key.as_ptr(), 1, 0, &mut value) == 0 {
                return if std::io::Error::last_os_error().raw_os_error() == Some(1168) {
                    Ok(None)
                } else {
                    Err(error())
                };
            }
            let bytes = if (*value).blob_size == 0 {
                Vec::new()
            } else {
                std::slice::from_raw_parts((*value).blob, (*value).blob_size as usize).to_vec()
            };
            CredFree(value.cast());
            String::from_utf8(bytes)
                .map(Some)
                .map_err(|_| "Invalid credential encoding".into())
        }
    }
    pub fn write(_service: &str, key: &str, token: &str) -> Result<(), String> {
        if token.len() > 2560 {
            return Err("Session exceeds Windows credential size".into());
        }
        let mut key = wide(key);
        let mut user = wide("desktop-session");
        let credential = Credential {
            flags: 0,
            kind: 1,
            target: key.as_mut_ptr(),
            comment: ptr::null_mut(),
            last_written: [0, 0],
            blob_size: token.len() as u32,
            blob: token.as_ptr() as *mut u8,
            persist: 2,
            attribute_count: 0,
            attributes: ptr::null_mut(),
            alias: ptr::null_mut(),
            user: user.as_mut_ptr(),
        };
        if unsafe { CredWriteW(&credential, 0) } != 0 {
            Ok(())
        } else {
            Err(error())
        }
    }
    pub fn delete(_service: &str, key: &str) -> Result<(), String> {
        if unsafe { CredDeleteW(wide(key).as_ptr(), 1, 0) } != 0
            || std::io::Error::last_os_error().raw_os_error() == Some(1168)
        {
            Ok(())
        } else {
            Err(error())
        }
    }
}

#[cfg(target_os = "macos")]
mod platform {
    use std::{
        ffi::{c_char, c_void},
        ptr,
    };
    const NOT_FOUND: i32 = -25300;
    #[link(name = "Security", kind = "framework")]
    extern "C" {
        fn SecKeychainFindGenericPassword(
            keychain: *const c_void,
            service_len: u32,
            service: *const c_char,
            account_len: u32,
            account: *const c_char,
            length: *mut u32,
            data: *mut *mut c_void,
            item: *mut *mut c_void,
        ) -> i32;
        fn SecKeychainAddGenericPassword(
            keychain: *const c_void,
            service_len: u32,
            service: *const c_char,
            account_len: u32,
            account: *const c_char,
            length: u32,
            data: *const c_void,
            item: *mut *mut c_void,
        ) -> i32;
        fn SecKeychainItemModifyAttributesAndData(
            item: *const c_void,
            attributes: *const c_void,
            length: u32,
            data: *const c_void,
        ) -> i32;
        fn SecKeychainItemDelete(item: *const c_void) -> i32;
        fn SecKeychainItemFreeContent(attributes: *mut c_void, data: *mut c_void) -> i32;
    }
    #[link(name = "CoreFoundation", kind = "framework")]
    extern "C" {
        fn CFRelease(value: *const c_void);
    }
    fn checked(status: i32) -> Result<(), String> {
        if status == 0 {
            Ok(())
        } else {
            Err(format!("macOS Keychain status {status}"))
        }
    }
    unsafe fn find(
        service: &str,
        key: &str,
        length: *mut u32,
        data: *mut *mut c_void,
        item: *mut *mut c_void,
    ) -> i32 {
        SecKeychainFindGenericPassword(
            ptr::null(),
            service.len() as u32,
            service.as_ptr().cast(),
            key.len() as u32,
            key.as_ptr().cast(),
            length,
            data,
            item,
        )
    }
    pub fn read(service: &str, key: &str) -> Result<Option<String>, String> {
        let mut length = 0;
        let mut data = ptr::null_mut();
        let status = unsafe { find(service, key, &mut length, &mut data, ptr::null_mut()) };
        if status == NOT_FOUND {
            return Ok(None);
        }
        checked(status)?;
        let bytes = if length == 0 {
            Vec::new()
        } else {
            unsafe { std::slice::from_raw_parts(data.cast::<u8>(), length as usize).to_vec() }
        };
        unsafe {
            SecKeychainItemFreeContent(ptr::null_mut(), data);
        }
        String::from_utf8(bytes)
            .map(Some)
            .map_err(|_| "Invalid credential encoding".into())
    }
    pub fn write(service: &str, key: &str, token: &str) -> Result<(), String> {
        let mut item = ptr::null_mut();
        let status = unsafe { find(service, key, ptr::null_mut(), ptr::null_mut(), &mut item) };
        if status == NOT_FOUND {
            return checked(unsafe {
                SecKeychainAddGenericPassword(
                    ptr::null(),
                    service.len() as u32,
                    service.as_ptr().cast(),
                    key.len() as u32,
                    key.as_ptr().cast(),
                    token.len() as u32,
                    token.as_ptr().cast(),
                    ptr::null_mut(),
                )
            });
        }
        checked(status)?;
        let status = unsafe {
            SecKeychainItemModifyAttributesAndData(
                item,
                ptr::null(),
                token.len() as u32,
                token.as_ptr().cast(),
            )
        };
        unsafe {
            CFRelease(item);
        }
        checked(status)
    }
    pub fn delete(service: &str, key: &str) -> Result<(), String> {
        let mut item = ptr::null_mut();
        let status = unsafe { find(service, key, ptr::null_mut(), ptr::null_mut(), &mut item) };
        if status == NOT_FOUND {
            return Ok(());
        }
        checked(status)?;
        let status = unsafe { SecKeychainItemDelete(item) };
        unsafe {
            CFRelease(item);
        }
        checked(status)
    }
}

#[cfg(not(any(target_os = "windows", target_os = "macos")))]
mod platform {
    use super::UNSUPPORTED;
    pub fn read(_service: &str, _key: &str) -> Result<Option<String>, String> {
        Err(UNSUPPORTED.into())
    }
    pub fn write(_service: &str, _key: &str, _token: &str) -> Result<(), String> {
        Err(UNSUPPORTED.into())
    }
    pub fn delete(_service: &str, _key: &str) -> Result<(), String> {
        Err(UNSUPPORTED.into())
    }
}

#[cfg(all(test, not(any(target_os = "windows", target_os = "macos"))))]
mod unsupported_tests {
    #[test]
    fn other_systems_report_the_store_as_unsupported() {
        assert_eq!(super::read("s", "k").unwrap_err(), super::UNSUPPORTED);
        assert_eq!(super::write("s", "k", "v").unwrap_err(), super::UNSUPPORTED);
        assert_eq!(super::delete("s", "k").unwrap_err(), super::UNSUPPORTED);
    }
}

#[cfg(all(test, target_os = "macos"))]
mod tests {
    /// Real keychain round trip with a throwaway key; the entry is always deleted.
    #[test]
    fn keychain_round_trip_with_a_temporary_key() {
        let service = "HugAgentOS Desktop";
        let key = format!(
            "HugAgentOS/native-test/{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        );
        let outcome = std::panic::catch_unwind(|| {
            assert_eq!(super::read(service, &key).unwrap(), None);
            super::write(service, &key, "first-secret").unwrap();
            assert_eq!(super::read(service, &key).unwrap().as_deref(), Some("first-secret"));
            // Second write modifies the existing item instead of failing with a duplicate.
            super::write(service, &key, "second-secret").unwrap();
            assert_eq!(super::read(service, &key).unwrap().as_deref(), Some("second-secret"));
            super::delete(service, &key).unwrap();
            assert_eq!(super::read(service, &key).unwrap(), None);
            // Deleting a missing entry is not an error.
            super::delete(service, &key).unwrap();
        });
        let _ = super::delete(service, &key);
        if let Err(panic) = outcome {
            std::panic::resume_unwind(panic);
        }
    }
}
