use std::process::Command;
fn main() {
    let rustc = std::env::var_os("RUSTC").unwrap_or_else(|| "rustc".into());
    let output = Command::new(rustc).arg("--version").output().expect("rustc version unavailable");
    assert!(output.status.success(), "cannot identify rustc version");
    let version = String::from_utf8(output.stdout).expect("rustc version is not UTF-8");
    println!("cargo:rustc-env=RQGTEST_RUSTC_VERSION={}",version.trim());
}
