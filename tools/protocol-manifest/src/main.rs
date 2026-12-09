mod projection;

use serde_json::ser::{Formatter, PrettyFormatter};
use serde_json::{json, Map, Value};
use std::ffi::OsStr;
use std::fs;
use std::io::{self, Write};
use std::path::{Path, PathBuf};
use std::process::ExitCode;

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

fn input_files() -> Result<Vec<PathBuf>, String> {
    let mut arguments = std::env::args_os().skip(1).peekable();
    if arguments.peek().is_none() {
        return Err("usage: protocol-manifest <file-or-directory> ...".into());
    }

    let mut files = Vec::new();
    for argument in arguments {
        let path = PathBuf::from(argument);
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

fn write_value(
    writer: &mut impl Write,
    formatter: &mut PrettyFormatter<'_>,
    value: &Value,
) -> io::Result<()> {
    match value {
        Value::Object(entries) => {
            formatter.begin_object(writer)?;
            for (index, (key, value)) in entries.iter().enumerate() {
                formatter.begin_object_key(writer, index == 0)?;
                serde_json::to_writer(&mut *writer, key)?;
                formatter.end_object_key(writer)?;
                formatter.begin_object_value(writer)?;
                write_value(writer, formatter, value)?;
                formatter.end_object_value(writer)?;
            }
            formatter.end_object(writer)?;
        }
        Value::Array(entries) => {
            formatter.begin_array(writer)?;
            for (index, value) in entries.iter().enumerate() {
                formatter.begin_array_value(writer, index == 0)?;
                write_value(writer, formatter, value)?;
                formatter.end_array_value(writer)?;
            }
            formatter.end_array(writer)?;
        }
        scalar => serde_json::to_writer(writer, scalar)?,
    }
    Ok(())
}

fn run() -> Result<(), String> {
    let mut structs = Map::new();
    let mut enums = Map::new();
    let mut opcodes = Map::new();
    let mut unparsed = Vec::new();
    for path in input_files()? {
        let source =
            fs::read_to_string(&path).map_err(|error| format!("{}: {error}", path.display()))?;
        let basename = path
            .file_name()
            .unwrap_or(path.as_os_str())
            .to_string_lossy();
        match projection::project_file(&source) {
            Ok(file) => {
                for (name, declaration) in file.structs {
                    structs.entry(name).or_insert(declaration);
                }
                for (name, declaration) in file.enums {
                    enums.entry(name).or_insert(declaration);
                }
                opcodes.extend(file.opcodes);
                unparsed.extend(
                    file.diagnostics
                        .into_iter()
                        .map(|error| format!("{basename}: {error}")),
                );
            }
            Err(error) => unparsed.push(format!("{basename}: Rust syntax error: {error}")),
        }
    }

    let manifest =
        json!({ "enums": enums, "opcodes": opcodes, "structs": structs, "unparsed": unparsed });
    #[cfg(unix)]
    let mut stdout = {
        use std::os::fd::AsFd;

        let fd = io::stdout()
            .as_fd()
            .try_clone_to_owned()
            .map_err(|error| format!("stdout: {error}"))?;
        io::BufWriter::new(fs::File::from(fd))
    };
    #[cfg(not(unix))]
    let mut stdout = io::stdout().lock();
    write_value(
        &mut stdout,
        &mut PrettyFormatter::with_indent(b" "),
        &manifest,
    )
    .map_err(|error| format!("stdout: {error}"))?;
    stdout
        .write_all(b"\n")
        .map_err(|error| format!("stdout: {error}"))?;
    stdout.flush().map_err(|error| format!("stdout: {error}"))
}

fn main() -> ExitCode {
    match run() {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("{error}");
            ExitCode::FAILURE
        }
    }
}
