//! Own the index daemon for a stock `serve --path` launch.
//!
//! OpenCode starts `bsl-indexer serve --path ...` and sets `CODE_INDEX_HOME`.
//! It does not start `daemon run` itself. When `--path` is used with
//! `CODE_INDEX_HOME`, this module refuses a missing index, starts a daemon
//! whose `daemon.toml` names `language = "bsl"` for a 1C dump, waits until
//! the requested folders are ready, and stops only the daemon this serve
//! process started.

use std::fs::OpenOptions;
use std::io::{Read, Write};
use std::net::TcpStream;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::mpsc::{self, RecvTimeoutError, Sender};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

use anyhow::{anyhow, Context, Result};
use serde::Serialize;

use crate::daemon_core::config;
use crate::daemon_core::ipc::{HealthResponse, PathStatus, RuntimeInfo};
use crate::daemon_core::language_detect::detect_language;
use crate::daemon_core::paths::HOME_ENV;
use crate::storage::Storage;

const READY_TIMEOUT: Duration = Duration::from_secs(90);
const STOP_TIMEOUT: Duration = Duration::from_secs(8);

/// Daemon started by this serve process. Dropping it stops that daemon.
pub struct OwnedPathDaemon {
    pid: u32,
    reaper: Option<JoinHandle<Child>>,
    reaper_stop: Sender<()>,
    lock_path: Option<PathBuf>,
    #[cfg(windows)]
    job: Option<JobHandle>,
}

