// Praxis desktop shell.
//
// Starts the Praxis core (the whole Python platform, in one process) from the bundled
// runtime and talks to it over stdin/stdout. There is no HTTP server and no open port:
//   * the window loads praxis://localhost/... (http://praxis.localhost on Windows); every
//     such request (pages, API calls, artifact iframes) is handed to the core and answered
//     from its in-process ASGI app;
//   * streamed requests (live agent turns) use the `stream_request` command, whose chunks
//     reach the page through a Tauri channel as they arrive.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use base64::{engine::general_purpose::STANDARD as B64, Engine};
use serde_json::{json, Value};
use std::collections::HashMap;
use std::io::{BufRead, BufReader, Write};
use std::path::PathBuf;
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::mpsc::{channel, Sender};
use std::sync::{Arc, Mutex};
use tauri::http::{Response, StatusCode};
use tauri::ipc::Channel;
use tauri::{AppHandle, Manager, State};
use tauri_plugin_deep_link::DeepLinkExt;
use tauri_plugin_global_shortcut::{Code, GlobalShortcutExt, Modifiers, Shortcut, ShortcutState};

struct Core {
    stdin: Mutex<Option<ChildStdin>>,
    child: Mutex<Option<Child>>,
    pending: Mutex<HashMap<String, Sender<Value>>>,
    ready: AtomicBool,
    failed: Mutex<Option<String>>,
    logs: Mutex<Vec<String>>,
    next: AtomicU64,
    // A praxis:// link that arrived before the console was ready; the splash opens it.
    link: Mutex<Option<String>>,
}

impl Core {
    fn new() -> Self {
        Core {
            stdin: Mutex::new(None),
            child: Mutex::new(None),
            pending: Mutex::new(HashMap::new()),
            ready: AtomicBool::new(false),
            failed: Mutex::new(None),
            logs: Mutex::new(Vec::new()),
            next: AtomicU64::new(1),
            link: Mutex::new(None),
        }
    }

    /// Sends one request; returns a receiver of its head/chunk/end messages.
    fn send(&self, method: &str, path: &str, headers: Value, body: &[u8]) -> Result<std::sync::mpsc::Receiver<Value>, String> {
        let id = format!("q{}", self.next.fetch_add(1, Ordering::SeqCst));
        let (tx, rx) = channel();
        self.pending.lock().unwrap().insert(id.clone(), tx);
        let line = json!({"id": id, "method": method, "path": path, "headers": headers, "body": B64.encode(body)});
        let mut guard = self.stdin.lock().unwrap();
        let stdin = guard.as_mut().ok_or("the Praxis core is not running")?;
        writeln!(stdin, "{}", line).map_err(|e| e.to_string())?;
        stdin.flush().map_err(|e| e.to_string())?;
        Ok(rx)
    }
}

