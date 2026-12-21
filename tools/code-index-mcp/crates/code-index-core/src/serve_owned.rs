//! Own the index daemon for a stock `serve --path` launch.
//!
//! Client templates start `bsl-indexer serve --path ...` and set
//! `CODE_INDEX_HOME`. They do not start `daemon run` themselves, and
//! `serve --config` stays a separate read-only client. When `--path` is
//! used with `CODE_INDEX_HOME`, this module starts a daemon for that home
//! if none is healthy, waits until the requested folders are ready, and
//! stops only the daemon this serve process started.

use std::fs::OpenOptions;
use std::io::{Read, Write};
use std::net::TcpStream;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

use anyhow::{anyhow, Context, Result};
use serde::Serialize;

use crate::daemon_core::config;
use crate::daemon_core::ipc::{HealthResponse, PathStatus, RuntimeInfo};
use crate::daemon_core::language_detect::detect_language;
use crate::daemon_core::paths::HOME_ENV;

const READY_TIMEOUT: Duration = Duration::from_secs(90);
const STOP_TIMEOUT: Duration = Duration::from_secs(8);

/// Daemon started by this serve process. Dropping it stops that daemon.
pub struct OwnedPathDaemon {
    pid: u32,
    child: Option<Child>,
    #[cfg(windows)]
    job: Option<JobHandle>,
}

impl Drop for OwnedPathDaemon {
    fn drop(&mut self) {
        stop_owned(self.pid);
        if let Some(child) = self.child.as_mut() {
            let deadline = Instant::now() + STOP_TIMEOUT;
            while Instant::now() < deadline {
                match child.try_wait() {
                    Ok(Some(_)) => break,
                    Ok(None) => std::thread::sleep(Duration::from_millis(50)),
                    Err(_) => break,
                }
            }
            if child.try_wait().ok().flatten().is_none() {
                let _ = child.kill();
                let _ = child.wait();
            }
        }
        #[cfg(windows)]
        {
            self.job.take();
        }
    }
}

/// Start or reuse the daemon for `--path` entries.
///
/// Returns `Ok(None)` when `CODE_INDEX_HOME` is unset, so launches that do
/// not name a home keep the previous `daemon_offline` behavior.
pub async fn ensure_for_path_launch(
    entries: &[(String, PathBuf, PathBuf)],
) -> Result<Option<OwnedPathDaemon>> {
    let Some(home) = configured_home()? else {
        return Ok(None);
    };
    std::fs::create_dir_all(&home)
        .with_context(|| format!("Не удалось создать CODE_INDEX_HOME {}", home.display()))?;
    // The daemon and this process must share one absolute home, including
    // when the client passed a path relative to the project directory.
    std::env::set_var(HOME_ENV, &home);

    let config_path = home.join("daemon.toml");
    if !config_path.exists() {
        write_path_config(&config_path, entries)?;
    } else {
        require_config_covers(&config_path, entries)?;
    }

    if let Some(health) = healthy_daemon() {
        wait_until_ready(entries, health.pid).await?;
        return Ok(None);
    }

    let owned = spawn_owned_daemon(&home)?;
    wait_until_ready(entries, owned.pid).await?;
    Ok(Some(owned))
}

fn configured_home() -> Result<Option<PathBuf>> {
    match std::env::var(HOME_ENV) {
        Ok(value) if !value.trim().is_empty() => {
            let path = PathBuf::from(value.trim());
            let absolute = if path.is_absolute() {
                path
            } else {
                std::env::current_dir()?.join(path)
            };
            Ok(Some(absolute))
        }
        _ => Ok(None),
    }
}

#[derive(Serialize)]
struct GeneratedConfig {
    daemon: GeneratedDaemon,
    paths: Vec<GeneratedPath>,
}

#[derive(Serialize)]
struct GeneratedDaemon {
    http_host: String,
    http_port: u16,
}

#[derive(Serialize)]
struct GeneratedPath {
    path: String,
    alias: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    language: Option<String>,
}

fn write_path_config(config_path: &Path, entries: &[(String, PathBuf, PathBuf)]) -> Result<()> {
    let paths = entries
        .iter()
        .map(|(alias, root, _)| GeneratedPath {
            path: root.to_string_lossy().into_owned(),
            alias: alias.clone(),
            language: detect_language(root).map(str::to_string),
        })
        .collect();
    let text = toml::to_string(&GeneratedConfig {
        daemon: GeneratedDaemon {
            http_host: "127.0.0.1".to_string(),
            http_port: 0,
        },
        paths,
    })?;
    std::fs::write(config_path, text)
        .with_context(|| format!("Не удалось записать {}", config_path.display()))?;
    Ok(())
}

fn require_config_covers(config_path: &Path, entries: &[(String, PathBuf, PathBuf)]) -> Result<()> {
    let cfg = config::load_from(config_path)?;
    for (alias, root, _) in entries {
        let covered = cfg.paths.iter().any(|entry| same_path(&entry.path, root));
        if !covered {
            return Err(anyhow!(
                "{} не содержит путь репо {} (alias {}). serve --path не перезаписывает чужой daemon.toml.",
                config_path.display(),
                root.display(),
                alias
            ));
        }
    }
    Ok(())
}