impl Drop for OwnedPathDaemon {
    fn drop(&mut self) {
        // Stop the reaper and reclaim the actual Child before cleanup. If the
        // daemon stopped externally, it has already been reaped: do not send a
        // stop request to a possibly reused PID.
        let _ = self.reaper_stop.send(());
        if let Some(mut child) = self.reaper.take().and_then(|thread| thread.join().ok()) {
            if matches!(child.try_wait(), Ok(None)) {
                stop_owned(self.pid);
            }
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
        if let Some(lock_path) = self.lock_path.take() {
            let _ = std::fs::remove_file(lock_path);
        }
    }
}

const LOCK_NAME: &str = "serve-path.lock";

/// One `serve --path` owns a `CODE_INDEX_HOME`. A second client must not
/// attach to a daemon that the first client will stop on exit.
struct HomeClaim {
    path: PathBuf,
}

impl Drop for HomeClaim {
    fn drop(&mut self) {
        let _ = std::fs::remove_file(&self.path);
    }
}

fn claim_home(home: &Path) -> Result<HomeClaim> {
    let path = home.join(LOCK_NAME);
    for _ in 0..3 {
        match OpenOptions::new().write(true).create_new(true).open(&path) {
            Ok(mut file) => {
                writeln!(file, "{}", std::process::id()).with_context(|| {
                    format!("Не удалось записать {}", path.display())
                })?;
                return Ok(HomeClaim { path });
            }
            Err(error) if error.kind() == std::io::ErrorKind::AlreadyExists => {
                let owner = std::fs::read_to_string(&path)
                    .ok()
                    .and_then(|text| text.trim().parse::<u32>().ok());
                if owner.is_some_and(pid_alive) {
                    return Err(anyhow!(
                        "Параллельный запуск не поддерживается: CODE_INDEX_HOME {} уже занят процессом serve --path pid {}. Второй клиент не подключается к демону, который остановится вместе с первой сессией. Следующий шаг: закройте первую сессию OpenCode и снова откройте эту, либо задайте отдельный CODE_INDEX_HOME.",
                        home.display(),
                        owner.unwrap_or(0)
                    ));
                }
                let _ = std::fs::remove_file(&path);
            }
            Err(error) => {
                return Err(error).with_context(|| format!("Не удалось занять {}", path.display()));
            }
        }
    }
    Err(anyhow!(
        "Не удалось занять {}. Следующий шаг: закройте другую сессию с этим CODE_INDEX_HOME и повторите запуск.",
        path.display()
    ))
}

fn refuse_if_daemon_running(home: &Path) -> Result<()> {
    if let Some(health) = healthy_daemon() {
        return Err(anyhow!(
            "Параллельный запуск не поддерживается: в CODE_INDEX_HOME {} уже работает демон pid {}. Следующий шаг: остановите этот демон или задайте отдельный CODE_INDEX_HOME, затем снова откройте клиент.",
            home.display(),
            health.pid
        ));
    }
    Ok(())
}

/// Refuse `serve --path` when the index database is missing or empty.
///
/// The older builder created an empty schema so the MCP process could start.
/// That made a client look connected while reads had nothing to return.
pub fn require_ready_index(cli_paths: &[String]) -> Result<()> {
    for raw in cli_paths {
        let dir = match raw.find('=') {
            Some(eq) => raw[eq + 1..].trim(),
            None => raw.trim(),
        };
        if dir.is_empty() {
            continue;
        }
        let root = Path::new(dir)
            .canonicalize()
            .unwrap_or_else(|_| PathBuf::from(dir));
        let db_path = root.join(".code-index").join("index.db");
        if !db_path.is_file() {
            return Err(anyhow!(
                "Индекс отсутствует: нет файла {}. Следующий шаг: из каталога workbench выполните scripts\\04_index_1c_dump.ps1 -DumpRoot <папка выгрузки>, затем снова откройте OpenCode.",
                db_path.display()
            ));
        }
        let storage = Storage::open_file_readonly(&db_path).with_context(|| {
            format!(
                "Индекс не читается: {}. Следующий шаг: переиндексируйте выгрузку командой scripts\\04_index_1c_dump.ps1 -Force и снова откройте OpenCode.",
                db_path.display()
            )
        })?;
        anyhow::ensure!(
            !storage.index_unfinished()?,
            "Индексация не завершена: {}",
            db_path.display()
        );
        let files = storage.get_stats()?.total_files;
        if files == 0 {
            return Err(anyhow!(
                "Индекс пуст: в {} нет проиндексированных файлов. Следующий шаг: выполните scripts\\04_index_1c_dump.ps1 -DumpRoot <папка выгрузки> и снова откройте OpenCode.",
                db_path.display()
            ));
        }
    }
    Ok(())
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

    let claim = claim_home(&home)?;
    let config_path = home.join("daemon.toml");
    if !config_path.exists() {
        write_path_config(&config_path, entries)?;
    } else {
        require_config_covers(&config_path, entries)?;
    }

    refuse_if_daemon_running(&home)?;

    let mut owned = spawn_owned_daemon(&home)?;
    owned.lock_path = Some(claim.path.clone());
    std::mem::forget(claim);
    wait_until_ready(entries, owned.pid).await?;
    Ok(Some(owned))
}

/// Languages written into the home `daemon.toml`, keyed by alias.
pub fn languages_from_home() -> Result<std::collections::BTreeMap<String, String>> {
    let Some(home) = configured_home()? else {
        return Ok(std::collections::BTreeMap::new());
    };
    let config_path = home.join("daemon.toml");
    if !config_path.is_file() {
        return Ok(std::collections::BTreeMap::new());
    }
    Ok(config::load_from(&config_path)?
        .paths
        .into_iter()
        .filter_map(|path| Some((path.effective_alias(), path.language?)))
        .collect())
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
    language: String,
}

fn explicit_language(root: &Path) -> Result<String> {
    match detect_language(root) {
        Some(language) => Ok(language.to_string()),
        None if root.join("Configuration.xml").is_file() => Ok("bsl".to_string()),
        None => Err(anyhow!(
            "Не удалось явно задать language для {}. Для выгрузки 1С в daemon.toml нужен language = \"bsl\". Следующий шаг: проверьте, что в корне зеркала есть Configuration.xml, и снова откройте OpenCode.",
            root.display()
        )),
    }
}

fn write_path_config(config_path: &Path, entries: &[(String, PathBuf, PathBuf)]) -> Result<()> {
    let mut paths = Vec::with_capacity(entries.len());
    for (alias, root, _) in entries {
        let language = explicit_language(root)?;
        if root.join("Configuration.xml").is_file() && language != "bsl" {
            return Err(anyhow!(
                "Выгрузка 1С {} определилась как language = \"{}\", а демон для этого пути должен быть запущен с language = \"bsl\".",
                root.display(),
                language
            ));
        }
        paths.push(GeneratedPath {
            path: root.to_string_lossy().into_owned(),
            alias: alias.clone(),
            language,
        });
    }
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
        let Some(entry) = cfg.paths.iter().find(|entry| same_path(&entry.path, root)) else {
            return Err(anyhow!(
                "{} не содержит путь репо {} (alias {}). serve --path не перезаписывает чужой daemon.toml. Следующий шаг: остановите чужой демон или укажите отдельный CODE_INDEX_HOME.",
                config_path.display(),
                root.display(),
                alias
            ));
        };
        if root.join("Configuration.xml").is_file() && entry.language.as_deref() != Some("bsl") {
            return Err(anyhow!(
                "{} не задаёт language = \"bsl\" для {}. Следующий шаг: остановите этот демон и удалите только его daemon.toml в отдельном CODE_INDEX_HOME, либо исправьте language вручную и перезапустите сессию.",
                config_path.display(),
                root.display()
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
    let job = match JobHandle::attach(&child) {
        Ok(job) => Some(job),
        Err(error) => {
            let _ = child.kill();
            let _ = child.wait();
            return Err(error).context(
                "Не удалось привязать демон к Windows Job Object. Дочерний процесс остановлен. Следующий шаг: снова откройте клиент из каталога workbench.",
            );
        }
    };
    if let Err(error) = wait_for_runtime(pid) {
        let _ = child.kill();
        let _ = child.wait();
        return Err(error);
    }
    // Child::drop does not reap an exited process. While the MCP client stays
    // open after an external /stop, a lightweight reaper prevents a zombie.
    let (reaper_stop, stop_rx) = mpsc::channel();
    let reaper = std::thread::spawn(move || {
        loop {
            match child.try_wait() {
                Ok(None) => {}
                _ => break,
            }
            match stop_rx.recv_timeout(Duration::from_millis(50)) {
                Err(RecvTimeoutError::Timeout) => {}
                _ => break,
            }
        }
        child
    });
    Ok(OwnedPathDaemon {
        pid,
        reaper: Some(reaper),
        reaper_stop,
        lock_path: None,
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
        "Демон pid {} не записал daemon.json за {} с. Следующий шаг: проверьте {} и снова откройте OpenCode.",
        pid,
        READY_TIMEOUT.as_secs(),
        std::env::var(HOME_ENV).unwrap_or_else(|_| "CODE_INDEX_HOME".to_string())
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
                    "Индексация {} завершилась ошибкой: {}. Следующий шаг: выполните scripts\\04_index_1c_dump.ps1 -Force и снова откройте OpenCode.",
                    failed.path.display(),
                    failed.error.as_deref().unwrap_or("без текста")
                ));
            }
        }
        tokio::time::sleep(Duration::from_millis(50)).await;
    }
    Err(anyhow!(
        "Демон pid {} не довёл пути serve --path до ready за {} с. Следующий шаг: проверьте индекс и журнал демона, затем снова откройте OpenCode.",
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
        if std::env::var("CODE_INDEX_TEST_FAIL_JOB_ATTACH").ok().as_deref() == Some("1") {
            return Err(anyhow!("тестовый отказ привязки Job Object"));
        }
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