/// Tauri reports the install folder as a verbatim path (`\\?\C:\...`). In that form
/// Windows takes every character literally, so a `/` inside it is not a separator and
/// Python code that joins paths with `/` (template loaders, for one) finds nothing.
/// Hand Python the ordinary form; leave UNC verbatim paths (`\\?\UNC\...`) alone.
fn plain(path: PathBuf) -> PathBuf {
    let stripped = path
        .to_string_lossy()
        .strip_prefix(r"\\?\")
        .filter(|rest| !rest.starts_with("UNC\\"))
        .map(PathBuf::from);
    stripped.unwrap_or(path)
}

fn locate_runtime(app: &tauri::AppHandle) -> (PathBuf, Option<String>) {
    // Development: PRAXIS_DESKTOP_PYTHON / PRAXIS_DESKTOP_PYTHONPATH point at a checkout.
    if let Ok(python) = std::env::var("PRAXIS_DESKTOP_PYTHON") {
        return (PathBuf::from(python), std::env::var("PRAXIS_DESKTOP_PYTHONPATH").ok());
    }
    let res = plain(app.path().resource_dir().unwrap_or_default());
    let python = res.join("runtime").join("python.exe");
    let app_dir = res.join("runtime").join("app");
    (python, Some(app_dir.to_string_lossy().into_owned()))
}

/// The installer unpacks runtime.zip; if that did not happen (an interrupted install),
/// unpack it here once, with Windows' own tar, before starting the core.
fn ensure_unpacked(app: &tauri::AppHandle, python: &std::path::Path, core: &Arc<Core>) {
    if python.exists() || std::env::var("PRAXIS_DESKTOP_PYTHON").is_ok() {
        return;
    }
    let res = plain(app.path().resource_dir().unwrap_or_default());
    let zip = res.join("runtime.zip");
    if !zip.exists() {
        return;
    }
    core.logs.lock().unwrap().push("Unpacking the Praxis runtime (first start only)...".into());
    let tar = std::env::var("SystemRoot").map(|r| PathBuf::from(r).join("System32").join("tar.exe")).unwrap_or_else(|_| PathBuf::from("tar.exe"));
    let mut cmd = Command::new(tar);
    cmd.arg("-xf").arg(&zip).arg("-C").arg(&res);
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
    }
    if let Err(e) = cmd.status() {
        core.logs.lock().unwrap().push(format!("could not unpack the runtime: {e}"));
    }
}

fn start_core(app: &tauri::AppHandle, core: Arc<Core>) {
    let (python, pythonpath) = locate_runtime(app);
    ensure_unpacked(app, &python, &core);
    let mut cmd = Command::new(&python);
    // -s and PYTHONNOUSERSITE: never load the user's own Python packages (a mismatched
    // torch add-on there crashed the platform); PYTHONHOME from elsewhere is dropped too.
    cmd.args(["-s", "-m", "praxis.desktop"])
        .env("PYTHONNOUSERSITE", "1")
        .env_remove("PYTHONHOME")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .env("PYTHONUNBUFFERED", "1")
        .env("PYTHONIOENCODING", "utf-8");
    if let Some(pp) = pythonpath {
        cmd.env("PYTHONPATH", pp);
    }
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
    }
    let mut child = match cmd.spawn() {
        Ok(c) => c,
        Err(e) => {
            *core.failed.lock().unwrap() = Some(format!("could not start {}: {}", python.display(), e));
            return;
        }
    };
    let stdout = child.stdout.take().unwrap();
    let stderr = child.stderr.take().unwrap();
    *core.stdin.lock().unwrap() = child.stdin.take();
    *core.child.lock().unwrap() = Some(child);

    // stderr: keep the tail for the startup screen and for diagnosis.
    let err_core = core.clone();
    std::thread::spawn(move || {
        for line in BufReader::new(stderr).lines().map_while(Result::ok) {
            let mut logs = err_core.logs.lock().unwrap();
            logs.push(line);
            let excess = logs.len().saturating_sub(200);
            logs.drain(0..excess);
        }
    });

    let out_core = core.clone();
    std::thread::spawn(move || {
        for line in BufReader::new(stdout).lines().map_while(Result::ok) {
            let Ok(msg) = serde_json::from_str::<Value>(&line) else { continue };
            match msg.get("type").and_then(Value::as_str) {
                Some("ready") => out_core.ready.store(true, Ordering::SeqCst),
                Some("log") => {
                    if let Some(m) = msg.get("message").and_then(Value::as_str) {
                        out_core.logs.lock().unwrap().push(m.to_string());
                    }
                }
                _ => {}
            }
            if let Some(id) = msg.get("id").and_then(Value::as_str) {
                let end = msg.get("type").and_then(Value::as_str) == Some("end");
                let mut pending = out_core.pending.lock().unwrap();
                if let Some(tx) = pending.get(id) {
                    let _ = tx.send(msg.clone());
                }
                if end {
                    pending.remove(id);
                }
            }
        }
        // The core exited: fail everything still waiting.
        out_core.ready.store(false, Ordering::SeqCst);
        let mut failed = out_core.failed.lock().unwrap();
        if failed.is_none() {
            *failed = Some("the Praxis core stopped".into());
        }
        out_core.pending.lock().unwrap().clear();
    });
}

