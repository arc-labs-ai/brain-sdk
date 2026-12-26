/**
 * This SDK package's release version.
 *
 * Bumped by release-please alongside `package.json`, via the annotation on the
 * line below — `release-please-config.json` lists this file in `extra-files`.
 * Do not edit it by hand; `test/version` fails if it ever disagrees with
 * `package.json`. The Rust crate exposes the same number as `SDK_VERSION` and
 * the Python package as `__version__`.
 *
 * This module imports nothing, so the HTTP tier can name the version in
 * `X-Brain-Client` and stay loadable without `node:`.
 */
export const SDK_VERSION = "0.4.5"; // x-release-please-version
