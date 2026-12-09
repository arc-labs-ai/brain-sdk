use crate::cli::Inputs;
use std::ffi::OsStr;
use std::fs;
use std::path::{Path, PathBuf};

fn rust_files(directory: &Path, files: &mut Vec<PathBuf>) -> Result<(), String> {
    let entries =
        fs::read_dir(directory).map_err(|error| format!("{}: {error}", directory.display()))?;
    for entry in entries {
        let entry = entry.map_err(|error| format!("{}: {error}", directory.display()))?;
        let path = entry.path();
        let kind = entry
            .file_type()
            .map_err(|error| format!("{}: {error}", path.display()))?;
        if kind.is_dir() {
            rust_files(&path, files)?;
        } else if path.extension() == Some(OsStr::new("rs")) {
            let is_file = if kind.is_symlink() {
                fs::metadata(&path)
                    .map_err(|error| format!("{}: {error}", path.display()))?
                    .is_file()
            } else {
                kind.is_file()
            };
            if is_file {
                files.push(path);
            }
        }
    }
    Ok(())
}

pub fn input_files(inputs: Inputs) -> Result<Vec<PathBuf>, String> {
    let mut files = Vec::new();
    for path in inputs.into_paths() {
        let metadata =
            fs::metadata(&path).map_err(|error| format!("{}: {error}", path.display()))?;
        if metadata.is_dir() {
            let start = files.len();
            rust_files(&path, &mut files)?;
            files[start..].sort_unstable();
        } else {
            files.push(path);
        }
    }
    Ok(files)
}