#[tauri::command]
fn core_status(core: State<Arc<Core>>) -> Value {
    let logs = core.logs.lock().unwrap();
    json!({
        "ready": core.ready.load(Ordering::SeqCst),
        "failed": core.failed.lock().unwrap().clone(),
        "log": logs.iter().rev().take(6).rev().cloned().collect::<Vec<_>>(),
        "next": core.link.lock().unwrap().take(),
    })
}

/// praxis://session/<id>, praxis://open?path=<folder>, praxis://settings -> a console path.
/// Only paths inside the console come out of here; nothing in the link runs by itself.
fn link_path(url: &str) -> String {
    let rest = url.trim_start_matches("praxis://").trim_end_matches('/');
    let (head, query) = match rest.split_once('?') {
        Some((h, q)) => (h, Some(q)),
        None => (rest, None),
    };
    let mut parts = head.splitn(2, '/');
    let clean = |s: &str| s.chars().filter(|c| c.is_ascii_alphanumeric() || "-_".contains(*c)).collect::<String>();
    match (parts.next().unwrap_or(""), parts.next()) {
        ("session", Some(id)) => format!("/app/code/{}", clean(id)),
        ("open", _) => format!("/app/code{}", query.map(|q| format!("?{}", q)).unwrap_or_default()),
        ("settings", _) => "/app/code/settings".into(),
        _ => "/app/".into(),
    }
}

fn console_base() -> &'static str {
    if cfg!(windows) { "http://praxis.localhost" } else { "praxis://localhost" }
}

fn show_main(app: &AppHandle) -> Option<tauri::WebviewWindow> {
    let w = app.get_webview_window("main")?;
    let _ = w.unminimize();
    let _ = w.show();
    let _ = w.set_focus();
    Some(w)
}

fn open_link(app: &AppHandle, url: &str) {
    let path = link_path(url);
    let core: Arc<Core> = app.state::<Arc<Core>>().inner().clone();
    let Some(w) = show_main(app) else { return };
    if core.ready.load(Ordering::SeqCst) {
        let target = serde_json::to_string(&format!("{}{}", console_base(), path)).unwrap();
        let _ = w.eval(&format!("window.location.assign({})", target));
    } else {
        *core.link.lock().unwrap() = Some(path);
    }
}

#[tauri::command]
async fn stream_request(
    core: State<'_, Arc<Core>>,
    method: String,
    path: String,
    headers: HashMap<String, String>,
    body: String,
    on_event: Channel<Value>,
) -> Result<(), String> {
    let bytes = B64.decode(body.as_bytes()).unwrap_or_default();
    let rx = core.send(&method, &path, json!(headers), &bytes)?;
    tauri::async_runtime::spawn_blocking(move || {
        while let Ok(msg) = rx.recv() {
            let end = msg.get("type").and_then(Value::as_str) == Some("end");
            if on_event.send(msg).is_err() || end {
                break;
            }
        }
    })
    .await
    .map_err(|e| e.to_string())
}

