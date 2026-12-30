#![allow(dead_code)]
#[macro_export]
macro_rules! tr_format {
    ($msg:literal,$second:literal,$third:literal,$code:expr) => {
        format!($msg, $code)
    };
}
mod audit {
    use serde::Deserialize;
    use std::{
        fs,
        io::{BufRead, Write},
        path::PathBuf,
        time::Duration,
    };
    fn tr(text: &str) -> &str {
        text
    }
    include!("implementation.rs");
    fn serve(
        path: &'static str,
        data: Vec<u8>,
        len: usize,
    ) -> (String, std::thread::JoinHandle<()>) {
        let sock = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let url = format!("http://{}", sock.local_addr().unwrap());
        let h = std::thread::spawn(move || {
            let (mut stream, _) = sock.accept().unwrap();
            let mut buf = std::io::BufReader::new(&stream);
            let mut line = String::new();
            buf.read_line(&mut line).unwrap();
            assert_eq!(line.trim(), format!("GET {path} HTTP/1.1"));
            loop {
                line.clear();
                if buf.read_line(&mut line).unwrap() == 0 || line.trim().is_empty() {
                    break;
                }
            }
            write!(&mut stream,"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",len).unwrap();
            stream.write_all(&data).unwrap();
        });
        (url, h)
    }
    fn release(tag: &str, prerelease: bool, draft: bool, hash: &str) -> Release {
        let assets = [
            ("macos", "aarch64"),
            ("windows", "x86_64"),
            ("linux", "x86_64"),
        ]
        .into_iter()
        .map(|(os, arch)| {
            let name = platform_asset(os, arch).unwrap();
            Asset {
                name: name.to_string(),
                browser_download_url: format!("{RELEASES}/download/{tag}/{name}"),
                digest: Some(format!("sha256:{hash}")),
            }
        })
        .collect();
        Release {
            tag_name: tag.to_string(),
            draft,
            prerelease,
            html_url: format!("{RELEASES}/tag/{tag}"),
            assets,
        }
    }
    pub async fn run() {
        assert_eq!(current(), "0.6.0");
        let package = b"local transfer fixture, no executable content\n".repeat(3400);
        let digest: String = ring::digest::digest(&ring::digest::SHA256, &package)
            .as_ref()
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect();
        let listed = || {
            vec![
                release("v0.7.0-main.3001", true, false, &digest),
                release("v0.7.0", false, true, &digest),
                release("v0.6.2", true, false, &digest),
                release("v0.6.1", false, false, &digest),
                release("v0.6.0", false, false, &digest),
            ]
        };
        assert_eq!(
            newest(listed(), "0.6.0-main.2910").unwrap().tag_name,
            "v0.7.0-main.3001"
        );
        for (os, arch) in [
            ("macos", "aarch64"),
            ("windows", "x86_64"),
            ("linux", "x86_64"),
        ] {
            let target = platform_asset(os, arch).unwrap();
            let item = newer(newest(listed(), &current()).unwrap(), &current(), target).unwrap();
            assert_eq!(item.name, target);
            assert_eq!(item.version, "0.6.1");
            assert_eq!(item.sha256, digest);
            println!("PASS stable selection {os} {arch} {}", item.name);
        }
        for (tag, pre, draft, found) in [
            ("v0.7.0-main.3001", true, false, false),
            ("v0.7.0", false, true, false),
            ("v0.6.0", false, false, false),
            ("v0.5.0", false, false, false),
            ("v0.6.1", false, false, true),
        ] {
            let rel = release(tag, pre, draft, &digest);
            let data=serde_json::to_vec(&serde_json::json!({"tag_name":tag,"prerelease":pre,"draft":draft,"html_url":rel.html_url,"assets":rel.assets.iter().map(|a|serde_json::json!({"name":a.name,"digest":a.digest,"browser_download_url":a.browser_download_url})).collect::<Vec<_>>()})).unwrap();
            let len = data.len();
            let (url, handle) = serve("/latest", data, len);
            let result = check(&url, current()).await.unwrap();
            handle.join().unwrap();
            assert_eq!(result.is_some(), found);
            if let Some(p) = result {
                assert_eq!(p.name, asset_name().unwrap());
            }
        }
        println!("PASS stable /latest accepts only a later stable release");

        println!("PASS channel and asset selection");
        let args: Vec<_> = std::env::args_os().skip(1).map(PathBuf::from).collect();
        let body = fs::read(&args[0]).expect("staged package");
        let hash: String = ring::digest::digest(&ring::digest::SHA256, &body)
            .as_ref()
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect();
        let mut next = newer(
            release("v0.6.1", false, false, &hash),
            &current(),
            asset_name().unwrap(),
        )
        .unwrap();
        let dest = args[1].clone();
        let target = dest.join(format!("{}-{}", next.version, next.name));
        let incoming = dest.join("transfer");
        fs::create_dir(&incoming).unwrap();
        let temporary = incoming.join(target.file_name().unwrap());
        fs::write(&temporary, b"previous complete file").unwrap();
        let size = body.len();
        let mut bad = body[..4096].to_vec();
        bad[0] ^= 1;
        for (test, content, expected) in [
            ("interrupted download", body[..1024].to_vec(), size),
            ("wrong digest", bad, 4096),
            ("retry", body, size),
        ] {
            let (url, thread) = serve("/file", content, expected);
            next.url = format!("{url}/file");
            let result = download(next.clone(), incoming.clone()).await;
            thread.join().unwrap();
            if test == "retry" {
                assert_eq!(result.unwrap(), temporary);
            } else {
                let err = result.unwrap_err();
                assert!(
                    err.contains(if test == "wrong digest" {
                        "checksum"
                    } else {
                        "interrupted"
                    }),
                    "{err}"
                );
                assert_eq!(fs::read(&temporary).unwrap(), b"previous complete file");
            }
            assert_eq!(fs::read_dir(&incoming).unwrap().count(), 1);
            println!("PASS {test}");
        }
        fs::rename(temporary, &target).unwrap();
        let verified = VerifiedInstaller::read(&target, &next, MAX_DOWNLOAD).unwrap();
        assert!(verified.still_selected(&target));
        println!("PASS verified staged bytes {}", next.sha256);
        #[cfg(target_os = "linux")]
        {
            let root = linux_install_root(&args[2]).expect("standalone Linux bundle");
            assert!(linux_install_root(std::path::Path::new("/usr/bin/mercury")).is_none());
            assert!(is_shared_linux_prefix(std::path::Path::new("/usr")));
            assert!(!open_installer(&target, &verified).unwrap());
            let capture = dest.join("handoff");
            for _ in 0..100 {
                if capture.exists() {
                    break;
                }
                std::thread::sleep(Duration::from_millis(25));
            }
            assert_eq!(
                fs::read_to_string(capture).unwrap().trim(),
                dest.to_str().unwrap()
            );
            println!("PASS managed prefix excluded and download folder handed to xdg-open");
            let incomplete = dest.join("incomplete.tar.gz");
            fs::write(&incomplete, package).unwrap();
            assert!(apply_linux_archive(&fs::File::open(incomplete).unwrap(), &root).is_err());
            let (exe, backup) = apply_linux_archive(&verified.archive, &root).unwrap();
            assert_eq!(exe, args[2]);
            assert!(backup.join("bin/mercury").is_file());
            fs::write(dest.join("preserved"), backup.to_str().unwrap()).unwrap();
            println!("PASS Linux bundle exchanged atomically, previous installation retained");
        }
    }
}
#[tokio::main]
async fn main() {
    audit::run().await;
}