fn spawn_owned_daemon(home: &Path) -> Result<OwnedPathDaemon> {
    let exe = std::env::current_exe().context("Не удалось определить путь bsl-indexer")?;
    let log_path = home.join("serve-owned-daemon.log");
    let log = OpenOptions::new()
        .create(true)
        .append(true)
        .open(&log_path)
        .with_context(|| format!("Не удалось открыть {}", log_path.display()))?;
    let log_err = log.try_clone()?;

    let mut command = Command::new(exe);
    command
        .arg("daemon")
        .arg("run")
        .env(HOME_ENV, home)
        // Keep the child attached so its pid is the daemon pid we own.
        .env("CODE_INDEX_DAEMON_DETACHED", "1")
        .stdin(Stdio::null())
        .stdout(Stdio::from(log))
        .stderr(Stdio::from(log_err));
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        command.creation_flags(CREATE_NO_WINDOW);
    }

    let mut child = command
        .spawn()
        .context("Не удалось запустить daemon run для serve --path")?;
    let pid = child.id();
    #[cfg(windows)]
    let job = Some(JobHandle::attach(&child)?);
    if let Err(error) = wait_for_runtime(pid) {
        let _ = child.kill();
        let _ = child.wait();
        return Err(error);
    }
    Ok(OwnedPathDaemon {
        pid,
        child: Some(child),
        #[cfg(windows)]
        job,
    })
}

fn wait_for_runtime(pid: u32) -> Result<()> {
    let deadline = Instant::now() + READY_TIMEOUT;
    while Instant::now() < deadline {
        if let Some(runtime) = read_runtime() {
            if runtime.pid == pid && runtime.http_host == "127.0.0.1" {
                return Ok(());
            }
            // A previous serve may leave daemon.json behind until this daemon
            // replaces it. Fail only when that other pid is still alive.
            if runtime.pid != pid && pid_alive(runtime.pid) {
                return Err(anyhow!(
                    "daemon.json называет pid {}, а serve запустил pid {}",
                    runtime.pid,
                    pid
                ));
            }
        }
        std::thread::sleep(Duration::from_millis(50));
    }
    Err(anyhow!(
        "Демон pid {} не записал daemon.json за {} с",
        pid,
        READY_TIMEOUT.as_secs()
    ))
}

async fn wait_until_ready(entries: &[(String, PathBuf, PathBuf)], pid: u32) -> Result<()> {
    let deadline = Instant::now() + READY_TIMEOUT;
    while Instant::now() < deadline {
        if let Some(health) = healthy_daemon() {
            if health.pid != pid {
                return Err(anyhow!(
                    "health называет pid {}, ожидался pid {}",
                    health.pid,
                    pid
                ));
            }
            if entries_ready(&health, entries) {
                return Ok(());
            }
            if let Some(failed) = entries.iter().find_map(|(_, root, _)| {
                health
                    .paths
                    .iter()
                    .find(|path| same_path(&path.path, root) && path.status == PathStatus::Error)
            }) {
                return Err(anyhow!(
                    "Индексация {} завершилась ошибкой: {}",
                    failed.path.display(),
                    failed.error.as_deref().unwrap_or("без текста")
                ));
            }
        }
        tokio::time::sleep(Duration::from_millis(50)).await;
    }
    Err(anyhow!(
        "Демон pid {} не довёл пути serve --path до ready за {} с",
        pid,
        READY_TIMEOUT.as_secs()
    ))
}

fn entries_ready(health: &HealthResponse, entries: &[(String, PathBuf, PathBuf)]) -> bool {
    entries.iter().all(|(_, root, _)| {
        health
            .paths
            .iter()
            .any(|path| same_path(&path.path, root) && path.status == PathStatus::Ready)
    })
}

fn healthy_daemon() -> Option<HealthResponse> {
    let runtime = read_runtime()?;
    if runtime.http_host != "127.0.0.1" {
        return None;
    }
    let health = read_health(&runtime).ok()?;
    if health.pid == runtime.pid {
        Some(health)
    } else {
        None
    }
}

fn read_runtime() -> Option<RuntimeInfo> {
    let home = std::env::var(HOME_ENV).ok()?;
    let text = std::fs::read_to_string(Path::new(&home).join("daemon.json")).ok()?;
    serde_json::from_str(&text).ok()
}

fn read_health(runtime: &RuntimeInfo) -> Result<HealthResponse> {
    let body = http_local(runtime.http_port, "GET", "/health")?;
    serde_json::from_str(&body).context("health вернул не JSON")
}

fn stop_owned(pid: u32) {
    let Some(runtime) = read_runtime() else {
        return;
    };
    if runtime.pid != pid || runtime.http_host != "127.0.0.1" {
        return;
    }
    let Ok(health) = read_health(&runtime) else {
        return;
    };
    if health.pid != pid {
        return;
    }
    let _ = http_local(runtime.http_port, "POST", "/stop");
}

