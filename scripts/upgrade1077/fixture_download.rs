//! Offline transport for the installer's test process. Only reads the two staged CLI files.
use std::{env, fs, path::PathBuf};

fn main() {
    let args: Vec<_> = env::args().collect();
    let name = args
        .last()
        .unwrap()
        .strip_prefix(
            "https://github.com/itsflownium/mercury-hermes-rust-rewrite/releases/latest/download/",
        )
        .expect("only the stable endpoint is allowed");
    let wanted = env::var("TEST_ARCHIVE").expect("archive name");
    assert!(name == wanted || name == format!("{wanted}.sha256"));
    let dir = PathBuf::from(env::var_os("TEST_STAGE").unwrap());
    let dest = PathBuf::from(&args[args.iter().position(|arg| arg == "--output").unwrap() + 1]);
    assert!(
        dest.parent().unwrap().canonicalize().unwrap().starts_with(
            PathBuf::from(env::var_os("TEST_BIN").unwrap())
                .canonicalize()
                .unwrap()
        )
    );
    let file = dir.join(name);
    if name == wanted && env::var_os("TEST_INTERRUPTION").is_some() {
        let bytes = fs::read(file).unwrap();
        fs::write(dest, &bytes[..4096]).unwrap();
        std::process::exit(18);
    }
    fs::copy(file, dest).unwrap();
}
