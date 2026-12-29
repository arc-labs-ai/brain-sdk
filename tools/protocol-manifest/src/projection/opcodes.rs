use super::Object;
use serde_json::{Number, Value};
use syn::{Expr, Lit};

pub fn discriminant(expr: &Expr) -> syn::Result<Number> {
    let (operand, negative) = match expr {
        Expr::Unary(unary) if matches!(unary.op, syn::UnOp::Neg(_)) => (&*unary.expr, true),
        _ => (expr, false),
    };
    let Expr::Lit(literal) = operand else {
        return Err(syn::Error::new_spanned(expr, "expected an integer literal"));
    };
    let Lit::Int(integer) = &literal.lit else {
        return Err(syn::Error::new_spanned(expr, "expected an integer literal"));
    };

    let magnitude = integer.base10_parse::<Number>()?;
    if negative && magnitude.as_str() != "0" {
        format!("-{magnitude}")
            .parse()
            .map_err(|error| syn::Error::new_spanned(expr, error))
    } else {
        Ok(magnitude)
    }
}

pub fn record_discriminant(
    is_opcode: bool,
    variant_name: &str,
    number: syn::Result<Option<Number>>,
    entry: &mut Object,
    opcodes: &mut Object,
    refusal: &mut Option<String>,
) {
    match number {
        Ok(Some(number)) => {
            if is_opcode {
                if number.as_str().starts_with('-') {
                    refusal.get_or_insert_with(|| {
                        format!(
                            "variant {variant_name} requires a nonnegative integer discriminant"
                        )
                    });
                } else {
                    opcodes.insert(variant_name.to_owned(), Value::Number(number.clone()));
                }
            }
            entry.insert("discriminant".into(), Value::Number(number));
        }
        Ok(None) if is_opcode => {
            refusal.get_or_insert_with(|| {
                format!("variant {variant_name} requires an explicit integer discriminant")
            });
        }
        Err(error) => {
            refusal.get_or_insert_with(|| {
                format!("variant {variant_name} has an unsupported discriminant: {error}")
            });
        }
        Ok(None) => {}
    }
}