fn main() {
    let core = Arc::new(Core::new());
    let scheme_core = core.clone();
    tauri::Builder::default()
        // A second launch (or a praxis:// link while running) comes back to this window.
        .plugin(tauri_plugin_single_instance::init(|app, argv, _cwd| {
            match argv.iter().find(|a| a.starts_with("praxis://")) {
                Some(url) => open_link(app, url),
                None => { show_main(app); }
            }
        }))
        .plugin(tauri_plugin_deep_link::init())
        .plugin(
            tauri_plugin_global_shortcut::Builder::new()
                .with_handler(|app, _shortcut, event| {
                    if event.state() == ShortcutState::Pressed {
                        if let Some(w) = show_main(app) {
                            let _ = w.eval("window.dispatchEvent(new CustomEvent('praxis:quick-entry'))");
                        }
                    }
                })
                .build(),
        )
        .manage(core.clone())
        .register_asynchronous_uri_scheme_protocol("praxis", move |_ctx, request, responder| {
            let core = scheme_core.clone();
            std::thread::spawn(move || {
                let uri = request.uri();
                let path = uri.path_and_query().map(|p| p.as_str().to_string()).unwrap_or_else(|| "/".into());
                let mut headers = serde_json::Map::new();
                for (k, v) in request.headers() {
                    if let Ok(v) = v.to_str() {
                        headers.insert(k.as_str().to_string(), Value::String(v.to_string()));
                    }
                }
                let reply = match core.send(request.method().as_str(), &path, Value::Object(headers), request.body()) {
                    Err(e) => Response::builder().status(StatusCode::SERVICE_UNAVAILABLE).body(e.into_bytes()).unwrap(),
                    Ok(rx) => {
                        let mut status = 502u16;
                        let mut builder = Response::builder();
                        let mut body = Vec::new();
                        while let Ok(msg) = rx.recv() {
                            match msg.get("type").and_then(Value::as_str) {
                                Some("head") => {
                                    status = msg.get("status").and_then(Value::as_u64).unwrap_or(502) as u16;
                                    if let Some(h) = msg.get("headers").and_then(Value::as_object) {
                                        for (k, v) in h {
                                            if k.eq_ignore_ascii_case("content-length") { continue; }
                                            if let Some(v) = v.as_str() { builder = builder.header(k.as_str(), v); }
                                        }
                                    }
                                }
                                Some("chunk") => {
                                    if let Some(d) = msg.get("data").and_then(Value::as_str) {
                                        body.extend(B64.decode(d).unwrap_or_default());
                                    }
                                }
                                Some("end") => break,
                                _ => {}
                            }
                        }
                        builder.status(status).body(body).unwrap()
                    }
                };
                responder.respond(reply);
            });
        })
        .invoke_handler(tauri::generate_handler![core_status, stream_request])
        .setup(move |app| {
            // Off the main thread: a first start may unpack the runtime, and the splash
            // screen must stay responsive meanwhile.
            let (start_handle, start_with) = (app.handle().clone(), core.clone());
            std::thread::spawn(move || start_core(&start_handle, start_with));
            // praxis:// links: registered per user (the installer also does it), and a link
            // that launched the app is opened once the console is ready.
            #[cfg(any(windows, target_os = "linux"))]
            {
                let _ = app.deep_link().register_all();
            }
            if let Some(url) = std::env::args().find(|a| a.starts_with("praxis://")) {
                *core.link.lock().unwrap() = Some(link_path(&url));
            }
            let handle = app.handle().clone();
            app.deep_link().on_open_url(move |event| {
                if let Some(url) = event.urls().first() {
                    open_link(&handle, url.as_str());
                }
            });
            // Quick entry from anywhere: Ctrl+Alt+Space.
            let quick = Shortcut::new(Some(Modifiers::CONTROL | Modifiers::ALT), Code::Space);
            if let Err(e) = app.global_shortcut().register(quick) {
                core.logs.lock().unwrap().push(format!("quick-entry shortcut unavailable: {e}"));
            }
            Ok(())
        })
        .on_window_event(|window, event| {
            if let tauri::WindowEvent::Destroyed = event {
                let core: Arc<Core> = window.state::<Arc<Core>>().inner().clone();
                // Closing stdin lets the core shut down cleanly (and stop its database).
                let stdin = core.stdin.lock().unwrap().take();
                drop(stdin);
                let child = core.child.lock().unwrap().take();
                if let Some(mut child) = child {
                    let deadline = std::time::Instant::now() + std::time::Duration::from_secs(15);
                    while std::time::Instant::now() < deadline {
                        if let Ok(Some(_)) = child.try_wait() { return; }
                        std::thread::sleep(std::time::Duration::from_millis(200));
                    }
                    let _ = child.kill();
                }
            }
        })
        .run(tauri::generate_context!())
        .expect("error while running Praxis");
}