fn http_local(port: u16, method: &str, path: &str) -> Result<String> {
    let mut stream = TcpStream::connect(("127.0.0.1", port))?;
    stream.set_read_timeout(Some(Duration::from_secs(3)))?;
    stream.set_write_timeout(Some(Duration::from_secs(3)))?;
    write!(
        stream,
        "{method} {path} HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\nContent-Length: 0\r\n\r\n"
    )?;
    let mut raw = String::new();
    stream.read_to_string(&mut raw)?;
    let body = raw
        .split("\r\n\r\n")
        .nth(1)
        .ok_or_else(|| anyhow!("пустой HTTP-ответ демона"))?;
    Ok(body.to_string())
}

fn pid_alive(pid: u32) -> bool {
    #[cfg(windows)]
    {
        const PROCESS_QUERY_LIMITED_INFORMATION: u32 = 0x1000;
        let handle = unsafe { OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid) };
        if handle.is_null() {
            return false;
        }
        unsafe { CloseHandle(handle) };
        true
    }
    #[cfg(not(windows))]
    {
        Path::new("/proc").join(pid.to_string()).exists()
    }
}

fn same_path(left: &Path, right: &Path) -> bool {
    let left = left.canonicalize().unwrap_or_else(|_| left.to_path_buf());
    let right = right.canonicalize().unwrap_or_else(|_| right.to_path_buf());
    if cfg!(windows) {
        left.to_string_lossy()
            .eq_ignore_ascii_case(&right.to_string_lossy())
    } else {
        left == right
    }
}

#[cfg(windows)]
struct JobHandle(isize);

#[cfg(windows)]
impl JobHandle {
    fn attach(child: &Child) -> Result<Self> {
        use std::os::windows::io::AsRawHandle;
        let job = unsafe { CreateJobObjectW(std::ptr::null_mut(), std::ptr::null()) };
        if job.is_null() {
            return Err(anyhow!("CreateJobObjectW failed"));
        }
        let mut info = JobObjectExtendedLimitInformation::default();
        info.basic.limit_flags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        let ok = unsafe {
            SetInformationJobObject(
                job,
                JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                &mut info as *mut _ as *mut std::ffi::c_void,
                std::mem::size_of::<JobObjectExtendedLimitInformation>() as u32,
            )
        };
        if ok == 0 {
            unsafe { CloseHandle(job) };
            return Err(anyhow!("SetInformationJobObject failed"));
        }
        let assigned = unsafe { AssignProcessToJobObject(job, child.as_raw_handle() as _) };
        if assigned == 0 {
            unsafe { CloseHandle(job) };
            return Err(anyhow!("AssignProcessToJobObject failed"));
        }
        Ok(Self(job as isize))
    }
}

#[cfg(windows)]
impl Drop for JobHandle {
    fn drop(&mut self) {
        unsafe { CloseHandle(self.0 as _) };
    }
}

#[cfg(windows)]
const JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE: u32 = 0x0000_2000;
#[cfg(windows)]
const JOB_OBJECT_EXTENDED_LIMIT_INFORMATION: i32 = 9;

#[cfg(windows)]
#[repr(C)]
#[derive(Default)]
struct JobObjectBasicLimitInformation {
    per_process_user_time_limit: i64,
    per_job_user_time_limit: i64,
    limit_flags: u32,
    minimum_working_set_size: usize,
    maximum_working_set_size: usize,
    active_process_limit: u32,
    affinity: usize,
    priority_class: u32,
    scheduling_class: u32,
}

#[cfg(windows)]
#[repr(C)]
#[derive(Default)]
struct IoCounters {
    read_operation_count: u64,
    write_operation_count: u64,
    other_operation_count: u64,
    read_transfer_count: u64,
    write_transfer_count: u64,
    other_transfer_count: u64,
}

#[cfg(windows)]
#[repr(C)]
#[derive(Default)]
struct JobObjectExtendedLimitInformation {
    basic: JobObjectBasicLimitInformation,
    io: IoCounters,
    process_memory_limit: usize,
    job_memory_limit: usize,
    peak_process_memory_used: usize,
    peak_job_memory_used: usize,
}

#[cfg(windows)]
#[link(name = "kernel32")]
extern "system" {
    fn CreateJobObjectW(
        attributes: *mut std::ffi::c_void,
        name: *const u16,
    ) -> *mut std::ffi::c_void;
    fn SetInformationJobObject(
        job: *mut std::ffi::c_void,
        class: i32,
        info: *mut std::ffi::c_void,
        length: u32,
    ) -> i32;
    fn AssignProcessToJobObject(job: *mut std::ffi::c_void, process: *mut std::ffi::c_void) -> i32;
    fn CloseHandle(handle: *mut std::ffi::c_void) -> i32;
    fn OpenProcess(access: u32, inherit: i32, pid: u32) -> *mut std::ffi::c_void;
}
