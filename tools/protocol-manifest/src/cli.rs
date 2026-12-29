use std::ffi::OsString;
use std::path::PathBuf;

pub struct Inputs {
    paths: Vec<PathBuf>,
    wire_helpers: bool,
    selected: Vec<String>,
}

impl Inputs {
    pub fn into_paths(self) -> Vec<PathBuf> {
        self.paths
    }

    pub fn wire_helpers(&self) -> bool {
        self.wire_helpers
    }

    pub fn selected(&self) -> &[String] {
        &self.selected
    }
}

pub fn parse_args(args: impl IntoIterator<Item = OsString>) -> Result<Inputs, String> {
    let mut args = args.into_iter().peekable();
    let wire_helpers = args.peek().is_some_and(|arg| arg == "--wire-helpers");
    if wire_helpers {
        args.next();
    }
    let mut selected = Vec::new();
    while args.peek().is_some_and(|arg| arg == "--select") {
        args.next();
        let selection = args.next().ok_or("--select requires a type name")?;
        selected.push(selection.into_string().map_err(|_| "invalid type name")?);
    }
    let paths: Vec<_> = args.map(PathBuf::from).collect();
    if paths.is_empty() {
        return Err(
            "usage: protocol-manifest [--wire-helpers] [--select NAME] <file-or-directory> ..."
                .into(),
        );
    }
    Ok(Inputs {
        paths,
        wire_helpers,
        selected,
    })
}
