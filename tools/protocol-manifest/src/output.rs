use serde_json::ser::{Formatter, PrettyFormatter};
use serde_json::Value;
#[cfg(unix)]
use std::fs;
use std::io::{self, Write};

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

pub fn write_manifest(manifest: &Value) -> Result<(), String> {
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
        manifest,
    )
    .map_err(|error| format!("stdout: {error}"))?;
    stdout
        .write_all(b"\n")
        .map_err(|error| format!("stdout: {error}"))?;
    stdout.flush().map_err(|error| format!("stdout: {error}"))
}
