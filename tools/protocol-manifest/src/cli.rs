use std::ffi::OsString;
use std::path::PathBuf;

pub struct Inputs(Vec<PathBuf>);

impl Inputs {
    pub fn into_paths(self) -> Vec<PathBuf> {
        self.0
    }
}

pub fn parse_args(args: impl IntoIterator<Item = OsString>) -> Result<Inputs, String> {
    let paths: Vec<_> = args.into_iter().map(PathBuf::from).collect();
    if paths.is_empty() {
        return Err("usage: protocol-manifest <file-or-directory> ...".into());
    }
    Ok(Inputs(paths))
}
