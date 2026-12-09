"""File isolation for malformed Serde attributes."""

import tempfile
import unittest
from pathlib import Path

from .support import (
    COMPANION,
    MAPS,
    assert_file_isolated,
    assert_syntax_error,
    collect,
    declaration,
    parse_source,
)


class SerdeIsolationTests(unittest.TestCase):
    def test_malformed_serde_arguments_omit_the_file(self):
        manifest = parse_source('#[serde(rename = "x" default)] pub struct Broken {}')
        self.assertEqual(manifest["structs"], {})
        self.assertEqual(manifest["enums"], {})
        assert_syntax_error(self, manifest, "input.rs")

    def test_malformed_serde_isolates_the_file(self):
        cases = {
            "outer": '#[serde(rename = "x" default)] pub struct Broken {}',
            "nested": '#[serde(rename_all(serialize = "x" deserialize = "y"))] '
                      'pub struct Broken {}',
            "private": '#[serde(from = )] struct Hidden {}',
            "conditional": '#[cfg_attr(any(), serde(rename = "x" default))] '
                           'pub struct Broken {}',
            "boolean-conditional": '#[cfg_attr(true, serde(rename = "x" default))] '
                                   'pub struct Broken {}',
            "empty-predicate": '#[cfg_attr(, derive(Debug))] pub struct Broken {}',
            "missing-predicate-comma": '#[cfg_attr(true)] pub struct Broken {}',
            "nested-conditional": '#[cfg_attr(any(), cfg_attr(all(), serde(from = )))] '
                                  'pub struct Broken {}',
            "later-conditional": '#[cfg_attr(any(), serde(rename = "x"), '
                                 'cfg_attr(all(), serde(rename = "y" default)))] '
                                 'pub struct Broken {}',
            "parameter": '#[allow(unused)] fn local(#[serde(rename = "x" default)] arg: u8) {}',
            "module": 'mod inline { #![serde(from = )] }',
            "field": 'pub struct Broken { #[serde(from = )] pub value: u8 }',
            "variant": 'pub enum Broken { #[serde(from = )] Value }',
            "foreign-plain": 'unsafe extern "C" { #[serde(from = )] fn local(); }',
            "foreign-safe": 'unsafe extern "C" { #[serde(from = )] safe fn local(); }',
            "foreign-safe-static": 'unsafe extern "C" { #[serde(from = )] safe static LOCAL: u8; }',
            "foreign-safe-conditional": 'unsafe extern "C" { '
                                        '#[cfg_attr(any(), serde(rename = "x"), serde(from = ))] '
                                        'safe fn local(); }',
            "foreign-plain-parameter": 'unsafe extern "C" { pub fn local('
                                       '#[cfg_attr(any(), serde(from = ))] arg: u8); }',
            "foreign-safe-parameter": 'unsafe extern "C" { pub safe fn local('
                                      '#[cfg_attr(any(), serde(from = ))] arg: u8); }',
            "foreign-safe-static-type": 'unsafe extern "C" { '
                                        'safe static LOCAL: fn(#[serde(from = )] u8); }',
            "declarative-macro": '#[serde(from = )] pub macro local() {}',
            "verbatim-item": 'fn local(#[serde(from = )] arg: u8);',
            "verbatim-trait-item": 'trait Local { pub fn local(#[serde(from = )] arg: u8); }',
            "verbatim-impl-item": 'impl Leak { fn local(#[serde(from = )] arg: u8); }',
            "verbatim-expr": 'fn local() { become { #[serde(from = )] fn nested() {} }; }',
            "verbatim-pattern": 'fn local() { let box Local { #[serde(from = )] field } = value; }',
            "verbatim-type": 'struct Local { nested: struct { #[serde(from = )] field: u8 } }',
            "verbatim-type-bound": 'fn local<T: const Trait<{ '
                                   '#[serde(from = )] fn nested() {} 1 }>>() {}',
            "verbatim-use": '#[serde(from = )] use {::core::fmt};',
        }
        contributions = "pub struct Leak {} pub enum Opcode { Leaked = 91 }"
        companion = collect([COMPANION])
        self.assertEqual(companion["unparsed"], [])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "input.rs"
            path.write_text(contributions + """
#[cfg_attr(any(), unrelated(tokens without commas))]
pub struct Opaque {}
#[cfg_attr(true, derive(Debug))]
pub struct T { pub a: u8 }
#[cfg_attr(true, derive(Debug))]
struct Hidden { a: u8 }
#[cfg_attr(true, allow(dead_code))]
fn local() {}
opaque!(#[serde(from = )]);
pub macro local_macro() { #[serde(from = )] }
unsafe extern "C" {
    #[allow(dead_code)]
    pub safe fn local_safe(#[allow(unused)] arg: u8);
    safe static LOCAL: u8;
    unsafe static UNSAFE_LOCAL: u8;
}
fn empty_statement() { ; }
use {::core::fmt};
const TEXT: &str = r#"#[serde(from = )]"#;
// #[serde(from = )]
""", encoding="utf-8")
            control = collect([path, COMPANION])
            self.assertEqual(control["unparsed"], [])
            self.assertEqual(set(control["structs"]), set(companion["structs"]) | {
                "Leak", "Opaque", "T",
            })
            for key in MAPS:
                self.assertNotEqual(control[key], companion[key], key)

            for case, malformed in cases.items():
                with self.subTest(case=case):
                    path.write_text(f"{contributions}\n{malformed}\n", encoding="utf-8")
                    assert_file_isolated(self, collect([path, COMPANION]), path.name, companion)

    def test_nested_serde_validation_at_depth(self):
        depth = 60
        companion = collect([COMPANION])
        self.assertEqual(companion["unparsed"], [])
        contributions = "pub struct Leak {} pub enum Opcode { Leaked = 91 }"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "input.rs"
            path.write_text(contributions, encoding="utf-8")
            projected = collect([path, COMPANION])
            self.assertEqual(projected["unparsed"], [])
            for key in MAPS:
                self.assertNotEqual(projected[key], companion[key], key)

            prefix = "cfg_attr(any(), serde(rename = \"earlier\"), "
            for conditional in (False, True):
                for malformed in (False, True):
                    with self.subTest(conditional=conditional, malformed=malformed):
                        leaf = 'rename = "leaf"' + (" default" if malformed else ",")
                        if conditional:
                            arguments = prefix * depth + f"serde({leaf})" + ")" * depth
                        else:
                            nested = "nested(" * depth + leaf + ")" * depth
                            arguments = f'serde({nested}, rename = "outer",)'
                        path.write_text(
                            f"{contributions}\n#[{arguments}] pub struct Deep {{}}\n",
                            encoding="utf-8",
                        )
                        manifest = collect([path, COMPANION])
                        if malformed:
                            assert_file_isolated(self, manifest, path.name, companion)
                        elif conditional:
                            self.assertEqual(manifest, {
                                **projected,
                                "unparsed": [
                                    "input.rs: struct Deep: serde attribute under cfg_attr "
                                    "is not supported",
                                ],
                            })
                        else:
                            self.assertEqual(manifest, {
                                **projected,
                                "structs": {
                                    **projected["structs"],
                                    "Deep": declaration(rename="outer"),
                                },
                            })

    def test_token_nesting_limit_isolates_files(self):
        companion = collect([COMPANION])
        self.assertEqual(companion["unparsed"], [])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "input.rs"
            for depth in (64, 65):
                nested = "nested(" * (depth - 2) + 'rename = "leaf"' + ")" * (depth - 2)
                serde = f'#[serde({nested}, rename = "outer")]\npub struct Deep {{}}\n'
                seed_depth = depth - 60
                expr = "{" * seed_depth + " 1 " + "}" * seed_depth
                for _ in range(15):
                    expr = '{unsafe extern "C" { pub safe fn f(arg: &[u8; ' + expr + ']); } 1 }'
                safe_fn = f"const _: usize = {expr};\npub struct Deep {{}}\n"
                for syntax, source in (("serde", serde), ("safe fn", safe_fn)):
                    with self.subTest(syntax=syntax, depth=depth):
                        path.write_text(source, encoding="utf-8")
                        manifest = collect([path, COMPANION])
                        if depth == 64:
                            self.assertEqual(manifest["unparsed"], [])
                            self.assertIn("Deep", manifest["structs"])
                        else:
                            assert_file_isolated(self, manifest, path.name, companion)
                            self.assertEqual(manifest["unparsed"], [
                                "input.rs: Rust syntax error: token nesting exceeds 64 levels",
                            ])

    def test_invalid_serde_values_and_conditional_serde_refuse_items(self):
        for attribute, diagnostic in (
            ("#[serde(rename = 42)]", "invalid serde rename value"),
            ("#[serde(skip = true)]", "invalid serde skip value"),
            ('#[cfg_attr(feature = "wire", serde(rename = "wire"))]',
             "serde attribute under cfg_attr is not supported"),
            ('#[cfg_attr(false, serde(rename = "x"))]',
             "serde attribute under cfg_attr is not supported"),
        ):
            with self.subTest(attribute=attribute):
                manifest = parse_source(f"{attribute} pub struct Broken {{}} pub struct Good {{}}")
                self.assertEqual(manifest, {
                    "structs": {"Good": declaration()}, "enums": {},
                    "unparsed": [f"struct Broken: {diagnostic}"],
                })
