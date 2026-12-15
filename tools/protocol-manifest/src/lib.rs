mod cli;
mod input;
mod output;
mod projection;

pub use cli::{parse_args, Inputs};
use std::fs;

pub fn run(inputs: Inputs) -> Result<(), String> {
    let wire_helpers = inputs.wire_helpers();
    let selected = inputs.selected().to_vec();
    let mut manifest = projection::Manifest::default();
    for path in input::input_files(inputs)? {
        let source =
            fs::read_to_string(&path).map_err(|error| format!("{}: {error}", path.display()))?;
        let basename = path
            .file_name()
            .unwrap_or(path.as_os_str())
            .to_string_lossy();
        match projection::project_file(&source, wire_helpers, &selected) {
            Ok(file) => manifest.merge(&basename, file),
            Err(error) => manifest.syntax_error(&basename, error),
        }
    }
    output::write_manifest(&manifest.into_json())
}
